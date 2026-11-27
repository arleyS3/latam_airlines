#!/usr/bin/env python3
"""Pruebas de comportamiento del esqueleto del servicio (T01 · S2).

Cubren las reglas verificables de ``S2`` y del contrato que gobierna cualquier
endpoint según ``AGENT.md`` §4:

- el servicio existe en ``api/app/main.py`` y arranca sin base de datos;
- ``GET /api/v1/salud`` responde el sobre único con exactamente ``ok``,
  ``datos``, ``error``, ``meta`` y ``avisos``, en ese orden (``S2``/§4.1);
- ``meta`` contiene exactamente ``traza_id``, ``api``, ``recurso``,
  ``generado_en``, ``corte_utc``, ``origen`` y ``version_datos`` (§4.1);
- ``meta.recurso`` usa la forma ``<dominio>.<accion>`` (§4.2);
- las fechas viajan en UTC ISO-8601 con ``Z`` y ``corte_utc`` es ``null``
  porque la salud no depende de un corte temporal (§4.2);
- el contrato se publica en ``/api/v1/openapi.json`` con el **mismo**
  documento en ``local`` y en ``produccion`` (§4.4);
- ``/api/v1/docs`` es pública: fuera de ``produccion`` es interactiva y en
  ``produccion`` se sirve la misma Swagger UI en **modo de solo consulta**
  (``supportedSubmitMethods`` vacío, ``validatorUrl`` nulo y
  ``persistAuthorization`` falso), mientras ``/api/v1/redoc`` sigue
  deshabilitada (§4.4);
- las rutas protegidas siguen exigiendo token en ``produccion``: la
  documentación pública no abre ninguna de ellas.
- el healthcheck no exige token y no importa el driver de Postgres: el
  servicio se evalúa sin base viva.

Ejecución::

    python3 -m unittest discover -s api/pruebas/salud -v

Si el intérprete no tiene FastAPI instalada, las pruebas se omiten con motivo
explícito: no se descarga ni se instala nada.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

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
FECHA_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )


def cargar_app(**variables: str) -> object:
    """Construye la app con las variables de entorno indicadas.

    ``app/main.py`` lee ``ENTORNO`` al construir la aplicación, así que cada
    escenario recarga el módulo y restaura el entorno al terminar.
    """

    previo = {clave: os.environ.get(clave) for clave in variables}
    try:
        for clave, valor in variables.items():
            os.environ[clave] = valor
        import app.main as modulo

        return importlib.reload(modulo).app
    finally:
        for clave, valor in previo.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class SaludTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cliente = TestClient(cargar_app(ENTORNO="local"))

    def test_salud_responde_el_sobre_unico_sin_token(self) -> None:
        respuesta = self.cliente.get("/api/v1/salud")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsInstance(sobre["datos"], dict)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["avisos"], [])

    def test_salud_declara_el_estado_en_datos(self) -> None:
        sobre = self.cliente.get("/api/v1/salud").json()

        self.assertEqual(sobre["datos"]["estado"], "ok")
        self.assertIsInstance(sobre["datos"]["version"], str)
        self.assertTrue(sobre["datos"]["version"])

    def test_meta_tiene_las_siete_claves_del_contrato(self) -> None:
        meta = self.cliente.get("/api/v1/salud").json()["meta"]

        self.assertEqual(list(meta), CLAVES_META)
        self.assertEqual(meta["api"], "v1")
        self.assertEqual(meta["recurso"], "salud.estado")
        self.assertIsNone(meta["corte_utc"])
        self.assertIsInstance(meta["origen"], str)
        self.assertTrue(meta["origen"])
        self.assertIsInstance(meta["version_datos"], str)
        self.assertTrue(meta["version_datos"])
        self.assertRegex(meta["generado_en"], FECHA_UTC)

    def test_cada_peticion_trae_su_propia_traza(self) -> None:
        primera_respuesta = self.cliente.get("/api/v1/salud")
        segunda_respuesta = self.cliente.get("/api/v1/salud")
        primera = primera_respuesta.json()["meta"]["traza_id"]
        segunda = segunda_respuesta.json()["meta"]["traza_id"]

        self.assertEqual(uuid.UUID(primera).version, 4)
        self.assertEqual(uuid.UUID(segunda).version, 4)
        self.assertNotEqual(primera, segunda)
        self.assertEqual(primera_respuesta.headers["x-traza-id"], primera)
        self.assertEqual(segunda_respuesta.headers["x-traza-id"], segunda)

    def test_repetir_la_consulta_no_cambia_el_datos(self) -> None:
        primera = self.cliente.get("/api/v1/salud")
        segunda = self.cliente.get("/api/v1/salud")

        self.assertEqual(primera.status_code, 200)
        self.assertEqual(segunda.status_code, 200)
        self.assertEqual(primera.json()["datos"], segunda.json()["datos"])
        self.assertEqual(primera.json()["error"], None)

    def test_el_contrato_se_publica_en_openapi_de_salud(self) -> None:
        respuesta = self.cliente.get("/api/v1/openapi.json")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        documento = respuesta.json()
        self.assertIn("/api/v1/salud", documento["paths"])
        self.assertIn("get", documento["paths"]["/api/v1/salud"])

    def test_docs_sigue_activa_fuera_de_produccion(self) -> None:
        self.assertEqual(self.cliente.get("/api/v1/docs").status_code, 200)

    def docs_de_produccion(self) -> str:
        """HTML de ``/api/v1/docs`` con la app construida en ``produccion``."""

        cliente = TestClient(cargar_app(ENTORNO="produccion"))
        respuesta = cliente.get("/api/v1/docs")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        return respuesta.text

    def test_docs_se_publica_sin_token_en_produccion(self) -> None:
        cliente = TestClient(cargar_app(ENTORNO="produccion"))

        respuesta = cliente.get("/api/v1/docs")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertIn("text/html", respuesta.headers["content-type"])
        self.assertIn("SwaggerUIBundle", respuesta.text)
        self.assertIn("url: '/api/v1/openapi.json'", respuesta.text)
        self.assertEqual(cliente.get("/api/v1/openapi.json").status_code, 200)
        self.assertEqual(cliente.get("/api/v1/salud").status_code, 200)

    def test_la_ui_de_produccion_no_ejecuta_peticiones(self) -> None:
        html = self.docs_de_produccion()

        self.assertIn('"supportedSubmitMethods": []', html)

    def test_la_ui_de_produccion_no_manda_el_contrato_al_validador(self) -> None:
        html = self.docs_de_produccion()

        self.assertIn('"validatorUrl": null', html)
        self.assertNotIn("validator.swagger.io", html)

    def test_la_ui_de_produccion_no_persiste_autorizacion(self) -> None:
        html = self.docs_de_produccion()

        self.assertIn('"persistAuthorization": false', html)
        self.assertNotIn("localStorage", html)
        self.assertNotIn("sessionStorage", html)

    def test_redoc_sigue_deshabilitada_en_produccion(self) -> None:
        cliente = TestClient(cargar_app(ENTORNO="produccion"))

        self.assertEqual(cliente.get("/api/v1/redoc").status_code, 404)
        self.assertEqual(cliente.get("/api/v1/openapi.json").status_code, 200)

    def test_el_contrato_publicado_no_cambia_con_el_entorno(self) -> None:
        local = self.cliente.get("/api/v1/openapi.json").json()
        produccion = TestClient(cargar_app(ENTORNO="produccion"))
        publicado = produccion.get("/api/v1/openapi.json").json()

        self.assertEqual(local, publicado)

    def test_la_ui_fuera_de_produccion_sigue_siendo_interactiva(self) -> None:
        for entorno in ("local", "demo"):
            with self.subTest(entorno=entorno):
                cliente = TestClient(cargar_app(ENTORNO=entorno))
                respuesta = cliente.get("/api/v1/docs")

                self.assertEqual(respuesta.status_code, 200, respuesta.text)
                self.assertNotIn("supportedSubmitMethods", respuesta.text)
                self.assertNotIn("validatorUrl", respuesta.text)
                self.assertNotIn("persistAuthorization", respuesta.text)

    def test_las_rutas_protegidas_siguen_pidiendo_token_en_produccion(self) -> None:
        cliente = TestClient(cargar_app(ENTORNO="produccion"))
        rutas = (
            ("/api/v1/rampa/alertas", "/api/v1/rampa/alertas", "rampa.alertas"),
            (
                "/api/v1/rampa/ruta?origen=LIM01&destino=LIM06",
                "/api/v1/rampa/ruta",
                "rampa.ruta",
            ),
            (
                "/api/v1/panel/decisiones",
                "/api/v1/panel/decisiones",
                "panel.decisiones",
            ),
        )

        for peticion, ruta, recurso in rutas:
            respuesta = cliente.get(peticion)

            self.assertEqual(respuesta.status_code, 401, f"{peticion}: {respuesta.text}")
            sobre = respuesta.json()
            self.assertIs(sobre["ok"], False)
            self.assertIsNone(sobre["datos"])
            self.assertEqual(sobre["error"]["codigo"], "NO_AUTENTICADO")
            self.assertEqual(
                sobre["error"]["mensaje"],
                "Falta el token de acceso o no es válido.",
            )
            self.assertEqual(sobre["error"]["detalle"], {"ruta": ruta})
            self.assertEqual(sobre["meta"]["recurso"], recurso)
            self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])

    def test_la_salud_no_importa_el_driver_de_postgres(self) -> None:
        entorno = {
            clave: valor
            for clave, valor in os.environ.items()
            if clave not in {"DATABASE_URL", "SUPABASE_URL", "SUPABASE_JWT_AUD"}
        }

        resultado = subprocess.run(
            [
                sys.executable,
                "-c",
                "import app.main, sys; print('psycopg' in sys.modules)",
            ],
            cwd=str(RAIZ_API),
            capture_output=True,
            text=True,
            env=entorno,
            timeout=120,
        )

        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(resultado.stdout.strip(), "False", resultado.stderr)

    def test_conserva_los_valores_previos_de_datos_y_meta(self) -> None:
        """T10 trasladó la salud al router y al sobre tipado sin cambiar valores.

        Fija la respuesta que la unidad T01 ya servía, para que el sobre único
        no altere ni un valor del healthcheck.
        """

        respuesta = self.cliente.get("/api/v1/salud")
        sobre = respuesta.json()

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(sobre["datos"], {"estado": "ok", "version": "1.0.0"})
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["avisos"], [])
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], "salud.estado")
        self.assertEqual(sobre["meta"]["origen"], "servicio")
        self.assertEqual(sobre["meta"]["version_datos"], "no_aplica")
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])


if __name__ == "__main__":
    unittest.main()
