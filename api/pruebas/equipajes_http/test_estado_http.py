#!/usr/bin/env python3
"""Pruebas HTTP del estado de equipaje (T11 · S3 · §5.1/§8).

Ejercitan la ruta **publicada** ``GET /api/v1/equipajes/{codigo}/estado`` con la
app real de ``app.main``, la verificación JWT commiteada de
``app.seguridad`` y un almacén Postgres desechable (contenedor local con
``001_esquema.sql`` y ``002_rls.sql``), cargado con fixtures sintéticos y con el
rol de acceso no privilegiado ``api_login`` (miembro de ``api_app``).

Reglas que fija esta suite, todas verificables desde HTTP:

- el sobre único de §4.1 con ``datos``/``meta``/``avisos`` del contrato, el
  ``meta.recurso`` ``equipajes.estado`` y el corte efectivo en ``meta``;
- ``corte`` ISO-8601 UTC: por defecto ``now()`` del servidor, nunca futuro; un
  corte futuro, sin zona o mal formado es ``400 PETICION_INVALIDA``;
- el caso histórico exacto de la referencia commiteada (``BAG-000040`` al corte
  ``2026-07-01T17:36:00Z``) y el recorte al corte con solo ``CONFIRMADO``;
- ``historial`` acotado a 20 eventos y ``ultimo_escaneo`` igual a su último
  elemento, sin datos futuros ni de otro equipaje;
- autenticación (``401``) y autorización (``403``/``404``) **antes** del
  ``ETag``: ninguna respuesta negada publica validador ni responde ``304``;
- invisible es inexistente para el ``pasajero`` (mismo ``403``) y
  ``NO_ENCONTRADO`` para ``operador``/``presentador``, sin sonda de existencia;
- ``operador`` sin aeropuerto recibe ``403`` **antes** de cualquier consulta;
- almacén mal configurado o inalcanzable, y credencial privilegiada, dan
  ``503 DEPENDENCIA_NO_DISPONIBLE`` saneado (sin DSN, usuario ni tabla);
- ``GET /api/v1/salud`` sigue respondiendo sin ``DATABASE_URL``;
- OpenAPI publica la ruta tipada con el parámetro ``corte`` y los errores.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/equipajes_http -v

Si Docker (con la imagen local) o una dependencia del servicio no están
disponibles, la suite se omite con motivo explícito: no se instala nada.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import soporte  # noqa: E402  (el directorio de la prueba está en sys.path)

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )

# -- vocabulario del escenario (§2) -----------------------------------------

P1 = "11111111-1111-4111-8111-111111111111"
P2 = "22222222-2222-4222-8222-222222222222"
P3 = "33333333-3333-4333-8333-333333333333"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

VUELO_SCL = "VUE-0001"
VUELO_LIM = "VUE-0002"
HISTORICO = "BAG-000040"  # el caso de la referencia commiteada (T09)
AJENO = "BAG-000041"  # de otro pasajero, con muchos escaneos en SCL
LOCAL_LIM = "BAG-000042"  # solo actividad en LIM, con incidencia
INEXISTENTE = "BAG-999999"

#: Corte documentado de ``BAG-000040`` en ``pruebas/paridad/fixtures.json``.
CORTE_HISTORICO = "2026-07-01T17:36:00Z"

RUTA = "/api/v1/equipajes/{codigo}/estado"
RECURSO = "equipajes.estado"
VERSION_DATOS = "semilla-2026-11-18"

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
CLAVES_META = [
    "traza_id",
    "api",
    "recurso",
    "generado_en",
    "corte_utc",
    "origen",
    "version_datos",
]
MENSAJES = {
    "PETICION_INVALIDA": (
        "La petición no cumple el contrato: revisa los campos indicados en detalle."
    ),
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "NO_ENCONTRADO": "No existe el recurso solicitado.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
}
ESTADOS = {
    "PETICION_INVALIDA": 400,
    "NO_AUTENTICADO": 401,
    "SIN_PERMISO": 403,
    "NO_ENCONTRADO": 404,
    "DEPENDENCIA_NO_DISPONIBLE": 503,
}
FECHA_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

#: Respuesta esperada del caso histórico, tomada de la referencia commiteada.
with (RAIZ_PRUEBAS / "paridad" / "fixtures.json").open(encoding="utf-8") as archivo:
    PARIDAD = json.load(archivo)
ESPERADO_HISTORICO: dict[str, Any] = next(
    entrada["esperado"]
    for entrada in PARIDAD["proyeccion_api"]["equipajes"]
    if entrada["equipaje_id"] == HISTORICO and entrada["corte_utc"] == CORTE_HISTORICO
)

#: Eventos confirmados de la referencia histórica, en orden ascendente.
EVENTOS_HISTORICOS = PARIDAD["referencia_historica"]["eventos_escaneo"][HISTORICO]

#: Escaneos sintéticos del equipaje ajeno: uno más que el tope del contrato.
TOTAL_AJENOS = 25
PRIMER_AJENO = 600
EVENTO_FUTURO = "EVT-0000901"
EVENTO_NO_CONFIRMADO = "EVT-0000902"


# -- utilidades de fechas ---------------------------------------------------


def _iso(momento: datetime) -> str:
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _instante(texto: str) -> datetime:
    return datetime.strptime(texto, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# -- fixtures del escenario -------------------------------------------------

_PG: "soporte.PostgresLocal | None" = None
_ERROR_ARRANQUE: str | None = None
CLAVES: Any = None
AHORA = datetime.now(timezone.utc)


def _eventos_ajenos() -> str:
    filas = []
    base = _instante("2026-07-01T17:20:00Z")
    for indice in range(TOTAL_AJENOS):
        momento = _iso(base + timedelta(minutes=indice))
        filas.append(
            f"('EVT-{PRIMER_AJENO + indice:07d}', '{AJENO}', '{VUELO_SCL}',"
            f" 'SCL01', 'SCL', 'CHECKIN', timestamptz '{momento}', 'QR',"
            " 'CONFIRMADO')"
        )
    return ",\n       ".join(filas)


def _eventos_historicos() -> str:
    filas = []
    for evento in EVENTOS_HISTORICOS:
        filas.append(
            f"('{evento['evento_id']}', '{evento['equipaje_id']}',"
            f" '{evento['vuelo_id']}', '{evento['nodo_id']}',"
            f" '{evento['aeropuerto']}', '{evento['tipo_evento']}',"
            f" timestamptz '{evento['fecha_hora_utc']}',"
            f" '{evento['tecnologia']}', '{evento['resultado_lectura']}')"
        )
    return ",\n       ".join(filas)


def _fixtures() -> str:
    futuro = _iso(AHORA + timedelta(hours=1))
    return f"""
insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino,
    salida_programada_utc, salida_real_utc, llegada_programada_utc,
    llegada_real_utc, retraso_salida_min, retraso_llegada_min,
    cantidad_equipajes)
values ('{VUELO_SCL}', date '2026-07-01', 'SCL', 'LIM',
        timestamptz '2026-07-01T17:16:00Z', timestamptz '2026-07-01T17:16:00Z',
        timestamptz '2026-07-02T05:16:00Z', timestamptz '2026-07-02T05:16:00Z',
        0, 0, 3),
       ('{VUELO_LIM}', date '2026-07-01', 'LIM', 'SCL',
        timestamptz '2026-07-01T18:00:00Z', timestamptz '2026-07-01T18:00:00Z',
        timestamptz '2026-07-02T06:00:00Z', timestamptz '2026-07-02T06:00:00Z',
        0, 0, 1);

insert into public.equipaje (equipaje_id, vuelo_id, pasajero_id,
    fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje)
values ('{HISTORICO}', '{VUELO_SCL}', '{P1}',
        timestamptz '2026-07-01T17:16:00Z', 120, 23.50, 'BODEGA'),
       ('{AJENO}', '{VUELO_SCL}', '{P2}',
        timestamptz '2026-07-01T17:16:00Z', 120, 12.00, 'CABINA'),
       ('{LOCAL_LIM}', '{VUELO_LIM}', '{P3}',
        timestamptz '2026-07-01T18:00:00Z', 120, 18.00, 'BODEGA');

insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m)
values ('SCL01', 'SCL', 'Check-in', 0.00, 0.00),
       ('SCL02', 'SCL', 'Clasificación', 100.00, 0.00),
       ('SCL06', 'SCL', 'Zona de carga', 300.00, 0.00),
       ('LIM01', 'LIM', 'Check-in', 0.00, 0.00),
       ('LIM03', 'LIM', 'Clasificación llegada', 100.00, 0.00),
       ('LIM06', 'LIM', 'Faja de entrega', 300.00, 0.00);

insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id, nodo_id,
    aeropuerto, tipo_evento, fecha_hora_utc, tecnologia, resultado_lectura)
values {_eventos_historicos()},
       {_eventos_ajenos()},
       ('EVT-0000401', '{LOCAL_LIM}', '{VUELO_LIM}', 'LIM01', 'LIM',
        'CHECKIN', timestamptz '2026-07-01T18:10:00Z', 'QR', 'CONFIRMADO'),
       ('EVT-0000402', '{LOCAL_LIM}', '{VUELO_LIM}', 'LIM06', 'LIM',
        'INGRESO_FAJA', timestamptz '2026-07-01T20:30:00Z', 'QR', 'CONFIRMADO'),
       ('{EVENTO_FUTURO}', '{HISTORICO}', '{VUELO_SCL}', 'SCL06', 'SCL',
        'CARGA_CONFIRMADA', timestamptz '{futuro}', 'QR', 'CONFIRMADO');

insert into public.incidencia (incidencia_id, equipaje_id, vuelo_id,
    fecha_reporte_utc, tipo_incidencia, ultimo_nodo_confirmado,
    estado_incidencia, fecha_resolucion_utc)
values ('INC-00001', '{LOCAL_LIM}', '{VUELO_LIM}',
        timestamptz '2026-07-01T19:00:00Z', 'NO_ENTREGADO_EN_PLAZO', 'LIM06',
        'RESUELTA', timestamptz '2026-07-01T21:00:00Z');
