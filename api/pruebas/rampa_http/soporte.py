#!/usr/bin/env python3
"""Soporte de las pruebas HTTP de las alertas de rampa (T07/T08 · S3·S5·S7).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT
commiteada y un almacén Postgres desechable. Todo lo que esta carpeta reutiliza
se importa **de solo lectura** desde las pruebas ya commiteadas, sin copiarlas
ni modificarlas:

- ``api/pruebas/rampa_db/pg_local.py`` (T07/T08): el contenedor Postgres 16
  efímero con ``001_esquema.sql``, ``002_rls.sql`` y ``003_alerta.sql``, el
  puerto publicado solo en loopback y ``psql`` como propietario para cargar
  fixtures. El camino de petición usa ``api_login``, un login sin privilegios
  que solo disfruta de ``api_app`` (§8);
- ``api/pruebas/autenticacion/soporte.py``: claves EC/RSA efímeras, JWKS
  simulado y tokens firmados de verdad, sin red ni credenciales.

Los fixtures son las filas **de solo lectura** de ``datasets/`` que las 30
alertas referencian (``AGENT.md`` §7.3: 20 ``SCL`` y 10 ``LIM``) más las 14
nodos y 32 conexiones del grafo: el escenario no se reescribe a mano.

``preparar_riesgo`` agrega una **segunda** base (:data:`BASE_RIESGO`) con las
migraciones opcionales ``005_puntaje_riesgo.sql`` y
``007_publicacion_riesgo.sql`` y un escenario de puntaje **sintético**: el lote
confirma el valor en una transacción, el publicador lo observa en otra y solo
después nace la alerta ``ALT-00091`` con marca igual a ``observado_en``. No hay
puntajes reales, inferencia ni ``datasets/derivados/``.

Los fixtures incluyen también las **lecturas observadas** de esos equipajes
(``datasets/base/eventos_escaneo.csv``): el detalle las usa como referencia del
``motivo`` operativo (``T32``). Son solo las filas del escenario; no se inventa
ningún escaneo.

Nada aquí toca la red: el JWKS se sirve con una función inyectada, el reloj del
caché es falso y la base es un contenedor local publicado solo en loopback.
"""

from __future__ import annotations

import csv
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_PRUEBAS = RAIZ_API / "pruebas"
DIR_DATOS = RAIZ_API.parent / "datasets"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))


def _cargar(nombre: str, ruta: Path) -> ModuleType:
    """Carga un módulo de apoyo commiteado sin copiarlo ni instalarlo."""

    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    if especificacion is None or especificacion.loader is None:  # pragma: no cover
        raise ImportError(f"no se pudo cargar {ruta}")
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


#: Arnés de Postgres desechable ya commiteado en ``pruebas/rampa_db``.
pg_local = _cargar("rampa_http_pg_local", RAIZ_PRUEBAS / "rampa_db" / "pg_local.py")
#: Firmas efímeras, JWKS simulado y tokens de ``pruebas/autenticacion``.
autenticacion = _cargar(
    "rampa_http_autenticacion",
    RAIZ_PRUEBAS / "autenticacion" / "soporte.py",
)

PostgresLocal = pg_local.PostgresLocal
LOGIN = pg_local.LOGIN
BASE = pg_local.BASE
#: Base con las migraciones opcionales del puntaje de riesgo (``T16``).
BASE_RIESGO = pg_local.BASE_RIESGO
MIGRACIONES_RIESGO = pg_local.MIGRACIONES_RIESGO
#: Escenario sintético del lector de riesgo (ver ``rampa_db/pg_local.py``).
ALERTA_RIESGO = pg_local.ALERTA_RIESGO
ALERTA_OBSERVADA = pg_local.ALERTA_OBSERVADA
CASO_OBSERVADO = pg_local.CASO_OBSERVADO
PUNTAJE_RIESGO = pg_local.PUNTAJE_RIESGO
UMBRAL_RIESGO = pg_local.UMBRAL_RIESGO
MODELO_RIESGO = pg_local.MODELO_RIESGO
CORTE_PUNTAJE = pg_local.CORTE_PUNTAJE


def leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    """Columnas y filas de un CSV de ``datasets/`` (solo lectura, BOM tolerado)."""

    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


