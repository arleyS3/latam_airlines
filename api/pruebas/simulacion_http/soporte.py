#!/usr/bin/env python3
"""Soporte de las pruebas HTTP del avance de simulación (T13 · S3·S5·S8).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT
commiteada y un almacén Postgres desechable. Todo lo que esta carpeta reutiliza
se importa **de solo lectura** desde las pruebas ya commiteadas, sin copiarlas
ni modificarlas:

- ``api/pruebas/rampa_db/pg_local.py`` (T07/T08): el contenedor Postgres 16
  efímero con el puerto publicado solo en loopback, ``psql`` como propietario
  para migraciones y fixtures, y ``api_login`` como login sin privilegios que
  solo disfruta de ``api_app`` (§8). Aquí se aplican además
  ``004_simulacion.sql``, ``010_generador.sql`` (la entrada que la ruta llama) y
  la inicialización explícita del reloj.
- ``api/pruebas/autenticacion/soporte.py``: claves EC/RSA efímeras, JWKS
  simulado y tokens firmados de verdad, sin red ni credenciales.

Los fixtures son las filas **de solo lectura** que las 30 alertas de la semilla
referencian (``AGENT.md`` §7.3), sus escaneos y sus incidencias, más los 14
nodos y 32 conexiones del grafo: el escenario no se reescribe a mano ni se
modifica ``datasets/``. Cada base de prueba es scratch y se crea dentro del
contenedor desechable; el árbol de trabajo no recibe escrituras.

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
pg_local = _cargar("simulacion_http_pg_local", RAIZ_PRUEBAS / "rampa_db" / "pg_local.py")
#: Firmas efímeras, JWKS simulado y tokens de ``pruebas/autenticacion``.
autenticacion = _cargar(
    "simulacion_http_autenticacion",
    RAIZ_PRUEBAS / "autenticacion" / "soporte.py",
)

PostgresLocal = pg_local.PostgresLocal
LOGIN = pg_local.LOGIN
BASE = pg_local.BASE
#: Migración de esta unidad (T13): la única función de avance.
MIGRACION_SIMULACION = "004_simulacion.sql"
#: Migración del generador vivo (T13/T14): la entrada que la ruta y el cron usan.
MIGRACION_GENERADOR = "010_generador.sql"
#: Simulación única del piloto (§5.5, §7.4).
SIMULACION = "SIM-PILOTO-2026"

#: Bases scratch ya preparadas en este proceso (una vez por base).
_PREPARADAS: set[str] = set()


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
EVENTOS_COLUMNAS, EVENTOS = leer_csv("base", "eventos_escaneo.csv")
INCIDENCIAS_COLUMNAS, INCIDENCIAS = leer_csv("base", "incidencias.csv")


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _insertar(
    tabla: str,
    columnas: list[str],
    filas: list[dict[str, str]],
    *,
    nulos: tuple[str, ...] = (),
) -> str:
    """``INSERT`` literal; en ``nulos`` el campo vacío del CSV es ``NULL``."""

    def valor(fila: dict[str, str], columna: str) -> str:
        if columna in nulos and fila[columna] == "":
            return "null"
        return _literal(fila[columna])

    valores = ",\n".join(
        "(" + ", ".join(valor(fila, columna) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def _fixtures() -> str:
    """Carga ordenada por FK de las filas que las alertas referencian.

    El escenario es el de la semilla, recortado: las 30 alertas y sus casos,
    equipajes y vuelos, el grafo completo de ``busqueda/`` y los escaneos e
    incidencias de esos mismos equipajes. Así la línea de tiempo que inicializa
    ``004`` es real y acotada, sin reescribir ``datasets/``.
    """

    casos_ids = {alerta["caso_id"] for alerta in ALERTAS}
    equipajes_ids = {alerta["equipaje_id"] for alerta in ALERTAS}
    vuelos_ids = {alerta["vuelo_id"] for alerta in ALERTAS}
    casos = [fila for fila in CASOS if fila["caso_id"] in casos_ids]
    equipajes = [fila for fila in EQUIPAJES if fila["equipaje_id"] in equipajes_ids]
    vuelos = [fila for fila in VUELOS if fila["vuelo_id"] in vuelos_ids]
    eventos = [fila for fila in EVENTOS if fila["equipaje_id"] in equipajes_ids]
    incidencias = [
        fila for fila in INCIDENCIAS if fila["equipaje_id"] in equipajes_ids
    ]
    return "\n".join(
        [
            "begin;",
            _insertar("vuelo", VUELOS_COLUMNAS, vuelos),
            _insertar("equipaje", EQUIPAJES_COLUMNAS, equipajes),
            _insertar("nodo", NODOS_COLUMNAS, NODOS),
            _insertar("conexion", CONEXIONES_COLUMNAS, CONEXIONES),
            _insertar("caso_busqueda", CASOS_COLUMNAS, casos),
            _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
            _insertar("evento_escaneo", EVENTOS_COLUMNAS, eventos),
            _insertar(
                "incidencia",
                INCIDENCIAS_COLUMNAS,
                incidencias,
                # ``incidencias.csv`` deja vacía la resolución de las abiertas.
                nulos=("fecha_resolucion_utc",),
            ),
            "commit;",
        ]
    )


def _crear_rol_de_acceso(pg: Any, base: str) -> None:
    """Login sin privilegios, miembro de ``api_app`` (el rol del API, §8)."""

    resultado = pg.psql(
        f"""
        do $$
        begin
            if not exists (select 1 from pg_roles where rolname = '{LOGIN}') then
                create role {LOGIN} login;
            end if;
        end
        $$;
        alter role {LOGIN} nosuperuser nobypassrls nocreatedb nocreaterole;
        grant api_app to {LOGIN};
        """,
        base=base,
    )
    if resultado.codigo != 0:
        raise RuntimeError(f"no se pudo crear el rol de acceso: {resultado.error.strip()}")


def preparar(pg: Any, base: str) -> None:
    """Base scratch con ``001``–``004``, ``010``, fixtures y reloj inicial.

    ``base`` se crea dentro del contenedor desechable; ``api_login`` es global al
    clúster, así que la creación se repite de forma idempotente. La carga y la
    inicialización corren como propietario (``psql``), igual que el importador:
    el camino de petición nunca usa esa conexión privilegiada. Varias clases de
    prueba pueden compartir la misma base: se prepara una sola vez por proceso.
    """

    if base in _PREPARADAS:
        return
    if base != BASE:
        creada = pg.crear_base(base)
        if creada.codigo != 0:
            raise RuntimeError(f"no se pudo crear la base {base}: {creada.error.strip()}")
    for nombre, resultado in pg.aplicar_migraciones(base=base).items():
        if resultado.codigo != 0:
            raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
    for nombre in (MIGRACION_SIMULACION, MIGRACION_GENERADOR):
        migracion = pg.psql(archivo=f"/migraciones/{nombre}", base=base)
        if migracion.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló: {migracion.error.strip()}"
            )
    _crear_rol_de_acceso(pg, base)
    carga = pg.psql(_fixtures(), base=base)
    if carga.codigo != 0:
        raise RuntimeError(f"los fixtures no se cargaron: {carga.error.strip()}")
    inicial = pg.psql("select public.inicializar_simulacion();", base=base)
    if inicial.codigo != 0:
        raise RuntimeError(f"la simulación no se inicializó: {inicial.error.strip()}")
    _PREPARADAS.add(base)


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
