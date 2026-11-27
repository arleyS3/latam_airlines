#!/usr/bin/env python3
"""Soporte de las pruebas HTTP del Copiloto (T12 · S3·S5·S8 · §5.2/§6.2/§8).

Arma una app **real** (``app.main.crear_app``, que ya publica la ruta del
Copiloto) y le inyecta el verificador JWT de las claves efímeras de la suite.
El almacén es un Postgres desechable.

Todo lo que esta carpeta reutiliza se importa **de solo lectura** desde las
pruebas ya commiteadas, sin copiarlas ni modificarlas:

- ``api/pruebas/estado_db/pg_local.py`` (T11): el contenedor Postgres 16
  efímero, el puerto publicado solo en loopback, ``psql`` como propietario para
  migraciones y fixtures y ``api_login`` como login sin privilegios que solo
  disfruta de ``api_app`` (§8);
- ``api/pruebas/autenticacion/soporte.py`` (T11 · §8): claves EC/RSA efímeras,
  JWKS simulado y tokens firmados de verdad, sin red ni credenciales.

Migraciones aplicadas, en orden: ``001_esquema.sql``, ``002_rls.sql``,
``003_alerta.sql``, ``006_consultas.sql`` y su reemplazo aditivo
``009_consulta_fuente_opcional.sql`` (T12), que admite ``segmentos[].fuente:
null`` donde §6.2 publica la respuesta sin cita; sin él las guardas de canal y
«Actualización pendiente» no podrían registrarse, ``016_nombre_zona.sql``, que
publica ``seguridad.nombre_zona`` para que la frase del pasajero nombre la zona
sin abrirle ``public.nodo``, y ``017_documento_conocimiento.sql``, que muda el
catálogo del Copiloto del archivo a la tabla: desde allí la petición lee el
catálogo del almacén (``DATABASE_URL``), así que el fixture lo carga con el
cargador real (``api/datos/cargar_documentos.py``) y no con SQL propio. Los
fixtures son las filas
**de solo lectura** de ``datasets/base/`` para tres equipajes del escenario más
un equipaje sintético sin lecturas al corte (para ejercer «Actualización
pendiente»). Nada aquí toca la red ni escribe en el árbol de trabajo: el
contenedor es ``--rm`` y se detiene al terminar el módulo.
"""

from __future__ import annotations

import csv
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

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


#: Arnés de Postgres desechable ya commiteado en ``pruebas/estado_db``.
pg_local = _cargar("copiloto_http_pg_local", RAIZ_PRUEBAS / "estado_db" / "pg_local.py")
#: Firmas efímeras, JWKS simulado y tokens de ``pruebas/autenticacion``.
autenticacion = _cargar(
    "copiloto_http_autenticacion",
    RAIZ_PRUEBAS / "autenticacion" / "soporte.py",
)

PostgresLocal = pg_local.PostgresLocal
LOGIN = pg_local.LOGIN
BASE = pg_local.BASE

#: Migraciones del camino de petición: el esquema, RLS, la alerta (FK de
#: ``consulta``), el almacén de consultas y su reemplazo aditivo, que admite la
#: fuente nula de las respuestas sin cita (§6.2), y el nombre de zona acotado
#: que usa la frase del ``ESTADO`` (§5.2).
MIGRACION_ALERTA = "003_alerta.sql"
MIGRACION_CONSULTAS = "006_consultas.sql"
MIGRACION_FUENTE_OPCIONAL = "009_consulta_fuente_opcional.sql"
MIGRACION_NOMBRE_ZONA = "016_nombre_zona.sql"
MIGRACION_DOCUMENTOS = "017_documento_conocimiento.sql"
#: Orden de aplicación de esas migraciones (``009`` antes que ``016``, ``017``
#: al final: muda el catálogo del Copiloto del archivo a la tabla).
MIGRACIONES_COPILOTO = (
    MIGRACION_ALERTA,
    MIGRACION_CONSULTAS,
    MIGRACION_FUENTE_OPCIONAL,
    MIGRACION_NOMBRE_ZONA,
    MIGRACION_DOCUMENTOS,
)

#: Vocabulario del escenario (§2).
VUELO = "VUE-0001"
HISTORICO = "BAG-000040"
AJENO = "BAG-000041"
SIN_LECTURAS = "BAG-000099"

#: Pasajeros simulados: UUID, sin datos personales (§8).
P1 = "11111111-1111-4111-8111-111111111111"
P2 = "22222222-2222-4222-8222-222222222222"
P3 = "33333333-3333-4333-8333-333333333333"


def leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    """Columnas y filas de un CSV de ``datasets/`` (solo lectura, BOM tolerado)."""

    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


