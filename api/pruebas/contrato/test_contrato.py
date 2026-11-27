#!/usr/bin/env python3
"""Pruebas de comportamiento del contrato único (T10 · S3 · ``AGENT.md`` §4).

Cubren las reglas verificables del corte de ``T10`` sin inventar endpoints:

- el sobre ``Sobre[T]`` se define una sola vez y el OpenAPI lo publica como
  referencia reutilizable (``$ref``), no como objeto copiado en cada ruta
  (§4.4);
- ``Sobre[T]`` es tipado y valida el discriminante de §4.1: ``ok: true`` exige
  ``datos`` no nulo y ``error`` nulo, ``ok: false`` exige lo contrario;
- ``GET /api/v1/salud`` responde el sobre y además valida contra
  ``Sobre[EstadoSalud]`` (el tipo publicado);
- toda respuesta de error —incluida la de una ruta inexistente y la de una
  validación fallida— usa el sobre de §4.1 y el catálogo exacto de §4.3, con
  ``error.traza_id == meta.traza_id == X-Traza-Id`` y sin trazas, SQL ni
  nombres de tabla en ``error.detalle``;
- la validación responde ``400 PETICION_INVALIDA`` (no el 422 por defecto de
  FastAPI) porque §4.3 fija un único código y un único HTTP por código.

Las pruebas que necesitan una validación o un fallo provocado agregan una ruta
**solo dentro de su propia instancia de app** (``crear_app()``): el servicio
publicado sigue teniendo únicamente las rutas del contrato.

Ejecución::

    python3 -m unittest discover -s api/pruebas/contrato -v

Si el intérprete no tiene FastAPI instalada, las pruebas se omiten con motivo
explícito: no se descarga ni se instala nada.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Annotated, Any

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
CLAVES_ERROR = ["codigo", "mensaje", "detalle", "traza_id"]
CLAVES_AVISO = ["codigo", "nivel", "mensaje"]

#: Catálogo exacto de ``AGENT.md`` §4.3: código, HTTP y mensaje.
CATALOGO = {
    "PETICION_INVALIDA": (
        400,
        "La petición no cumple el contrato: revisa los campos indicados en detalle.",
    ),
    "NO_AUTENTICADO": (401, "Falta el token de acceso o no es válido."),
    "SIN_PERMISO": (403, "Tu rol no permite esta operación sobre este recurso."),
    "NO_ENCONTRADO": (404, "No existe el recurso solicitado."),
    "CONFLICTO_IDEMPOTENCIA": (409, "La clave de idempotencia ya se usó con otra carga."),
    "LIMITE_EXCEDIDO": (429, "Se superó el límite de consultas. Reintenta más tarde."),
    "DEPENDENCIA_NO_DISPONIBLE": (
        503,
        "El almacén de datos no responde. Reintenta en unos segundos.",
    ),
    "ERROR_INTERNO": (
        500,
        "Ocurrió un error no esperado. Informa el identificador de traza.",
    ),
}

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi import Query
    from fastapi.testclient import TestClient
    from pydantic import ValidationError

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    Query = None  # type: ignore[assignment]
    TestClient = None  # type: ignore[assignment]
    ValidationError = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )


def resolver(documento: dict[str, Any], esquema: Any) -> Any:
    """Resuelve ``$ref`` de forma recursiva contra ``components.schemas``.

    Sirve para comprobar que el contrato publicado se puede leer completo: si
    una referencia no existe, la prueba falla con ``KeyError`` explícito.
    """

    if isinstance(esquema, dict):
        if "$ref" in esquema:
            prefijo = "#/components/schemas/"
            referencia = esquema["$ref"]
            assert referencia.startswith(prefijo), referencia
            return resolver(documento, documento["components"]["schemas"][referencia[len(prefijo) :]])
        return {clave: resolver(documento, valor) for clave, valor in esquema.items()}
    if isinstance(esquema, list):
        return [resolver(documento, item) for item in esquema]
    return esquema


def referencias(esquema: Any) -> set[str]:
    """Nombres de componentes referenciados por ``esquema`` (sin resolver)."""

    encontradas: set[str] = set()
    if isinstance(esquema, dict):
        for clave, valor in esquema.items():
            if clave == "$ref" and isinstance(valor, str):
                encontradas.add(valor)
            else:
                encontradas |= referencias(valor)
    elif isinstance(esquema, list):
        for item in esquema:
            encontradas |= referencias(item)
    return encontradas


def esquema_de(
    documento: dict[str, Any], ruta: str, metodo: str, estado: int
) -> dict[str, Any]:
    """Esquema crudo (con ``$ref``) de la respuesta ``estado`` de una ruta."""

    return documento["paths"][ruta][metodo]["responses"][str(estado)]["content"][
        "application/json"
    ]["schema"]


def cuerpo_visible(cuerpo: dict[str, Any]) -> str:
    """Serialización usada para comprobar que no se filtran internos."""

    return json.dumps(cuerpo, ensure_ascii=False)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ContratoTest(unittest.TestCase):
    def setUp(self) -> None:
        import app.main as modulo

        self.modulo = modulo
        self.app = modulo.crear_app()
        self.cliente = TestClient(self.app)

    def documento(self) -> dict[str, Any]:
        respuesta = self.cliente.get("/api/v1/openapi.json")
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        return respuesta.json()

    # --- sobre único publicado y resoluble -------------------------------

    def test_el_openapi_publica_el_sobre_como_referencia_resoluble(self) -> None:
        documento = self.documento()
        crudo = esquema_de(documento, "/api/v1/salud", "get", 200)

        self.assertEqual(list(crudo), ["$ref"], crudo)
        sobre = resolver(documento, crudo)
        self.assertEqual(
            list(sobre["properties"]), CLAVES_SOBRE, "el sobre no tiene las cinco claves"
        )
        self.assertIs(
            sobre.get("additionalProperties"),
            False,
            "el sobre debe ser tipado: sin claves adicionales",
        )

        meta_crudo = esquema_de(documento, "/api/v1/salud", "get", 200)["$ref"]
        self.assertIn(meta_crudo, referencias(crudo))
        meta = resolver(documento, sobre["properties"]["meta"])
        self.assertEqual(list(meta["properties"]), CLAVES_META)

        datos = sobre["properties"]["datos"]
        self.assertIn("anyOf", datos, datos)
        self.assertEqual(list(datos["anyOf"][0]["properties"]), ["estado", "version"])

        aviso = resolver(documento, sobre["properties"]["avisos"]["items"])
        self.assertEqual(list(aviso["properties"]), CLAVES_AVISO)
        self.assertEqual(
            aviso["properties"]["nivel"]["enum"], ["info", "atencion"], aviso
        )

    def test_el_sobre_y_sus_piezas_se_definen_una_sola_vez(self) -> None:
        documento = self.documento()
        componentes = documento["components"]["schemas"]
        resueltos = {
            nombre: resolver(documento, esquema)
            for nombre, esquema in componentes.items()
        }

        def con_claves(claves: list[str]) -> list[str]:
            return [
                nombre
                for nombre, esquema in resueltos.items()
                if list(esquema.get("properties", {})) == claves
            ]

        metas = con_claves(CLAVES_META)
        avisos = con_claves(CLAVES_AVISO)
        errores = con_claves(CLAVES_ERROR)
        self.assertEqual(len(metas), 1, f"hay {len(metas)} definiciones de meta: {metas}")
        self.assertEqual(len(avisos), 1, f"hay {len(avisos)} definiciones de aviso: {avisos}")
        self.assertEqual(
            len(errores), 1, f"hay {len(errores)} definiciones de error: {errores}"
        )

        # Una instanciación por tipo de ``datos`` (éxito y error), pero todas
        # reaprovechan las mismas piezas: no hay copias de meta, error ni avisos.
        sobres = con_claves(CLAVES_SOBRE)
        self.assertGreaterEqual(len(sobres), 2, sobres)
        for nombre in sobres:
            crudo = componentes[nombre]["properties"]
            with self.subTest(sobre=nombre):
                self.assertEqual(
                    crudo["meta"], {"$ref": f"#/components/schemas/{metas[0]}"}
                )
                self.assertEqual(
                    crudo["avisos"]["items"],
                    {"$ref": f"#/components/schemas/{avisos[0]}"},
                )
                self.assertIn(
                    {"$ref": f"#/components/schemas/{errores[0]}"},
                    crudo["error"]["anyOf"],
                )

        # Ninguna ruta publica su propio objeto: todas referencian un sobre.
        for ruta, operaciones in documento["paths"].items():
            for metodo, operacion in operaciones.items():
                for estado, respuesta in operacion["responses"].items():
                    esquema = respuesta["content"]["application/json"]["schema"]
                    with self.subTest(ruta=ruta, metodo=metodo, estado=estado):
                        self.assertEqual(list(esquema), ["$ref"], esquema)

    def test_el_openapi_documenta_el_error_unico_del_catalogo(self) -> None:
        documento = self.documento()

        for estado in (400, 500):
            crudo = esquema_de(documento, "/api/v1/salud", "get", estado)
            self.assertEqual(list(crudo), ["$ref"], crudo)
            sobre = resolver(documento, crudo)
            self.assertEqual(list(sobre["properties"]), CLAVES_SOBRE, estado)
            error = sobre["properties"]["error"]["anyOf"][0]
            self.assertEqual(list(error["properties"]), CLAVES_ERROR, estado)
            self.assertEqual(
                set(error["properties"]["codigo"]["enum"]), set(CATALOGO), estado
            )
            self.assertEqual(error["properties"]["detalle"].get("type"), "object")
            self.assertEqual(
                sobre["properties"]["datos"].get("type"),
                "null",
                "en el error, datos solo admite null (§4.1)",
            )

    # --- sobre tipado y su discriminante ---------------------------------

    def test_el_sobre_tipado_valida_el_discriminante(self) -> None:
        from app.contrato.modelos import EstadoSalud
        from app.contrato.sobre import Meta, Sobre

        meta = Meta(
            traza_id="7c1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b41",
            api="v1",
            recurso="salud.estado",
            generado_en="2026-11-18T14:02:11Z",
            corte_utc=None,
            origen="servicio",
            version_datos="no_aplica",
        )
        exito = Sobre[EstadoSalud](
            ok=True,
            datos=EstadoSalud(estado="ok", version="1.0.0"),
            error=None,
            meta=meta,
            avisos=[],
        )
        self.assertEqual(list(exito.model_dump()), CLAVES_SOBRE)

        for invalido in (
            {"ok": True, "datos": None, "error": None},
            {"ok": False, "datos": EstadoSalud(estado="ok", version="1.0.0"), "error": None},
            {"ok": False, "datos": None, "error": None},
        ):
            with self.assertRaises(ValidationError, msg=str(invalido)):
                Sobre[EstadoSalud](meta=meta, avisos=[], **invalido)

    # --- respuestas reales por HTTP --------------------------------------

    def test_salud_valida_contra_el_sobre_tipado(self) -> None:
        from app.contrato.modelos import EstadoSalud
        from app.contrato.sobre import Sobre

        respuesta = self.cliente.get("/api/v1/salud")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(list(respuesta.json()), CLAVES_SOBRE)
        sobre = Sobre[EstadoSalud].model_validate(respuesta.json())
        self.assertIs(sobre.ok, True)
        self.assertEqual(sobre.meta.recurso, "salud.estado")
        self.assertEqual(sobre.meta.api, "v1")
        self.assertIsNone(sobre.meta.corte_utc)
        self.assertEqual(sobre.datos.estado, "ok")
        self.assertEqual(respuesta.headers["x-traza-id"], sobre.meta.traza_id)

    def test_ruta_inexistente_responde_el_sobre_de_error(self) -> None:
        respuesta = self.cliente.get("/api/v1/no-existe")
        cuerpo = respuesta.json()

        self.assertEqual(respuesta.status_code, 404, respuesta.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertIsNone(cuerpo["datos"])
        self.assertEqual(list(cuerpo["meta"]), CLAVES_META)
        self.assertEqual(list(cuerpo["error"]), CLAVES_ERROR)
        self.assertEqual(cuerpo["error"]["codigo"], "NO_ENCONTRADO")
        self.assertEqual(cuerpo["error"]["mensaje"], CATALOGO["NO_ENCONTRADO"][1])
        self.assertIsInstance(cuerpo["error"]["detalle"], dict)
        self.assertEqual(cuerpo["error"]["traza_id"], cuerpo["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], cuerpo["meta"]["traza_id"])
        self.assertNotIn("detail", cuerpo)

        visible = cuerpo_visible(cuerpo)
        for interno in ("Traceback", "SELECT", "public.", "/home/"):
            self.assertNotIn(interno, visible, f"se filtra {interno!r} en el error")

    def test_validacion_responde_peticion_invalida(self) -> None:
        app = self.modulo.crear_app()

        @app.get("/api/v1/prueba-validacion")
        def prueba_validacion(limite: Annotated[int, Query(ge=1)]) -> dict[str, int]:
            return {"limite": limite}

        cliente = TestClient(app)
        respuesta = cliente.get("/api/v1/prueba-validacion", params={"limite": 0})
        cuerpo = respuesta.json()

        self.assertEqual(respuesta.status_code, 400, respuesta.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertIsNone(cuerpo["datos"])
        self.assertEqual(cuerpo["error"]["codigo"], "PETICION_INVALIDA")
        self.assertEqual(cuerpo["error"]["mensaje"], CATALOGO["PETICION_INVALIDA"][1])
        self.assertEqual(cuerpo["error"]["traza_id"], cuerpo["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], cuerpo["meta"]["traza_id"])
        campos = cuerpo["error"]["detalle"]["campos"]
        self.assertEqual([campo["campo"] for campo in campos], ["query.limite"])
        self.assertTrue(campos[0]["motivo"])

    def test_error_interno_no_filtra_detalle(self) -> None:
        app = self.modulo.crear_app()

        @app.get("/api/v1/prueba-error")
        def prueba_error() -> dict[str, int]:
            raise RuntimeError("fallo simulado: tabla public.equipaje, SQL interno")

        cliente = TestClient(app, raise_server_exceptions=False)
        respuesta = cliente.get("/api/v1/prueba-error")
        cuerpo = respuesta.json()

        self.assertEqual(respuesta.status_code, 500, respuesta.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertIsNone(cuerpo["datos"])
        self.assertEqual(cuerpo["error"]["codigo"], "ERROR_INTERNO")
        self.assertEqual(cuerpo["error"]["mensaje"], CATALOGO["ERROR_INTERNO"][1])
        self.assertEqual(cuerpo["error"]["detalle"], {})
        self.assertEqual(cuerpo["error"]["traza_id"], cuerpo["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], cuerpo["meta"]["traza_id"])

        visible = cuerpo_visible(cuerpo)
        for interno in ("fallo simulado", "public.equipaje", "SQL interno", "Traceback"):
            self.assertNotIn(interno, visible, f"se filtra {interno!r} en el error")


if __name__ == "__main__":
    unittest.main()
