#!/usr/bin/env python3
"""Pruebas de ``meta.recurso`` en las respuestas de error (T10 · S3 · §4.2).

``meta.recurso`` informa el recurso que atendió la petición, en la forma
``<dominio>.<accion>``. Ese valor se resuelve con la operación registrada que
coincidió, no adivinando con la ruta pedida: una ruta con parámetros como
``/alertas/{alerta_id}`` y una ruta inexistente no se pueden distinguir
comparando ``request.url.path`` contra las plantillas publicadas.

Las pruebas usan **routers reales incluidos con ``include_router``** bajo el
prefijo ``/api/v1``, con prefijo propio y anidados, porque el runtime actual de
FastAPI conserva en ``scope["route"]`` la ruta **original** del router: su
``path_format`` es relativo al prefijo de inclusión. El mapa de recursos, en
cambio, se publica con la ruta completa (``/api/v1/rampa/alertas``). Si solo se
compara ``path_format`` contra ese mapa, todo error de un router incluido cae en
el recurso genérico ``api.error``.

Reglas verificables:

- una validación fallida y un error tipado de una ruta incluida informan el
  recurso de la operación registrada que coincidió, incluso con prefijo propio
  y con routers anidados;
- dos operaciones con la misma plantilla relativa en prefijos distintos
  informan cada una su propio recurso (la coincidencia es por operación, no por
  sufijo de ruta);
- una ruta inexistente y una ruta declarada que no está en el mapa conservan el
  recurso genérico ``api.error``;
- el error sigue siendo el único del catálogo (§4.3): mismo código, mensaje,
  estado HTTP y ``traza_id`` en ``error``, ``meta`` y ``X-Traza-Id``.

Ejecución::

    python3 -m unittest discover -s api/pruebas/contrato -v

Si el intérprete no tiene FastAPI instalada, las pruebas se omiten con motivo
explícito: no se descarga ni se instala nada.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Annotated

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]

#: Mensaje exacto por código de ``AGENT.md`` §4.3.
MENSAJES = {
    "PETICION_INVALIDA": (
        "La petición no cumple el contrato: revisa los campos indicados en detalle."
    ),
    "NO_ENCONTRADO": "No existe el recurso solicitado.",
    "CONFLICTO_IDEMPOTENCIA": "La clave de idempotencia ya se usó con otra carga.",
}

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi import APIRouter, FastAPI, HTTPException, Query
    from fastapi.testclient import TestClient

    from app.contrato import PREFIJO
    from app.contrato.errores import RECURSO_DESCONOCIDO, registrar_manejadores

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    APIRouter = FastAPI = HTTPException = Query = None  # type: ignore[assignment]
    TestClient = None  # type: ignore[assignment]
    PREFIJO = "/api/v1"
    RECURSO_DESCONOCIDO = "api.error"
    registrar_manejadores = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )


def componer_app() -> "FastAPI":
    """App con routers reales incluidos, compuesta como ``app/main.py``.

    El orden importa: los manejadores y el mapa ``ruta publicada`` → recurso se
    registran **antes** de incluir los routers, igual que en el servicio.
    """

    rampa = APIRouter(prefix="/rampa")
    equipajes = APIRouter(prefix="/equipajes")
    rampa.include_router(equipajes)

    @rampa.get("/alertas")
    def alertas(airport: Annotated[str, Query(min_length=3)]) -> dict[str, str]:
        return {"airport": airport}

    @rampa.get("/alertas/{alerta_id}")
    def alerta(alerta_id: str) -> dict[str, str]:
        raise HTTPException(status_code=404)

    @equipajes.get("/{codigo}/estado")
    def estado(codigo: str) -> dict[str, str]:
        raise HTTPException(status_code=409)

    bodega = APIRouter(prefix="/bodega")

    @bodega.get("/alertas/{alerta_id}")
    def bodega_alerta(alerta_id: str) -> dict[str, str]:
        raise HTTPException(status_code=404)

    recursos = {
        f"{PREFIJO}/rampa/alertas": "rampa.alertas",
        f"{PREFIJO}/rampa/alertas/{{alerta_id}}": "rampa.alerta",
        f"{PREFIJO}/rampa/equipajes/{{codigo}}/estado": "equipajes.estado",
        f"{PREFIJO}/bodega/alertas/{{alerta_id}}": "bodega.alerta",
    }
    app = FastAPI()
    registrar_manejadores(app, recursos)
    app.include_router(rampa, prefix=PREFIJO)
    app.include_router(bodega, prefix=PREFIJO)
    return app


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class RecursoDeErrorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = componer_app()
        self.cliente = TestClient(self.app)

    def comprobar_error(
        self,
        respuesta: object,
        estado: int,
        codigo: str,
        recurso: str,
    ) -> dict[str, object]:
        """Comprueba el sobre de error único y devuelve su cuerpo."""

        cuerpo = respuesta.json()  # type: ignore[attr-defined]
        self.assertEqual(respuesta.status_code, estado, respuesta.text)  # type: ignore[attr-defined]
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertIsNone(cuerpo["datos"])
        self.assertEqual(list(cuerpo["error"]), ["codigo", "mensaje", "detalle", "traza_id"])
        self.assertEqual(cuerpo["error"]["codigo"], codigo)
        self.assertEqual(cuerpo["error"]["mensaje"], MENSAJES[codigo])
        self.assertEqual(
            cuerpo["meta"]["recurso"],
            recurso,
            f"meta.recurso no es el de la operación registrada ({recurso})",
        )
        self.assertEqual(cuerpo["error"]["traza_id"], cuerpo["meta"]["traza_id"])
        self.assertEqual(
            respuesta.headers["x-traza-id"],  # type: ignore[attr-defined]
            cuerpo["meta"]["traza_id"],
        )
        return cuerpo

    # --- routers incluidos bajo el prefijo publicado ----------------------

    def test_validacion_de_un_router_incluido_informa_su_recurso(self) -> None:
        respuesta = self.cliente.get(f"{PREFIJO}/rampa/alertas", params={"airport": "AB"})
        cuerpo = self.comprobar_error(respuesta, 400, "PETICION_INVALIDA", "rampa.alertas")

        campos = cuerpo["error"]["detalle"]["campos"]
        self.assertEqual([campo["campo"] for campo in campos], ["query.airport"])
        self.assertTrue(campos[0]["motivo"])

    def test_error_tipado_de_un_router_incluido_informa_su_recurso(self) -> None:
        respuesta = self.cliente.get(f"{PREFIJO}/rampa/alertas/BAG-000040")
        cuerpo = self.comprobar_error(respuesta, 404, "NO_ENCONTRADO", "rampa.alerta")

        self.assertEqual(
            cuerpo["error"]["detalle"], {"ruta": f"{PREFIJO}/rampa/alertas/BAG-000040"}
        )

    def test_error_tipado_de_un_router_anidado_informa_su_recurso(self) -> None:
        respuesta = self.cliente.get(f"{PREFIJO}/rampa/equipajes/BAG-000040/estado")
        self.comprobar_error(respuesta, 409, "CONFLICTO_IDEMPOTENCIA", "equipajes.estado")

    def test_dos_plantillas_relativas_iguales_informan_su_propio_recurso(self) -> None:
        rampa = self.cliente.get(f"{PREFIJO}/rampa/alertas/BAG-000040")
        bodega = self.cliente.get(f"{PREFIJO}/bodega/alertas/BAG-000040")

        self.comprobar_error(rampa, 404, "NO_ENCONTRADO", "rampa.alerta")
        self.comprobar_error(bodega, 404, "NO_ENCONTRADO", "bodega.alerta")

    # --- recurso genérico conservado -------------------------------------

    def test_ruta_inexistente_conserva_el_recurso_generico(self) -> None:
        respuesta = self.cliente.get(f"{PREFIJO}/no-existe")
        self.comprobar_error(respuesta, 404, "NO_ENCONTRADO", RECURSO_DESCONOCIDO)

    def test_ruta_declarada_fuera_del_mapa_conserva_el_recurso_generico(self) -> None:
        @self.app.get(f"{PREFIJO}/prueba-sin-recurso")
        def prueba_sin_recurso(
            limite: Annotated[int, Query(ge=1)],
        ) -> dict[str, int]:
            return {"limite": limite}

        respuesta = self.cliente.get(f"{PREFIJO}/prueba-sin-recurso", params={"limite": 0})
        self.comprobar_error(respuesta, 400, "PETICION_INVALIDA", RECURSO_DESCONOCIDO)

    def test_ruta_declarada_en_la_app_conserva_su_recurso(self) -> None:
        """Comportamiento previo: ``path_format`` completo contra el mapa."""

        app = FastAPI()
        registrar_manejadores(app, {f"{PREFIJO}/prueba": "rampa.alertas"})

        @app.get(f"{PREFIJO}/prueba")
        def prueba(airport: Annotated[str, Query(min_length=3)]) -> dict[str, str]:
            return {"airport": airport}

        respuesta = TestClient(app).get(f"{PREFIJO}/prueba", params={"airport": "AB"})
        self.comprobar_error(respuesta, 400, "PETICION_INVALIDA", "rampa.alertas")


if __name__ == "__main__":
    unittest.main()