"""


def _preparar(pg: Any) -> None:
    for nombre, resultado in pg.aplicar_migraciones().items():
        if resultado.codigo != 0:
            raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
    creado = pg.crear_rol_de_acceso()
    if creado.codigo != 0:
        raise RuntimeError(
            f"no se pudo crear el rol de acceso: {creado.error.strip()}"
        )
    carga = pg.psql(_fixtures())
    if carga.codigo != 0:
        raise RuntimeError(f"los fixtures no se cargaron: {carga.error.strip()}")
    # El único valor de `resultado_lectura` que admite el esquema es
    # `CONFIRMADO` (`001_esquema.sql`). Para ejercer por HTTP la regla de
    # «solo CONFIRMADO» de §5.1 en esta base **desechable**, se relaja esa
    # restricción y se añade una lectura no confirmada: debe quedar fuera de la
    # respuesta aunque caiga dentro del corte.
    relajada = pg.psql(
        "alter table public.evento_escaneo"
        " drop constraint evento_resultado_catalogo;\n"
        f"insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id,"
        f" nodo_id, aeropuerto, tipo_evento, fecha_hora_utc, tecnologia,"
        f" resultado_lectura) values ('{EVENTO_NO_CONFIRMADO}', '{HISTORICO}',"
        f" '{VUELO_SCL}', 'SCL02', 'SCL', 'CLASIFICACION_ORIGEN',"
        " timestamptz '2026-07-01T17:20:00Z', 'BLE', 'NO_CONFIRMADO');\n"
    )
    if relajada.codigo != 0:
        raise RuntimeError(
            f"no se pudo preparar la lectura no confirmada: {relajada.error.strip()}"
        )


def setUpModule() -> None:  # noqa: N802 (API de unittest)
    global _PG, _ERROR_ARRANQUE, CLAVES
    if TestClient is None:  # pragma: no cover - sin dependencias
        raise unittest.SkipTest(MOTIVO_OMISION)
    CLAVES = soporte.autenticacion.Claves()
    pg = soporte.PostgresLocal()
    try:
        pg.iniciar()
    except unittest.SkipTest:
        raise
    except Exception as error:  # noqa: BLE001 (se reporta como fallo del módulo)
        _ERROR_ARRANQUE = str(error)
        return
    try:
        _preparar(pg)
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


class BaseHttp(unittest.TestCase):
    """Cliente HTTP real por prueba, con su propio pool y su ``DATABASE_URL``."""

    #: Centinela: «usa el DSN del contenedor desechable».
    CONTENEDOR = object()

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.dsn = _PG.dsn()

    # -- clientes --------------------------------------------------------
    @contextmanager
    def cliente(
        self, *, dsn: str | None | object = CONTENEDOR
    ) -> Iterator[Any]:
        """App nueva + ``TestClient`` (con ciclo de vida) y ``DATABASE_URL``.

        ``dsn`` por defecto es el del contenedor desechable; ``None`` simula un
        despliegue sin ``DATABASE_URL`` y un texto cualquiera es el DSN que se
        publique. Al salir se restaura el entorno y el ciclo de vida cierra el
        pool de la app.
        """

        previo = os.environ.get("DATABASE_URL")
        publicado = self.dsn if dsn is self.CONTENEDOR else dsn
        try:
            if publicado is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = str(publicado)
            app = soporte.crear_app(CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo

    # -- utilidades ------------------------------------------------------
    def url(self, codigo: str = HISTORICO, **parametros: str) -> str:
        camino = RUTA.format(codigo=codigo)
        if parametros:
            consulta = "&".join(f"{clave}={valor}" for clave, valor in parametros.items())
            return f"{camino}?{consulta}"
        return camino

    def credencial(self, sub: str, rol: str, aeropuerto: str | None = None):
        return soporte.cabecera(
            soporte.token(CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)
        )

    def pasajero(self, sub: str = P1) -> dict[str, str]:
        return self.credencial(sub, "pasajero", "SCL")

    def operador(self, aeropuerto: str = "SCL") -> dict[str, str]:
        return self.credencial(OPERADOR, "operador", aeropuerto)

    def presentador(self) -> dict[str, str]:
        return self.credencial(PRESENTADOR, "presentador")

    # -- aserciones del contrato -----------------------------------------
    def afirmar_error(
        self, respuesta: Any, codigo: str, *, ruta: str | None = None
    ) -> dict[str, Any]:
        """El sobre de error único de §4.3, con estado, mensaje y traza."""

        self.assertEqual(respuesta.status_code, ESTADOS[codigo], respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], codigo)
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES[codigo])
        self.assertEqual(sobre["avisos"], [])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        if ruta is not None:
            self.assertEqual(sobre["meta"]["recurso"], ruta)
        # Un error nunca se cachea: sin validador ni 304 (§4.2, §8).
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        return sobre


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class EstadoHistorico(BaseHttp):
    """El caso de referencia de T09 servido por HTTP."""

    def test_el_estado_historico_coincide_con_la_referencia_commiteada(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(corte=CORTE_HISTORICO), headers=self.pasajero()
            )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        # Comparación exacta con la proyección commiteada para BAG-000040.
        self.assertEqual(sobre["datos"], ESPERADO_HISTORICO)

    def test_el_sobre_declara_el_recurso_el_corte_efectivo_y_el_origen(self) -> None:
        with self.cliente() as cliente:
            sobre = cliente.get(
                self.url(corte=CORTE_HISTORICO), headers=self.pasajero()
            ).json()

        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["corte_utc"], CORTE_HISTORICO)
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertEqual(sobre["meta"]["version_datos"], VERSION_DATOS)
        self.assertRegex(sobre["meta"]["generado_en"], FECHA_UTC)
        self.assertEqual(
            sobre["avisos"],
            [
                {
                    "codigo": "SOLO_ESCANEOS_CONFIRMADOS",
                    "nivel": "info",
                    "mensaje": (
                        "Se muestran únicamente lecturas confirmadas hasta el corte."
                    ),
                }
            ],
        )

    def test_el_historial_no_mezcla_lecturas_no_confirmadas_ni_futuras(self) -> None:
        with self.cliente() as cliente:
            datos = cliente.get(
                self.url(corte=CORTE_HISTORICO), headers=self.pasajero()
            ).json()["datos"]

        eventos = {escaneo["evento_id"] for escaneo in datos["historial"]}
        self.assertNotIn(EVENTO_FUTURO, eventos)
        self.assertNotIn(EVENTO_NO_CONFIRMADO, eventos)
        self.assertEqual(eventos, {evento["evento_id"] for evento in EVENTOS_HISTORICOS[:1]})

    def test_sin_corte_el_servidor_aplica_now_y_ordena_ascendente(self) -> None:
        with self.cliente() as cliente:
            sobre = cliente.get(self.url(), headers=self.operador()).json()

        datos = sobre["datos"]
        self.assertRegex(sobre["meta"]["corte_utc"], FECHA_UTC)
        # Los seis escaneos confirmados de la referencia, en orden ascendente.
        self.assertEqual(
            [escaneo["evento_id"] for escaneo in datos["historial"]],
            [evento["evento_id"] for evento in EVENTOS_HISTORICOS],
        )
        self.assertEqual(datos["ultimo_escaneo"], datos["historial"][-1])
        self.assertNotIn(
            EVENTO_FUTURO, {escaneo["evento_id"] for escaneo in datos["historial"]}
        )
        self.assertNotIn(
            EVENTO_NO_CONFIRMADO,
            {escaneo["evento_id"] for escaneo in datos["historial"]},
        )

    def test_un_corte_pasado_recorta_el_historial(self) -> None:
        with self.cliente() as cliente:
            datos = cliente.get(
                self.url(corte="2026-07-01T18:30:00Z"), headers=self.operador()
            ).json()["datos"]

        self.assertEqual(
            [escaneo["evento_id"] for escaneo in datos["historial"]],
            [evento["evento_id"] for evento in EVENTOS_HISTORICOS[:2]],
        )
        self.assertEqual(datos["corte_utc"], "2026-07-01T18:30:00Z")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CorteInvalido(BaseHttp):
    """``corte`` de §5.1: nunca futuro, siempre ISO-8601 UTC."""

    def _rechazar(self, corte: str) -> dict[str, Any]:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(corte=corte), headers=self.pasajero()
            )
        return self.afirmar_error(respuesta, "PETICION_INVALIDA", ruta=RECURSO)

    def test_un_corte_sin_zona_horaria_es_400(self) -> None:
        sobre = self._rechazar("2026-07-01T17:36:00")
        self.assertTrue(sobre["error"]["detalle"])

    def test_un_corte_mal_formado_es_400(self) -> None:
        self.assertTrue(self._rechazar("ayer")["error"]["detalle"])

    def test_un_corte_futuro_es_400(self) -> None:
        futuro = _iso(datetime.now(timezone.utc) + timedelta(days=1))
        self.assertTrue(self._rechazar(futuro)["error"]["detalle"])

    def test_un_codigo_fuera_del_formato_es_400(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(self.url("BAG-40"), headers=self.pasajero())
        self.afirmar_error(respuesta, "PETICION_INVALIDA", ruta=RECURSO)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AutenticacionYAlcance(BaseHttp):
    """§5.1 y §8: identidad primero, después el alcance del rol."""

    def test_sin_token_es_401(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(self.url())
        self.afirmar_error(respuesta, "NO_AUTENTICADO", ruta=RECURSO)

    def test_un_token_ilegible_es_401(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(), headers={"Authorization": "Bearer no-es-un-jwt"}
            )
        self.afirmar_error(respuesta, "NO_AUTENTICADO", ruta=RECURSO)

    def test_la_autenticacion_precede_a_la_validacion_del_codigo(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(self.url("BAG-40"))
        self.afirmar_error(respuesta, "NO_AUTENTICADO", ruta=RECURSO)

    def test_el_pasajero_lee_su_propio_equipaje(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(corte=CORTE_HISTORICO), headers=self.pasajero(P1)
            )
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["equipaje_id"], HISTORICO)

    def test_el_pasajero_ajeno_recibe_403_sin_revelar_existencia(self) -> None:
        with self.cliente() as cliente:
            ajeno = cliente.get(
                self.url(corte=CORTE_HISTORICO), headers=self.pasajero(P2)
            )
            inexistente = cliente.get(
                self.url(INEXISTENTE, corte=CORTE_HISTORICO), headers=self.pasajero(P2)
            )

        sobre_ajeno = self.afirmar_error(ajeno, "SIN_PERMISO", ruta=RECURSO)
        sobre_inexistente = self.afirmar_error(
            inexistente, "SIN_PERMISO", ruta=RECURSO
        )
        # Mismo código, mensaje y detalle: la respuesta no distingue existencia.
        self.assertEqual(sobre_ajeno["error"]["detalle"], {"rol": "pasajero"})
        self.assertEqual(
            sobre_ajeno["error"]["detalle"], sobre_inexistente["error"]["detalle"]
        )
        self.assertNotIn(HISTORICO, ajeno.text)
        self.assertNotIn(INEXISTENTE, ajeno.text)

    def test_el_operador_de_otro_aeropuerto_recibe_404(self) -> None:
        with self.cliente() as cliente:
            otro = cliente.get(self.url(LOCAL_LIM), headers=self.operador("SCL"))
            inexistente = cliente.get(
                self.url(INEXISTENTE), headers=self.operador("SCL")
            )

        sobre_otro = self.afirmar_error(otro, "NO_ENCONTRADO", ruta=RECURSO)
        self.afirmar_error(inexistente, "NO_ENCONTRADO", ruta=RECURSO)
        self.assertEqual(sobre_otro["error"]["detalle"], {"rol": "operador"})

    def test_el_operador_local_lee_su_aeropuerto(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(self.url(LOCAL_LIM), headers=self.operador("LIM"))

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["equipaje_id"], LOCAL_LIM)

    def test_el_presentador_lee_sin_datos_de_incidencia(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(LOCAL_LIM, corte="2026-07-01T22:00:00Z"),
                headers=self.presentador(),
            )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertIsNone(respuesta.json()["datos"]["incidencia"])

    def test_el_operador_sin_aeropuerto_recibe_403_sin_consultar(self) -> None:
        # Sin DATABASE_URL: si la ruta consultara, el resultado sería 503.
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url(),
                headers=self.credencial(OPERADOR, "operador"),
            )
        self.afirmar_error(respuesta, "SIN_PERMISO", ruta=RECURSO)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class IncidenciaYCupo(BaseHttp):
    """Reglas de §5.1 sobre la incidencia al corte y el tope de ``historial``."""

    def test_la_incidencia_se_deriva_al_corte(self) -> None:
        with self.cliente() as cliente:
            antes = cliente.get(
                self.url(LOCAL_LIM, corte="2026-07-01T18:30:00Z"),
                headers=self.pasajero(P3),
            ).json()["datos"]
            reportada = cliente.get(
                self.url(LOCAL_LIM, corte="2026-07-01T20:00:00Z"),
                headers=self.pasajero(P3),
            ).json()["datos"]
            resuelta = cliente.get(
                self.url(LOCAL_LIM, corte="2026-07-01T21:30:00Z"),
                headers=self.pasajero(P3),
            ).json()["datos"]

        self.assertIsNone(antes["incidencia"])
        self.assertEqual(reportada["incidencia"]["incidencia_id"], "INC-00001")
        self.assertEqual(
            reportada["incidencia"]["estado_incidencia"], "EN_INVESTIGACION"
        )
        self.assertEqual(resuelta["incidencia"]["estado_incidencia"], "RESUELTA")
        self.assertEqual(
            set(reportada["incidencia"]),
            {
                "incidencia_id",
                "tipo_incidencia",
                "estado_incidencia",
                "fecha_reporte_utc",
            },
        )

    def test_el_historial_se_acota_a_veinte_eventos(self) -> None:
        with self.cliente() as cliente:
            datos = cliente.get(self.url(AJENO), headers=self.operador()).json()["datos"]

        ids = [escaneo["evento_id"] for escaneo in datos["historial"]]
        self.assertEqual(len(ids), 20)
        self.assertEqual(ids, sorted(ids))
        # Se conservan los más recientes: los cinco más antiguos se descartan.
        self.assertEqual(ids[-1], f"EVT-{PRIMER_AJENO + TOTAL_AJENOS - 1:07d}")
        self.assertNotIn(f"EVT-{PRIMER_AJENO:07d}", ids)
        self.assertEqual(datos["ultimo_escaneo"], datos["historial"][-1])


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CacheCondicional(BaseHttp):
    """``ETag``/``304`` de §4.2 siempre después de la autorización (§8)."""

    def test_get_devuelve_etag_y_revalida_con_304_sin_cuerpo(self) -> None:
        # El corte explícito hace la respuesta reproducible (§4.1): con el corte
        # por defecto (``now()``) el corte efectivo avanza en cada petición y
        # cambia la representación, así que la revalidación se prueba aquí.
        url = self.url(AJENO, corte=CORTE_HISTORICO)
        with self.cliente() as cliente:
            primera = cliente.get(url, headers=self.operador())
            validador = primera.headers["etag"]
            segunda = cliente.get(
                url, headers={**self.operador(), "If-None-Match": validador}
            )
            tercera = cliente.get(
                url,
                headers={
                    **self.operador(),
                    # Comparación débil (RFC 9110): el cliente puede repetir la
                    # etiqueta sin la marca ``W/``, conservando las comillas.
                    "If-None-Match": validador[len("W/") :],
                },
            )

        self.assertEqual(primera.status_code, 200, primera.text)
        self.assertTrue(validador.startswith('W/"'), validador)
        self.assertEqual(primera.headers["vary"], "Authorization")
        self.assertEqual(primera.headers["cache-control"], "private, no-cache")
        self.assertRegex(primera.headers["x-traza-id"], r"^[0-9a-f-]{36}$")

        for revalidada in (segunda, tercera):
            self.assertEqual(revalidada.status_code, 304, revalidada.text)
            self.assertEqual(revalidada.content, b"")
            self.assertEqual(revalidada.headers["etag"], validador)
            self.assertEqual(revalidada.headers["vary"], "Authorization")
            self.assertEqual(revalidada.headers["cache-control"], "private, no-cache")
            self.assertIn("x-traza-id", revalidada.headers)

    def test_etag_cambia_con_el_corte(self) -> None:
        with self.cliente() as cliente:
            uno = cliente.get(
                self.url(corte="2026-07-01T18:30:00Z"), headers=self.operador()
            )
            otro = cliente.get(
                self.url(corte=CORTE_HISTORICO), headers=self.operador()
            )

        self.assertEqual(uno.status_code, 200, uno.text)
        self.assertEqual(otro.status_code, 200, otro.text)
        self.assertNotEqual(uno.headers["etag"], otro.headers["etag"])

    def test_la_autorizacion_precede_al_304(self) -> None:
        with self.cliente() as cliente:
            validador = cliente.get(
                self.url(AJENO, corte=CORTE_HISTORICO), headers=self.operador()
            ).headers["etag"]
            del_operador = cliente.get(self.url(AJENO), headers=self.operador())
            # El validador del operador no sirve a un pasajero sin alcance.
            negado = cliente.get(
                self.url(AJENO, corte="2026-07-01T18:30:00Z"),
                headers={**self.pasajero(P1), "If-None-Match": validador},
            )
            sin_token = cliente.get(self.url(AJENO), headers={"If-None-Match": "*"})
            inexistente = cliente.get(
                self.url(INEXISTENTE), headers={**self.operador(), "If-None-Match": "*"}
            )

        self.assertEqual(del_operador.status_code, 200)
        self.afirmar_error(negado, "SIN_PERMISO", ruta=RECURSO)
        self.afirmar_error(sin_token, "NO_AUTENTICADO", ruta=RECURSO)
        self.afirmar_error(inexistente, "NO_ENCONTRADO", ruta=RECURSO)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AlmacenNoDisponible(BaseHttp):
    """Despliegue sin almacén: 503 saneado y salud intacta (§4.3, §8)."""

    def test_sin_database_url_es_503_y_la_salud_responde(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(self.url(), headers=self.operador())
            salud = cliente.get("/api/v1/salud")

        sobre = self.afirmar_error(
            respuesta, "DEPENDENCIA_NO_DISPONIBLE", ruta=RECURSO
        )
        self.assertEqual(sobre["error"]["detalle"], {"ruta": self.url()})
        self.assertNotIn("DATABASE_URL", respuesta.text)
        self.assertNotIn("api_login", respuesta.text)
        self.assertEqual(salud.status_code, 200, salud.text)
        self.assertEqual(salud.json()["datos"]["estado"], "ok")

    def test_un_dsn_inalcanzable_es_503_saneado(self) -> None:
        dsn = (
            "host=127.0.0.1 port=1 dbname=latam_estado "
            "user=api_login connect_timeout=2"
        )
        with self.cliente(dsn=dsn) as cliente:
            respuesta = cliente.get(self.url(), headers=self.operador())

        self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE", ruta=RECURSO)
        for secreto in ("127.0.0.1", "api_login", "latam_estado", "port=1"):
            self.assertNotIn(secreto, respuesta.text)

    def test_una_credencial_privilegiada_es_503(self) -> None:
        # El rol propietario/superusuario del contenedor no es un login del API
        # (§8): la guarda del repositorio falla cerrada antes de leer nada.
        with self.cliente(dsn=self.pg.dsn(usuario="postgres")) as cliente:
            respuesta = cliente.get(self.url(), headers=self.operador())

        self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE", ruta=RECURSO)
        self.assertNotIn("superuser", respuesta.text)
        self.assertNotIn("postgres", respuesta.text)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ContratoPublicado(BaseHttp):
    """§4.4: la ruta se publica tipada en el OpenAPI del servicio."""

    def test_openapi_publica_la_ruta_con_corte_y_errores(self) -> None:
        with self.cliente() as cliente:
            documento = cliente.get("/api/v1/openapi.json").json()

        operacion = documento["paths"][RUTA]["get"]
        parametros = {parametro["name"]: parametro for parametro in operacion["parameters"]}
        self.assertIn("codigo", parametros)
        self.assertEqual(parametros["codigo"]["in"], "path")
        self.assertEqual(parametros["codigo"]["schema"]["pattern"], "^BAG-\\d{6}$")
        self.assertIn("corte", parametros)
        self.assertEqual(parametros["corte"]["in"], "query")
        self.assertFalse(parametros["corte"].get("required", False))
        for estado in ("200", "400", "401", "403", "404", "503"):
            self.assertIn(estado, operacion["responses"])
        esquema = json.dumps(operacion["responses"]["200"])
        self.assertIn("EstadoEquipaje", esquema)
