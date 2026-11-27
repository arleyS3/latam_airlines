#!/usr/bin/env python3
"""El snapshot literal del OpenAPI es el contrato publicado (T15 · S2·S3).

Reglas verificables del corte:

- ``api/pruebas/contrato/snapshot_openapi.json`` es el documento **real** que
  publica ``crear_app()`` en ``/api/v1/openapi.json``, copiado byte a byte en
  su forma canónica: claves ordenadas, UTF-8 sin BOM, sangría de dos espacios,
  salto de línea final y **sin marcas de tiempo**. Un cambio de contrato que no
  regenere el snapshot hace fallar esta prueba (``AGENT.md`` §4.4).
- El snapshot publica exactamente las **once** rutas del corte: la salud y las
  diez rutas del contrato (§5), incluida la decisión de la alerta (``POST`` y
  ``GET`` de ``/rampa/alertas/{id}/decision``, ``T20``), el what-if de
  cierre de tramos (``GET /rampa/ruta``, ``S12``), las métricas publicadas del
  modelo (``GET /modelo/metricas``, ``T25``), el perfil retrospectivo por
  vuelo (``GET /vuelos/{vuelo_id}/perfil``, ``T26``) y el agregado de
  decisiones del panel (``GET /panel/decisiones``, ``T3``). Una
  ruta extra o faltante es un cambio de contrato, no un detalle de
  implementación.
- Las diez rutas protegidas declaran el esquema ``http``/``bearer`` y publican
  ``429 LIMITE_EXCEDIDO`` (§8); la salud no exige token ni cobra límite.
- El documento es **estable**: construir la app dos veces produce el mismo
  documento canónico, así que el snapshot no depende del reloj ni del orden de
  un ``dict``.

La copia se regenera con el ayudante de la unidad, nunca a mano::

    api/.venv/bin/python api/scripts/exportar_openapi.py --solo-snapshot

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/contrato -v

Sin red, sin base y sin credenciales. Si el intérprete no tiene las
dependencias del servicio, las pruebas se omiten con motivo explícito.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

RUTA_SNAPSHOT = Path(__file__).resolve().parent / "snapshot_openapi.json"
RUTA_OPENAPI = "/api/v1/openapi.json"

#: Las once rutas del corte: salud más las diez del contrato (§5).
RUTA_SALUD = "/api/v1/salud"
RUTAS_PROTEGIDAS = {
    "/api/v1/equipajes/{codigo}/estado",
    "/api/v1/rampa/alertas",
    "/api/v1/rampa/alertas/{alerta_id}",
    # Decisión humana de la alerta (T20, 011_decision_alerta.sql): el mismo
    # recurso escrito (POST) y leído (GET).
    "/api/v1/rampa/alertas/{alerta_id}/decision",
    # What-if de cierre de tramos (S12): informa, no decide ni persiste.
    "/api/v1/rampa/ruta",
    "/api/v1/copiloto/consultas",
    "/api/v1/simulacion/avanzar",
    # Métricas publicadas del modelo predictivo (T25, 012_metricas_modelo.sql):
    # auditoría de solo lectura, sin datos por fila.
    "/api/v1/modelo/metricas",
    # Perfil retrospectivo por vuelo (T26, 013_perfil_vuelo.sql): lectura
    # acotada del lote K-Means; no es un puntaje de riesgo.
    "/api/v1/vuelos/{vuelo_id}/perfil",
    # Agregado de decisiones del panel (T3, 011_decision_alerta.sql): conteos
    # por rol y aeropuerto, sin una sola fila de alerta ni de decisión.
    "/api/v1/panel/decisiones",
}
RUTAS_PUBLICADAS = RUTAS_PROTEGIDAS | {RUTA_SALUD}

#: Nombre del esquema de seguridad publicado (§5, §8).
ESQUEMA = "SupabaseJwt"
REQUISITO: list[dict[str, list[str]]] = [{ESQUEMA: []}]
METODOS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
#: Sobres de error que publica ``429 LIMITE_EXCEDIDO`` (§4.3).
REF_SOBRE_ERROR = "#/components/schemas/Sobre_NoneType_"

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    from app.main import crear_app
except ModuleNotFoundError as error:  # pragma: no cover
    if error.name not in {"fastapi", "httpx", "pydantic", "starlette"}:
        raise
    TestClient = None  # type: ignore[assignment]
    crear_app = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )
else:
    MOTIVO_OMISION = ""


def documento_publicado() -> dict[str, Any]:
    """Documento OpenAPI que publica una app recién construida, sin red ni base."""

    app = crear_app()
    respuesta = TestClient(app).get(RUTA_OPENAPI)
    if respuesta.status_code != 200:  # pragma: no cover - defensa
        raise AssertionError(f"openapi no publicado: {respuesta.status_code}")
    return respuesta.json()


def canonico(documento: dict[str, Any]) -> bytes:
    """Forma canónica del snapshot: ordenada, UTF-8, sin BOM y sin reloj."""

    texto = json.dumps(documento, ensure_ascii=False, indent=2, sort_keys=True)
    return (texto + "\n").encode("utf-8")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class SnapshotIgualAlDocumentoVivoTest(unittest.TestCase):
    """El archivo commiteado es el documento vivo, byte a byte."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.documento = documento_publicado()

    def test_el_snapshot_existe_y_es_json_valido(self) -> None:
        self.assertTrue(
            RUTA_SNAPSHOT.is_file(),
            f"falta el snapshot literal {RUTA_SNAPSHOT}; regenéralo con el ayudante",
        )

    def test_el_documento_vivo_es_igual_al_snapshot(self) -> None:
        self.assertTrue(RUTA_SNAPSHOT.is_file(), f"falta el snapshot {RUTA_SNAPSHOT}")

        try:
            contenido = RUTA_SNAPSHOT.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:  # pragma: no cover - defensa
            self.fail(f"el snapshot no está en UTF-8: {error}")

        self.assertEqual(
            json.loads(contenido),
            self.documento,
            "el contrato cambió sin regenerar el snapshot: "
            "api/.venv/bin/python api/scripts/exportar_openapi.py --solo-snapshot",
        )

    def test_el_snapshot_es_byte_a_byte_la_forma_canonica(self) -> None:
        self.assertTrue(RUTA_SNAPSHOT.is_file(), f"falta el snapshot {RUTA_SNAPSHOT}")

        commiteado = RUTA_SNAPSHOT.read_bytes()
        esperado = canonico(self.documento)

        self.assertFalse(commiteado.startswith(b"\xef\xbb\xbf"), "el snapshot lleva BOM")
        self.assertTrue(commiteado.endswith(b"\n"), "el snapshot no termina en salto")
        self.assertFalse(commiteado.endswith(b"\n\n"), "el snapshot tiene un salto de más")
        self.assertEqual(
            commiteado,
            esperado,
            "el snapshot no está en forma canónica (claves ordenadas, UTF-8, "
            "dos espacios, sin marcas de tiempo)",
        )

    def test_el_snapshot_no_guarda_marcas_de_tiempo(self) -> None:
        texto = RUTA_SNAPSHOT.read_text(encoding="utf-8")

        # ``meta.generado_en`` solo aparece en las respuestas, nunca en el
        # documento: un timestamp en el snapshot lo volvería irreproducible.
        self.assertNotIn("generado_en\": \"20", texto)

    def test_la_forma_canonica_es_estable(self) -> None:
        # Regenerar el documento desde la app no cambia ni un byte.
        segundo = documento_publicado()

        self.assertEqual(canonico(self.documento), canonico(segundo))

    def test_el_documento_sigue_siendo_json_servido_por_la_ruta(self) -> None:
        # PRESERVE: la ruta publicada de siempre sigue respondiendo el
        # documento (``AGENT.md`` §4.4, servicio ``GET /api/v1/openapi.json``).
        respuesta = TestClient(crear_app()).get(RUTA_OPENAPI)

        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("application/json", respuesta.headers["content-type"])
        self.assertIn("paths", respuesta.json())


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class SnapshotDelCorteTest(unittest.TestCase):
    """El snapshot fija las diez rutas protegidas, el Bearer y el 429."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.documento = json.loads(RUTA_SNAPSHOT.read_text(encoding="utf-8"))
        cls.rutas = cls.documento["paths"]

    def test_publica_exactamente_las_once_rutas_del_corte(self) -> None:
        self.assertEqual(set(self.rutas), RUTAS_PUBLICADAS)

    def test_la_salud_no_exige_esquema_ni_publica_limite(self) -> None:
        operacion = self.rutas[RUTA_SALUD]["get"]

        self.assertNotIn("security", operacion)
        self.assertNotIn("429", operacion["responses"])

    def test_las_diez_rutas_protegidas_exigen_bearer_y_429(self) -> None:
        for ruta in sorted(RUTAS_PROTEGIDAS):
            with self.subTest(ruta=ruta):
                operaciones = [
                    operacion
                    for metodo, operacion in self.rutas[ruta].items()
                    if metodo in METODOS
                ]
                self.assertTrue(operaciones, f"{ruta} no publica operaciones")

                for operacion in operaciones:
                    self.assertEqual(operacion["security"], REQUISITO)
                    limite = operacion["responses"]["429"]
                    self.assertEqual(
                        limite["content"]["application/json"]["schema"]["$ref"],
                        REF_SOBRE_ERROR,
                    )

    def test_el_documento_no_impone_un_requisito_global(self) -> None:
        self.assertNotIn("security", self.documento)

    def test_el_esquema_declarado_es_http_bearer_jwt(self) -> None:
        esquema = self.documento["components"]["securitySchemes"][ESQUEMA]

        self.assertEqual(esquema["type"], "http")
        self.assertEqual(esquema["scheme"], "bearer")
        self.assertEqual(esquema["bearerFormat"], "JWT")

    def test_los_tipos_del_sobre_unico_se_publican_una_sola_vez(self) -> None:
        # §4.4: el sobre se define una vez y las rutas lo referencian.
        esquemas = self.documento["components"]["schemas"]

        self.assertIn("Sobre_EstadoSalud_", esquemas)
        self.assertIn("Sobre_EstadoEquipaje_", esquemas)
        self.assertIn("Sobre_Lista_AlertaResumen__", esquemas)
        self.assertIn("Sobre_AlertaDetalle_", esquemas)
        self.assertIn("Sobre_EvaluacionRuta_", esquemas)
        self.assertIn("Sobre_ConsultaCopiloto_", esquemas)
        self.assertIn("Sobre_AvanceSimulacion_", esquemas)
        self.assertIn("Sobre_DecisionEjecutada_", esquemas)
        self.assertIn("Sobre_DecisionRegistrada_", esquemas)
        self.assertIn("Sobre_MetricasModelo_", esquemas)
        self.assertIn("Sobre_PerfilVuelo_", esquemas)


if __name__ == "__main__":
    unittest.main()
