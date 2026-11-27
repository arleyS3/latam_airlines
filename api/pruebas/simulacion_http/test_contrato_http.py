#!/usr/bin/env python3
"""Contrato publicado del avance de simulación (T13 · S3·S8 · §4.4, §5.5).

Sin base de datos ni Docker: la app real de ``app.main`` publica su OpenAPI y
responde las rutas que no necesitan almacén. La suite fija:

- ``POST /api/v1/simulacion/avanzar`` existe con su ``summary``,
  ``description``, su tag y el requisito de seguridad Bearer, heredado de la
  dependencia de identidad (§8);
- la cabecera ``Idempotency-Key`` es obligatoria en el contrato (§4.2, §5.5);
- el cuerpo es ``SolicitudAvance`` (``pasos`` entero 1–100000 por defecto 1 y
  ``hasta_utc`` opcional) y la respuesta declara ``Sobre[AvanceSimulacion]``
  con los ocho campos de §5.5 y el catálogo de errores de la ruta, incluidos
  ``409`` y el ``503`` de dependencia;
- las rutas ya publicadas (salud, estado de equipaje y las dos de rampa)
  siguen presentes con su seguridad y sus parámetros: la integración no
  reescribe el contrato anterior;
- en runtime, la salud sigue sin token y las rutas protegidas siguen
  rechazando sin token con el sobre de §4.3 (la ruta nueva incluida).

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/simulacion_http -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:  # pragma: no cover - la suite ya lo agregó
    sys.path.insert(0, str(RAIZ_API))

RUTA = "/api/v1/simulacion/avanzar"
RUTA_SALUD = "/api/v1/salud"
RUTA_ESTADO = "/api/v1/equipajes/{codigo}/estado"
RUTA_ALERTAS = "/api/v1/rampa/alertas"
RUTA_ALERTA = "/api/v1/rampa/alertas/{alerta_id}"
ESQUEMA = "SupabaseJwt"
REQUISITO = [{ESQUEMA: []}]
CABECERA = "Idempotency-Key"

#: Los ocho campos de ``datos`` en el orden de §5.5.
CLAVES_DATOS = [
    "simulacion_id",
    "paso",
    "reloj_utc",
    "estado",
    "idempotente",
    "eventos_generados",
    "alertas_generadas",
    "proximo_paso_utc",
]

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
MENSAJES = {
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
}


def _aplicacion() -> Any:
    """App real sin verificador inyectado: sin token se rechaza antes de la base."""

    from app.main import crear_app

    return crear_app()


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class DocumentoPublicado(unittest.TestCase):
    """§4.4: la ruta nueva se publica tipada sobre el contrato existente."""

    @classmethod
    def setUpClass(cls) -> None:
        with TestClient(_aplicacion()) as cliente:
            cls.documento = cliente.get("/api/v1/openapi.json").json()

    def _operacion(self) -> dict[str, Any]:
        return self.documento["paths"][RUTA]["post"]

    def _esquema(self, nombre: str) -> dict[str, Any]:
        return self.documento["components"]["schemas"][nombre]

    def test_la_ruta_nueva_declara_seguridad_bearer_y_su_tag(self) -> None:
        operacion = self._operacion()

        self.assertEqual(operacion["security"], REQUISITO)
        self.assertEqual(operacion["tags"], ["simulacion"])
        self.assertTrue(operacion["summary"])
        self.assertTrue(operacion["description"])
        # §4.2: POST exige la cabecera de idempotencia.
        parametros = {p["name"]: p for p in operacion["parameters"]}
        self.assertIn(CABECERA, parametros)
        self.assertEqual(parametros[CABECERA]["in"], "header")
        self.assertTrue(parametros[CABECERA]["required"])

    def test_el_cuerpo_es_el_modelo_tipado_de_la_solicitud(self) -> None:
        cuerpo = self._operacion()["requestBody"]

        self.assertTrue(cuerpo["required"])
        self.assertEqual(
            cuerpo["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/SolicitudAvance",
        )
        esquema = self._esquema("SolicitudAvance")
        self.assertEqual(list(esquema["properties"]), ["pasos", "hasta_utc"])
        self.assertFalse(esquema["additionalProperties"])
        pasos = esquema["properties"]["pasos"]
        self.assertEqual(pasos["type"], "integer")
        self.assertEqual(pasos["default"], 1)
        self.assertEqual(pasos["minimum"], 1)
        self.assertEqual(pasos["maximum"], 100000)
        # ``hasta_utc`` opcional: número con ``null`` en ``anyOf``.
        hasta = esquema["properties"]["hasta_utc"]
        self.assertIn("anyOf", hasta)
        self.assertIn({"type": "null"}, hasta["anyOf"])

    def test_la_respuesta_declara_los_ocho_campos_y_su_catalogo(self) -> None:
        operacion = self._operacion()

        self.assertEqual(
            operacion["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/Sobre_AvanceSimulacion_",
        )
        for estado in ("400", "401", "403", "409", "500", "503"):
            self.assertIn(estado, operacion["responses"])
        self.assertEqual(
            operacion["responses"]["409"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/Sobre_NoneType_",
        )
        esquema = self._esquema("AvanceSimulacion")
        self.assertEqual(list(esquema["properties"]), CLAVES_DATOS)
        self.assertFalse(esquema["additionalProperties"])
        estado = esquema["properties"]["estado"]
        self.assertEqual(set(estado["enum"]), {"EN_CURSO", "TERMINAL"})
        self.assertIn("anyOf", esquema["properties"]["proximo_paso_utc"])
        self.assertEqual(esquema["properties"]["paso"]["type"], "integer")
        self.assertEqual(esquema["properties"]["idempotente"]["type"], "boolean")

    def test_las_rutas_anteriores_siguen_publicadas(self) -> None:
        rutas = self.documento["paths"]

        for ruta in (RUTA_SALUD, RUTA_ESTADO, RUTA_ALERTAS, RUTA_ALERTA):
            self.assertIn(ruta, rutas)
        # El healthcheck sigue sin requisito de seguridad (§4/§5).
        for operacion in rutas[RUTA_SALUD].values():
            self.assertNotIn("security", operacion)
        # Toda ruta distinta de salud exige el esquema Bearer.
        for ruta, operaciones in rutas.items():
            if ruta == RUTA_SALUD:
                continue
            for metodo, operacion in operaciones.items():
                if metodo not in ("get", "post", "put", "patch", "delete"):
                    continue
                with self.subTest(ruta=ruta, metodo=metodo):
                    self.assertEqual(operacion["security"], REQUISITO)
        self.assertIn(ESQUEMA, self.documento["components"]["securitySchemes"])

    def test_las_rutas_anteriores_conservan_sus_parametros(self) -> None:
        estado = self.documento["paths"][RUTA_ESTADO]["get"]
        codigo = {p["name"]: p for p in estado["parameters"]}["codigo"]
        self.assertEqual(codigo["schema"]["pattern"], "^BAG-\\d{6}$")
        self.assertEqual(
            estado["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/Sobre_EstadoEquipaje_",
        )

        alertas = self.documento["paths"][RUTA_ALERTAS]["get"]
        parametros = {p["name"] for p in alertas["parameters"]}
        self.assertEqual(
            parametros, {"airport", "estado", "prioridad", "limite", "cursor"}
        )
        detalle = self.documento["paths"][RUTA_ALERTA]["get"]
        alerta_id = {p["name"]: p for p in detalle["parameters"]}["alerta_id"]
        self.assertEqual(alerta_id["schema"]["pattern"], "^ALT-\\d{5}$")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class RutasPreservadas(unittest.TestCase):
    """PRESERVE: salud, estado, rampa y autenticación mantienen su respuesta."""

    def setUp(self) -> None:
        self._entorno = __import__("os").environ.pop("DATABASE_URL", None)

    def tearDown(self) -> None:
        import os

        if self._entorno is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = self._entorno

    def _afirmar_401(self, respuesta: Any) -> None:
        self.assertEqual(respuesta.status_code, 401, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertEqual(sobre["error"]["codigo"], "NO_AUTENTICADO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES["NO_AUTENTICADO"])
        self.assertIsNone(sobre["datos"])

    def test_la_salud_sigue_sin_token_ni_base(self) -> None:
        with TestClient(_aplicacion()) as cliente:
            respuesta = cliente.get(RUTA_SALUD)

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["estado"], "ok")
        self.assertEqual(respuesta.json()["meta"]["recurso"], "salud.estado")
        self.assertIsNone(respuesta.json()["meta"]["corte_utc"])

    def test_las_rutas_protegidas_siguen_rechazando_sin_token(self) -> None:
        with TestClient(_aplicacion()) as cliente:
            estado = cliente.get("/api/v1/equipajes/BAG-000040/estado")
            alertas = cliente.get(RUTA_ALERTAS)
            alerta = cliente.get("/api/v1/rampa/alertas/ALT-00001")
            avance = cliente.post(
                RUTA,
                json={"pasos": 1, "hasta_utc": None},
                headers={CABECERA: "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"},
            )

        for respuesta in (estado, alertas, alerta, avance):
            with self.subTest(ruta=respuesta.request.url.path):
                self._afirmar_401(respuesta)
        # La ruta nueva está registrada: su recurso ya no es ``api.error``.
        self.assertEqual(avance.json()["meta"]["recurso"], "simulacion.avanzar")


if __name__ == "__main__":
    unittest.main()