EVENTOS_COLUMNAS, EVENTOS = leer_csv("base", "eventos_escaneo.csv")
NODOS_COLUMNAS, NODOS = leer_csv("busqueda", "nodos.csv")


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(_literal(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def _eventos() -> list[dict[str, str]]:
    """Los 18 escaneos reales de los tres equipajes del escenario."""

    equipajes = {HISTORICO, AJENO}
    return [fila for fila in EVENTOS if fila["equipaje_id"] in equipajes]


def _fixtures() -> str:
    """Vuelo, equipajes y escaneos del escenario más el equipaje sin lecturas.

    ``SIN_LECTURAS`` tiene check-in anterior al corte y su primer escaneo
    posterior: al corte no hay lectura confirmada, que es el caso de
    «Actualización pendiente» de §6.2. Todos los datos son de demostración.
    """

    eventos = _eventos() + [
        {
            "evento_id": "EVT-0000901",
            "equipaje_id": SIN_LECTURAS,
            "vuelo_id": VUELO,
            "nodo_id": "SCL01",
            "aeropuerto": "SCL",
            "tipo_evento": "CHECKIN",
            "fecha_hora_utc": "2026-07-01T18:05:00+00:00",
            "tecnologia": "QR",
            "resultado_lectura": "CONFIRMADO",
        }
    ]
    return "\n".join(
        [
            "begin;",
            f"""
insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino,
    salida_programada_utc, salida_real_utc, llegada_programada_utc,
    llegada_real_utc, retraso_salida_min, retraso_llegada_min,
    cantidad_equipajes)
values ('{VUELO}', date '2026-07-01', 'SCL', 'LIM',
        timestamptz '2026-07-01T17:16:00Z', timestamptz '2026-07-01T17:16:00Z',
        timestamptz '2026-07-02T05:16:00Z', timestamptz '2026-07-02T05:16:00Z',
        0, 0, 4);
""",
            f"""
insert into public.equipaje (equipaje_id, vuelo_id, pasajero_id,
    fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje)
values ('{HISTORICO}', '{VUELO}', '{P1}',
        timestamptz '2026-07-01T17:16:00Z', 120, 23.50, 'BODEGA'),
       ('{AJENO}', '{VUELO}', '{P2}',
        timestamptz '2026-07-01T16:01:00Z', 120, 22.58, 'BODEGA'),
       ('{SIN_LECTURAS}', '{VUELO}', '{P1}',
        timestamptz '2026-07-01T17:00:00Z', 120, 15.00, 'CABINA');
""",
            _insertar("nodo", NODOS_COLUMNAS, NODOS),
            _insertar("evento_escaneo", EVENTOS_COLUMNAS, eventos),
            "commit;",
        ]
    )


def _cargar_catalogo(pg: object) -> None:
    """Carga el catálogo con el cargador real, no con SQL propio.

    Desde ``017_documento_conocimiento.sql`` la petición del Copiloto lee el
    catálogo del almacén cuando hay ``DATABASE_URL``, así que el escenario tiene
    que tenerlo cargado. Se ejecuta el comando documentado
    (``api/datos/cargar_documentos.py --directorio datasets``) con el rol
    confiable del contenedor: la suite no reimplementa la carga.
    """

    cargador = RAIZ_API / "datos" / "cargar_documentos.py"
    proceso = subprocess.run(
        [sys.executable, str(cargador), "--directorio", str(DIR_DATOS)],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=RAIZ_API.parent,
        env={**os.environ, "DATABASE_URL": pg.dsn(usuario=pg_local.USUARIO)},
    )
    if proceso.returncode != 0:
        raise RuntimeError(
            f"no se pudo cargar el catálogo del fixture: {proceso.stderr.strip()}"
        )


def preparar(pg: object) -> None:
    """Migraciones ``001``–``003`` + ``006`` + ``009`` + ``016`` + ``017``, rol, fixtures y catálogo."""

    for nombre, resultado in pg.aplicar_migraciones().items():
        if resultado.codigo != 0:
            raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
    for nombre in MIGRACIONES_COPILOTO:
        resultado = pg.psql(archivo=f"/migraciones/{nombre}")
        if resultado.codigo != 0:
            raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
    rol = pg.crear_rol_de_acceso()
    if rol.codigo != 0:
        raise RuntimeError(f"no se pudo crear el rol de acceso: {rol.error.strip()}")
    carga = pg.psql(_fixtures())
    if carga.codigo != 0:
        raise RuntimeError(f"los fixtures no se cargaron: {carga.error.strip()}")
    _cargar_catalogo(pg)


def crear_app(claves: object) -> object:
    """App real del servicio (que ya publica la ruta) con JWT de prueba.

    ``app.main.crear_app`` registra el router del Copiloto y su
    ``meta.recurso``: esta prueba **no** vuelve a incluirlo, así que ejerce el
    cableado publicado. El verificador JWT es el de las claves efímeras de la
    suite y el pool de Postgres sigue siendo perezoso (``DATABASE_URL``).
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