ALERTAS_COLUMNAS, ALERTAS = leer_csv("agentes", "alertas.csv")
CASOS_COLUMNAS, CASOS = leer_csv("busqueda", "casos_busqueda.csv")
EQUIPAJES_COLUMNAS, EQUIPAJES = leer_csv("base", "equipajes.csv")
VUELOS_COLUMNAS, VUELOS = leer_csv("base", "vuelos.csv")
NODOS_COLUMNAS, NODOS = leer_csv("busqueda", "nodos.csv")
CONEXIONES_COLUMNAS, CONEXIONES = leer_csv("busqueda", "conexiones.csv")
#: Lecturas observadas: el detalle las usa como referencia del ``motivo`` (T32).
EVENTOS_COLUMNAS, EVENTOS = leer_csv("base", "eventos_escaneo.csv")


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(_literal(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def _fixtures() -> str:
    """Carga ordenada por FK con solo las filas que las alertas referencian."""

    casos_ids = {alerta["caso_id"] for alerta in ALERTAS}
    equipajes_ids = {alerta["equipaje_id"] for alerta in ALERTAS}
    vuelos_ids = {alerta["vuelo_id"] for alerta in ALERTAS}
    casos = [fila for fila in CASOS if fila["caso_id"] in casos_ids]
    equipajes = [fila for fila in EQUIPAJES if fila["equipaje_id"] in equipajes_ids]
    vuelos = [fila for fila in VUELOS if fila["vuelo_id"] in vuelos_ids]
    eventos = [fila for fila in EVENTOS if fila["equipaje_id"] in equipajes_ids]
    return "\n".join(
        [
            "begin;",
            _insertar("vuelo", VUELOS_COLUMNAS, vuelos),
            _insertar("equipaje", EQUIPAJES_COLUMNAS, equipajes),
            _insertar("nodo", NODOS_COLUMNAS, NODOS),
            _insertar("conexion", CONEXIONES_COLUMNAS, CONEXIONES),
            _insertar("evento_escaneo", EVENTOS_COLUMNAS, eventos),
            _insertar("caso_busqueda", CASOS_COLUMNAS, casos),
            _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
            "commit;",
        ]
    )


def preparar(pg: Any) -> None:
    """Migraciones, rol de acceso no privilegiado y fixtures del escenario."""

    for nombre, resultado in pg.aplicar_migraciones().items():
        if resultado.codigo != 0:
            raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
    rol = pg.psql(
        f"create role {LOGIN} login in role api_app;\n"
        f"alter role {LOGIN} nosuperuser nobypassrls nocreatedb nocreaterole;\n"
    )
    if rol.codigo != 0:
        raise RuntimeError(
            f"no se pudo crear el rol de acceso: {rol.error.strip()}"
        )
    carga = pg.psql(_fixtures())
    if carga.codigo != 0:
        raise RuntimeError(f"los fixtures no se cargaron: {carga.error.strip()}")


def _sql_puntaje() -> str:
    """Transacción 1 del publicador confiable: el puntaje del lote offline.

    ``disponible_desde`` no se declara: la base la fija con el instante real del
    ``INSERT`` (``005_puntaje_riesgo.sql``).
    """

    fila = _alerta_riesgo()
    return (
        "insert into public.puntaje_riesgo (equipaje_id, vuelo_id, puntaje, "
        "umbral, modelo, version_modelo, procedencia, particion, corte_utc) "
        f"values ({_literal(fila['equipaje_id'])}, {_literal(fila['vuelo_id'])}, "
        f"{pg_local.PUNTAJE_RIESGO}, {pg_local.UMBRAL_RIESGO}, "
        f"{_literal(pg_local.MODELO_RIESGO)}, 'v1.0.0', 'LOTE_OFFLINE', "
        f"'prueba', {_literal(pg_local.CORTE_PUNTAJE)});"
    )


def _sql_evidencia() -> str:
    """Transacción 2 (sesión distinta): la observación del puntaje confirmado."""

    fila = _alerta_riesgo()
    return (
        "insert into public.publicacion_puntaje_riesgo (equipaje_id, vuelo_id) "
        f"values ({_literal(fila['equipaje_id'])}, {_literal(fila['vuelo_id'])});"
    )


def _sql_alerta_observada() -> str:
    """Caso y alerta sintéticos con ``fecha_alerta_utc = observado_en``.

    La marca es **igual** al instante de la evidencia (comparación inclusiva de
    la migración ``007``), así que la variante disponible es legítima sin
    retroceder ningún instante.
    """

    base = _alerta_riesgo()
    caso = next(fila for fila in CASOS if fila["caso_id"] == base["caso_id"])
    fecha = (
        "(select pb.observado_en from public.publicacion_puntaje_riesgo pb "
        f"where pb.equipaje_id = {_literal(base['equipaje_id'])} "
        f"and pb.vuelo_id = {_literal(base['vuelo_id'])})"
    )
    return "\n".join(
        [
            "begin;",
            _insertar_observado(
                "caso_busqueda",
                CASOS_COLUMNAS,
                dict(caso, caso_id=pg_local.CASO_OBSERVADO),
                fecha,
            ),
            _insertar_observado(
                "alerta",
                ALERTAS_COLUMNAS,
                dict(
                    base,
                    alerta_id=pg_local.ALERTA_OBSERVADA,
                    caso_id=pg_local.CASO_OBSERVADO,
                ),
                fecha,
            ),
            "commit;",
        ]
    )


def _alerta_riesgo() -> dict[str, str]:
    return next(
        fila for fila in ALERTAS if fila["alerta_id"] == pg_local.ALERTA_RIESGO
    )


def _insertar_observado(
    tabla: str, columnas: list[str], fila: dict[str, str], fecha: str
) -> str:
    """``INSERT`` de una fila del CSV con la fecha resuelta por una subconsulta."""

    valores = (
        "("
        + ", ".join(
            fecha if columna == "fecha_alerta_utc" else _literal(fila[columna])
            for columna in columnas
        )
        + ")"
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values {valores};"


def preparar_riesgo(pg: Any) -> None:
    """Segunda base con el lector opcional de riesgo y su evidencia sintética.

    Orden probatorio (``api/datos/RIESGO.md`` §3): primero se confirma el
    puntaje en una transacción, después el publicador lo observa en **otra**
    transacción y solo entonces se crea la alerta sintética cuya marca es igual
    a ``observado_en``. No se carga ningún puntaje real ni se retrocede una
    disponibilidad: los valores son sintéticos y viven solo en el contenedor.
    """

    creada = pg.crear_base(BASE_RIESGO)
    if creada.codigo != 0:
        raise RuntimeError(
            f"no se creó la base del lector de riesgo: {creada.error.strip()}"
        )
    for nombre, resultado in pg.aplicar_migraciones(BASE_RIESGO).items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló en {BASE_RIESGO}: "
                f"{resultado.error.strip()}"
            )
    for nombre in MIGRACIONES_RIESGO:
        resultado = pg.psql(
            archivo=f"/migraciones/{nombre}", base=BASE_RIESGO
        )
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración opcional {nombre} falló en {BASE_RIESGO}: "
                f"{resultado.error.strip()}"
            )
    for sql in (_fixtures(), _sql_puntaje(), _sql_evidencia(), _sql_alerta_observada()):
        resultado = pg.psql(sql, base=BASE_RIESGO)
        if resultado.codigo != 0:
            raise RuntimeError(
                f"el escenario de riesgo no se preparó: {resultado.error.strip()}"
            )


def crear_app(claves: object) -> object:
    """App real del servicio con el verificador de pruebas inyectado (§8).

    El verificador se construye sobre las claves efímeras de la suite, igual
    que hace ``pruebas/autenticacion``: no hay Supabase ni red detrás. El pool
    de Postgres **no** se crea aquí: es perezoso y sale de ``DATABASE_URL`` en
    la primera petición que lo necesita, así que la app arranca sin base.
    """

    from app.main import crear_app as crear
    from app.seguridad.configuracion import ConfiguracionJwt
    from app.seguridad.jwks import CacheJwks
    from app.seguridad.jwt import VerificadorJwt

    aplicacion = crear()
    configuracion = ConfiguracionJwt(
        jwks_url=autenticacion.JWKS_URL, emisor=autenticacion.EMISOR
    )
    cache = CacheJwks(
        configuracion,
        obtener=autenticacion.JwksSimulado(claves.jwks()),
        reloj=autenticacion.RelojFalso(),
    )
    aplicacion.state.verificador_jwt = VerificadorJwt(configuracion, cache)
    return aplicacion


def token(claves: object, *, sub: str, rol: str, aeropuerto: str | None = None) -> str:
    """JWT válido con ``app_metadata`` mínimo (§8), firmado con la clave EC."""

    app_metadata: dict[str, str] = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return autenticacion.token(claves, sub=sub, app_metadata=app_metadata)


def cabecera(firmado: str) -> dict[str, str]:
    """Cabecera ``Authorization`` con el token ya firmado."""

    return {"Authorization": f"Bearer {firmado}"}
