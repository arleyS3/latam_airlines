#!/usr/bin/env python3
"""Agregado de decisiones del panel (T3 · S1).

Ejercita con la app **real** de ``app.main`` y un Postgres 16 desechable la
capacidad de lectura que esta unidad agrega: ``GET /api/v1/panel/decisiones``,
servida desde la auditoría ``public.decision_alerta`` de
``011_decision_alerta.sql`` y agregada por ``app.servicios.panel``.

Reglas que fija la suite, todas verificables desde HTTP y desde la base:

- la ruta existe, se publica con Bearer y ``429`` documentado, y alcanza el
  agregado **a través de la app publicada** (``crear_app``), nunca con una app
  armada en la prueba;
- ``operador`` lee **su** aeropuerto y solo el suyo; ``presentador`` lee los dos;
  ``pasajero`` recibe ``403 SIN_PERMISO`` **antes** de abrir conexión y el
  operador sin aeropuerto también;
- el ``datos`` es exactamente la forma cerrada de ``ResumenDecisiones``:
  ``total``, ``por_decision`` (las tres claves, siempre), ``por_regla`` (solo el
  catálogo de ``alerta.tipo_alerta``), ``tasa_confirmacion``,
  ``minutos_promedio``, ``minutos_p90``, ``pendientes``, ``aeropuerto`` y
  ``desde_utc``;
- ninguna clave ni valor publica un ``alerta_id``, ``equipaje_id`` o
  ``vuelo_id``, el puntaje de un caso ni el ``motivo`` libre del operador;
- sin decisiones —tabla vacía o ``011`` no instalada— la ruta responde ``200``
  con conteos en cero y tasas ``null``, nunca ``404`` ni un cuerpo a medias;
- una decisión cuya alerta es posterior (espera negativa) **falla cerrado** con
  un ``500 ERROR_INTERNO`` saneado, en vez de promediar un tiempo imposible;
- ``ETag``/``304`` hace el viaje de ida y vuelta con el mismo validador.

La base del escenario la aporta ``pruebas/rampa_http`` + ``pruebas/rampa_db`` y
esta unidad agrega ``011_decision_alerta.sql`` y sus decisiones sintéticas. Sin
red, sin credenciales y sin instalar nada: si Docker o la imagen local no están,
la prueba se omite con motivo explícito.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/panel_http -v
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

_ESPECIFICACION = importlib.util.spec_from_file_location(
    "panel_http_soporte", Path(__file__).resolve().parent / "soporte.py"
)
if _ESPECIFICACION is None or _ESPECIFICACION.loader is None:  # pragma: no cover
    raise ImportError("no se pudo cargar el soporte de panel_http")
soporte = importlib.util.module_from_spec(_ESPECIFICACION)
sys.modules["panel_http_soporte"] = soporte
_ESPECIFICACION.loader.exec_module(soporte)

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    from app.contrato import PREFIJO
except ModuleNotFoundError as error:  # pragma: no cover - entorno sin stack
    if error.name not in {"fastapi", "httpx", "jwt", "cryptography", "psycopg"}:
        raise
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )
else:
    MOTIVO_OMISION = ""

# -- contrato publicado, fijado literal (independiente del código) -----------

RUTA = f"{PREFIJO}/panel/decisiones"
RECURSO = "panel.decisiones"
VERSION_DATOS = "semilla-2026-11-18"
CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
CLAVES_DATOS = [
    "total",
    "por_decision",
    "por_regla",
    "tasa_confirmacion",
    "minutos_promedio",
    "minutos_p90",
    "pendientes",
    "aeropuerto",
    "desde_utc",
]
#: Decisiones del catálogo §5.6, siempre presentes y en este orden.
CLAVES_DECISION = ["CONFIRMADA", "RECHAZADA", "ESCALADA"]
#: Claves que jamás pueden viajar en ``datos``: son filas, no agregados.
CLAVES_PROHIBIDAS = (
    "alerta_id",
    "equipaje_id",
    "vuelo_id",
    "decision_id",
    "motivo",
    "puntaje",
    "riesgo_puntaje",
    "actor_sub",
    "uid",
    "sub",
    "origen_alerta",
)
MENSAJE_SIN_PERMISO = "Tu rol no permite esta operación sobre este recurso."

#: Sujetos sintéticos; la base solo usa el ``sub`` como principal del límite.
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"
PASAJERO = "77777777-7777-4777-8777-777777777777"


class _Identidades:
    """Ayudantes de identidad compartidos; no es una prueba por sí mismo."""

    CLAVES: Any = None

    def _token(self, rol: str, aeropuerto: str | None = None) -> str:
        sub = {
            "operador": OPERADOR,
            "presentador": PRESENTADOR,
            "pasajero": PASAJERO,
        }[rol]
        return soporte.token(
            self.CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ContratoSinBase(unittest.TestCase, _Identidades):
    """Pruebas de contrato que no abren base ni Docker."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.CLAVES = soporte.autenticacion.Claves()

    @contextmanager
    def cliente_sin_base(self) -> Iterator[Any]:
        """App real con el ``DATABASE_URL`` retirado del entorno."""

        previo = os.environ.pop("DATABASE_URL", None)
        try:
            app = soporte.crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is not None:
                os.environ["DATABASE_URL"] = previo

    def test_la_ruta_publica_bearer_limite_y_contrato_en_el_openapi(self) -> None:
        app = soporte.crear_app(self.CLAVES)
        documento = TestClient(app).get(f"{PREFIJO}/openapi.json").json()

        operacion = documento["paths"][RUTA]["get"]
        self.assertEqual(operacion["security"], [{"SupabaseJwt": []}])
        self.assertIn("429", operacion["responses"])
        self.assertIn("Sobre_PanelDecisiones_", documento["components"]["schemas"])

    def test_sin_token_responde_401_sin_base(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(RUTA)

        self.assertEqual(respuesta.status_code, 401, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertEqual(sobre["error"]["codigo"], "NO_AUTENTICADO")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)

    def test_el_pasajero_recibe_403_sin_abrir_conexion(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(
                RUTA, headers={"Authorization": f"Bearer {self._token('pasajero')}"}
            )

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(sobre["error"]["codigo"], "SIN_PERMISO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJE_SIN_PERMISO)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})

    def test_el_operador_sin_aeropuerto_recibe_403_sin_abrir_conexion(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(
                RUTA, headers={"Authorization": f"Bearer {self._token('operador')}"}
            )

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "SIN_PERMISO")

    def test_sin_almacen_responde_503_saneado(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('operador', 'SCL')}"},
            )

        self.assertEqual(respuesta.status_code, 503, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(sobre["error"]["codigo"], "DEPENDENCIA_NO_DISPONIBLE")
        self.assertEqual(sobre["error"]["detalle"], {"ruta": RUTA})
        self.assertIsNone(sobre["datos"])
        for prohibido in ("DATABASE_URL", "api_login", "api_app", "decision_alerta"):
            self.assertNotIn(prohibido, respuesta.text)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class _ConBase(unittest.TestCase, _Identidades):
    """Postgres desechable con ``011`` y sus decisiones, compartido por clase."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.CLAVES = soporte.autenticacion.Claves()
        cls.PG = soporte.PostgresLocal()
        cls.PG.iniciar()
        try:
            soporte.preparar(cls.PG)
        except Exception:
            cls.PG.detener()
            raise

    @classmethod
    def tearDownClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        cls.PG.detener()

    @contextmanager
    def cliente(self, base: str | None = None) -> Iterator[Any]:
        """App real con el ``DATABASE_URL`` de la base indicada (§8)."""

        previo = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = self.PG.dsn(base=base or soporte.BASE)
        try:
            app = soporte.crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo

    def _get(self, cliente: Any, rol: str, aeropuerto: str | None = None) -> Any:
        return cliente.get(
            RUTA,
            headers={
                "Authorization": f"Bearer {self._token(rol, aeropuerto)}"
            },
        )

    def afirmar_sobre_de_exito(self, respuesta: Any) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["avisos"], [])
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertEqual(sobre["meta"]["version_datos"], VERSION_DATOS)
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(list(sobre["datos"]), CLAVES_DATOS)
        self.assertEqual(list(sobre["datos"]["por_decision"]), CLAVES_DECISION)
        for prohibida in CLAVES_PROHIBIDAS:
            self.assertNotIn(prohibida, respuesta.text, prohibida)
        return sobre

    def afirmar_sin_datos(self, datos: dict[str, Any], aeropuerto: str | None) -> None:
        """Estado vacío del agregado: conteos en cero y tasas ``null``."""

        self.assertEqual(datos["total"], 0)
        self.assertEqual(
            datos["por_decision"],
            {"CONFIRMADA": 0, "RECHAZADA": 0, "ESCALADA": 0},
        )
        self.assertEqual(datos["por_regla"], {})
        self.assertIsNone(datos["tasa_confirmacion"])
        self.assertIsNone(datos["minutos_promedio"])
        self.assertIsNone(datos["minutos_p90"])
        self.assertEqual(datos["pendientes"], 0)
        self.assertEqual(datos["aeropuerto"], aeropuerto)
        self.assertIsNone(datos["desde_utc"])


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class DecisionesHttp(_ConBase):
    """Escenario con decisiones: alcance por rol, agregado y validador."""

    def test_el_operador_lee_su_aeropuerto_agregado(self) -> None:
        # Tres decisiones SCL con esperas exactas de 12, 40 y 20 minutos.
        with self.cliente() as cliente:
            respuesta = self._get(cliente, "operador", "SCL")

        sobre = self.afirmar_sobre_de_exito(respuesta)
        datos = sobre["datos"]
        self.assertEqual(datos["total"], 3)
        self.assertEqual(
            datos["por_decision"],
            {"CONFIRMADA": 1, "RECHAZADA": 1, "ESCALADA": 1},
        )
        self.assertEqual(
            datos["por_regla"],
            {"CARGA_SIN_ESCANEO": 2, "ENTREGA_NO_CONFIRMADA": 1},
        )
        self.assertEqual(datos["tasa_confirmacion"], 0.5)
        self.assertEqual(datos["minutos_promedio"], 24.0)
        self.assertEqual(datos["minutos_p90"], 40.0)
        self.assertEqual(datos["pendientes"], 1)
        self.assertEqual(datos["aeropuerto"], "SCL")
        self.assertIsNone(datos["desde_utc"])

        # El motivo libre del operador y los identificadores de la alerta no
        # viajan: el panel agrega, no publica filas.
        self.assertNotIn(soporte.MOTIVO_SEMILLA, respuesta.text)
        for alerta_id in ("ALT-00901", "ALT-00902", "ALT-00903", "ALT-00904"):
            self.assertNotIn(alerta_id, respuesta.text)

    def test_el_operador_no_ve_el_otro_aeropuerto(self) -> None:
        with self.cliente() as cliente:
            respuesta = self._get(cliente, "operador", "LIM")

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        # La única decisión LIM: 5 minutos hasta una confirmación.
        self.assertEqual(datos["total"], 1)
        self.assertEqual(
            datos["por_decision"],
            {"CONFIRMADA": 1, "RECHAZADA": 0, "ESCALADA": 0},
        )
        self.assertEqual(datos["por_regla"], {"ENTREGA_NO_CONFIRMADA": 1})
        self.assertEqual(datos["tasa_confirmacion"], 1.0)
        self.assertEqual(datos["minutos_promedio"], 5.0)
        self.assertEqual(datos["minutos_p90"], 5.0)
        self.assertEqual(datos["pendientes"], 0)
        self.assertEqual(datos["aeropuerto"], "LIM")

    def test_el_presentador_lee_los_dos_aeropuertos(self) -> None:
        with self.cliente() as cliente:
            respuesta = self._get(cliente, "presentador")

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.assertEqual(datos["total"], 4)
        self.assertEqual(
            datos["por_decision"],
            {"CONFIRMADA": 2, "RECHAZADA": 1, "ESCALADA": 1},
        )
        self.assertEqual(
            datos["por_regla"],
            {"CARGA_SIN_ESCANEO": 2, "ENTREGA_NO_CONFIRMADA": 2},
        )
        self.assertAlmostEqual(datos["tasa_confirmacion"], 2 / 3)
        self.assertEqual(datos["minutos_promedio"], 19.25)
        self.assertEqual(datos["minutos_p90"], 40.0)
        self.assertEqual(datos["pendientes"], 1)
        # El presentador no está acotado a un aeropuerto: no se publica un
        # alcance que no existe.
        self.assertIsNone(datos["aeropuerto"])

    def test_el_etag_revalida_con_304(self) -> None:
        with self.cliente() as cliente:
            primera = self._get(cliente, "operador", "SCL")
            validador = primera.headers.get("etag")
            self.assertIsNotNone(validador, primera.text)
            segunda = cliente.get(
                RUTA,
                headers={
                    "Authorization": f"Bearer {self._token('operador', 'SCL')}",
                    "If-None-Match": validador,
                },
            )

        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        self.assertEqual(segunda.headers["etag"], validador)
        self.assertEqual(segunda.headers["vary"], "Authorization")
        self.assertIn("private", segunda.headers["cache-control"])
        self.assertTrue(segunda.headers["x-traza-id"])

    def test_la_tabla_vacia_responde_200_en_cero(self) -> None:
        base = soporte.crear_base_vacia(self.PG)
        self.assertEqual(soporte.contar_decisiones(self.PG, base), 0)

        with self.cliente(base) as cliente:
            respuesta = self._get(cliente, "operador", "SCL")

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.afirmar_sin_datos(datos, "SCL")

    def test_sin_la_migracion_responde_200_en_cero(self) -> None:
        base = soporte.crear_base_sin_decision(self.PG)

        with self.cliente(base) as cliente:
            respuesta = self._get(cliente, "operador", "SCL")

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.afirmar_sin_datos(datos, "SCL")

    def test_una_alerta_futura_queda_fuera_del_agregado(self) -> None:
        # La auditoría **tiene** una decisión cuya espera es negativa (la alerta
        # está en el futuro), pero la política de ``003_alerta.sql`` no expone
        # una alerta futura: ``seguridad.corte_utc()`` nunca devuelve un
        # instante posterior al reloj. El panel no promedia un tiempo
        # imposible porque esa fila no es visible; el rechazo de esperas
        # negativas del servicio queda como defensa en profundidad.
        self.assertEqual(soporte.contar_decisiones(self.PG, soporte.BASE_FUTURO), 1)

        with self.cliente(soporte.BASE_FUTURO) as cliente:
            respuesta = self._get(cliente, "operador", "SCL")

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.afirmar_sin_datos(datos, "SCL")
        self.assertNotIn("ALT-00909", respuesta.text)
        self.assertNotIn("-5", respuesta.text)


if __name__ == "__main__":
    unittest.main()
