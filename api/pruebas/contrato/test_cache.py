#!/usr/bin/env python3
"""Pruebas de comportamiento de la respuesta condicional ``ETag``/``304`` (T10 · S3).

Cubren la regla de caché de ``AGENT.md`` §4.2 («``GET`` devuelve ``ETag``;
``If-None-Match`` igual ⇒ ``304`` sin cuerpo») y la de polling de §9
(«``If-None-Match`` con el último ``ETag``; ``304`` no re-renderiza»):

- el validador es **débil** (``W/"…"``) porque la representación equivalente no
  incluye los campos volátiles del sobre: ``meta.traza_id`` y
  ``meta.generado_en`` cambian en cada petición y no deben invalidar la caché;
- el validador **sí** cambia cuando cambia lo visible: ``datos``, ``corte_utc``,
  ``avisos`` y **toda** la ``meta`` semántica (recurso, api, origen y
  ``version_datos``); solo quedan fuera los dos campos volátiles;
- toda respuesta condicional viaja como caché **privada** (``Cache-Control:
  private``: ninguna caché compartida la guarda) y declara ``Vary:
  Authorization``, porque el cuerpo cambia según quién consulta (§8);
- ``Vary`` se **combina** con el valor que la ruta ya haya puesto —sin
  duplicar ``Authorization`` aunque cambie de mayúsculas— y un ``*`` previo se
  respeta en lugar de ampliarlo, tanto en el ``200`` como en el ``304``;
- ``If-None-Match`` se compara con comparación débil y admite listas y ``*``;
- el ``304`` no lleva cuerpo y conserva ``ETag``, ``Vary``, ``Cache-Control`` y
  ``X-Traza-Id``, así el cliente sigue con el validador que ya tenía;
- la unidad es solo para llamadores **ya autorizados**: una petición sin token
  nunca recibe ``304`` y el ayudante se niega a responder si la ruta no declara
  la autorización (no hay atajo de autenticación);
- el ayudante agrega cabeceras y no altera el cuerpo del sobre: el ``200`` sin
  ``If-None-Match`` sigue siendo el sobre de cinco claves de §4.1.

Las pruebas montan su **propio router en su propia app** (``crear_app_prueba``),
con el mismo catálogo de error de ``app.contrato.errores``. No tocan
``app/main.py``: el servicio publicado no gana rutas de prueba.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/contrato -v

Si el intérprete no tiene FastAPI instalada, las pruebas se omiten con motivo
explícito: no se descarga ni se instala nada.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

#: Valores de la ruta de prueba: el corte y el escaneo son datos visibles.
CORTE = "2026-07-01T17:36:00Z"
OTRO_CORTE = "2026-07-01T18:00:00Z"
ESCANEO = "EVT-0000226"
OTRO_ESCANEO = "EVT-0000227"
TOKEN = "Bearer token-de-prueba"
TOKEN_AJENO = "Bearer token-de-otro-rol"
RUTA = "/prueba-recurso"
RUTA_CONTROL = "/prueba-control"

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
#: Campos del sobre que cambian en cada petición y no deben entrar al validador.
VOLATILES = ("traza_id", "generado_en")

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
    from fastapi.testclient import TestClient
    from pydantic import BaseModel, ConfigDict

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    APIRouter = None  # type: ignore[assignment]
    FastAPI = None  # type: ignore[assignment]
    HTTPException = None  # type: ignore[assignment]
    Request = None  # type: ignore[assignment]
    Response = None  # type: ignore[assignment]
    TestClient = None  # type: ignore[assignment]
    BaseModel = object  # type: ignore[assignment,misc]
    ConfigDict = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )


def crear_app_prueba() -> Any:
    """App aislada con la ruta de prueba, su ruta de control y el error único.

    La guarda de la ruta de prueba es la de un router real: sin el token
    esperado responde ``401 NO_AUTENTICADO`` con el sobre de §4.3 y **nunca**
    llega al ayudante, así que no hay ``304`` para quien no está autorizado.
    """

    from app.contrato import PREFIJO
    from app.contrato.errores import registrar_manejadores, respuestas_de_error
    from app.contrato.modelos import CodigoError
    from app.contrato.sobre import sobre_de_exito, traza_de_la_peticion
    from app.contrato.cache import respuesta_condicional

    class EstadoPrueba(BaseModel):
        model_config = ConfigDict(extra="forbid")

        equipaje_id: str
        corte_utc: str
        escaneos: list[str]

    def cuerpo_de_la_prueba(corte: str, escaneo: str) -> Any:
        return sobre_de_exito(
            datos=EstadoPrueba(
                equipaje_id="BAG-000040", corte_utc=corte, escaneos=[escaneo]
            ),
            recurso="equipajes.estado",
            traza_id="7c1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b41",
            origen="postgres",
            version_datos="semilla-2026-11-18",
            corte_utc=corte,
        )

    def guarda(request: Request) -> None:
        if request.headers.get("authorization", "") != TOKEN:
            raise HTTPException(status_code=401)

    router = APIRouter(tags=["prueba"])

    @router.get(
        RUTA,
        response_model=None,
        responses=respuestas_de_error(CodigoError.NO_AUTENTICADO),
    )
    def recurso(
        request: Request,
        respuesta: Response,
        corte: str = CORTE,
        escaneo: str = ESCANEO,
        vary: str | None = None,
    ) -> Any:
        guarda(request)
        if vary is not None:
            # Cabecera puesta por la ruta antes del ayudante (p. ej. una
            # dependencia de compresión): el ayudante debe combinarla.
            respuesta.headers["Vary"] = vary
        datos = EstadoPrueba(
            equipaje_id="BAG-000040", corte_utc=corte, escaneos=[escaneo]
        )
        sobre = sobre_de_exito(
            datos=datos,
            recurso="equipajes.estado",
            traza_id=traza_de_la_peticion(request),
            origen="postgres",
            version_datos="semilla-2026-11-18",
            corte_utc=corte,
        )
        return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)

    @router.get(RUTA_CONTROL, response_model=None)
    def control(request: Request, corte: str = CORTE, escaneo: str = ESCANEO) -> Any:
        """Misma respuesta sin el ayudante: control del cuerpo de §4.1."""

        guarda(request)
        sobre = cuerpo_de_la_prueba(corte, escaneo)
        sobre.meta = sobre.meta.model_copy(
            update={"traza_id": traza_de_la_peticion(request)}
        )
        return sobre

    app = FastAPI()
    registrar_manejadores(app, {f"{PREFIJO}{RUTA}": "equipajes.estado"})
    app.include_router(router, prefix=PREFIJO)
    return app


def peticion(metodo: str = "GET", **cabeceras: str) -> Any:
    """``Request`` mínima para probar el ayudante sin pasar por HTTP."""

    return Request(
        {
            "type": "http",
            "method": metodo,
            "path": f"/api/v1{RUTA}",
            "query_string": b"",
            "headers": [
                (nombre.replace("_", "-").lower().encode(), valor.encode())
                for nombre, valor in cabeceras.items()
            ],
        }
    )


def tokens_de_vary(vary: str) -> list[str]:
    """Tokens de un ``Vary`` en minúsculas, para comparar sin distinguir caja."""

    return [token.strip().lower() for token in vary.split(",") if token.strip()]


def sobre_de_prueba(
    *,
    datos: Any = None,
    corte: str = CORTE,
    traza: str = "7c1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b41",
    generado_en: str = "2026-07-01T17:36:02Z",
    origen: str = "postgres",
    version_datos: str = "semilla-2026-11-18",
    avisos: list[Any] | None = None,
) -> Any:
    """Sobre de éxito armado a mano para aislar la representación del validador."""

    from app.contrato.modelos import EstadoSalud
    from app.contrato.sobre import Sobre, crear_meta

    meta = crear_meta(
        recurso="equipajes.estado",
        traza_id=traza,
        origen=origen,
        version_datos=version_datos,
        corte_utc=corte,
    )
    meta = meta.model_copy(update={"generado_en": generado_en})
    return Sobre[EstadoSalud](
        ok=True,
        datos=datos if datos is not None else EstadoSalud(estado="ok", version="1.0.0"),
        error=None,
        meta=meta,
        avisos=avisos or [],
    )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class RepresentacionTest(unittest.TestCase):
    """El validador depende de lo visible y no de la traza ni del reloj."""

    def setUp(self) -> None:
        from app.contrato.cache import PREFIJO_DEBIL, cuerpo_canonico, etag_de

        self.prefijo = PREFIJO_DEBIL
        self.canonico = cuerpo_canonico
        self.etag_de = etag_de

    def test_el_validador_es_debil(self) -> None:
        etag = self.etag_de(sobre_de_prueba())

        self.assertTrue(etag.startswith(self.prefijo), etag)
        self.assertTrue(etag.endswith('"'), etag)
        self.assertGreater(len(etag), len(self.prefijo) + 2, etag)

    def test_el_validador_no_cambia_con_la_traza_ni_con_el_momento_generado(
        self,
    ) -> None:
        primera = sobre_de_prueba()
        segunda = sobre_de_prueba(
            traza="0b7d9c22-5a41-4d33-8f60-77c9de1a2b03",
            generado_en="2026-11-18T14:02:11Z",
        )

        self.assertNotEqual(primera.meta.traza_id, segunda.meta.traza_id)
        self.assertNotEqual(primera.meta.generado_en, segunda.meta.generado_en)
        self.assertEqual(self.etag_de(primera), self.etag_de(segunda))

        canonico = self.canonico(primera)
        for volatil in VOLATILES:
            self.assertNotIn(volatil, canonico, f"{volatil} entró al validador")

    def test_el_validador_cambia_con_los_datos_visibles(self) -> None:
        from app.contrato.modelos import EstadoSalud
        from app.contrato.sobre import Aviso

        base = sobre_de_prueba()
        otro_estado = sobre_de_prueba(
            datos=EstadoSalud(estado="ok", version="1.0.1")
        )
        otro_aviso = sobre_de_prueba(
            avisos=[
                Aviso(
                    codigo="SOLO_ESCANEOS_CONFIRMADOS",
                    nivel="info",
                    mensaje="Se muestran únicamente lecturas confirmadas hasta el corte.",
                )
            ]
        )

        self.assertNotEqual(self.etag_de(base), self.etag_de(otro_estado))
        self.assertNotEqual(self.etag_de(base), self.etag_de(otro_aviso))

    def test_el_validador_incluye_toda_la_metadata_semantica(self) -> None:
        from app.contrato.cache import CAMPOS_VOLATILES

        base = sobre_de_prueba()
        otra_version = sobre_de_prueba(version_datos="semilla-2026-11-26")
        otro_origen = sobre_de_prueba(origen="semilla")

        self.assertEqual(base.datos, otra_version.datos)
        self.assertEqual(base.datos, otro_origen.datos)
        self.assertNotEqual(self.etag_de(base), self.etag_de(otra_version))
        self.assertNotEqual(self.etag_de(base), self.etag_de(otro_origen))

        # Solo los campos volátiles quedan fuera: el resto de ``meta`` entra.
        canonico = self.canonico(base)
        for clave in CLAVES_META:
            if clave in CAMPOS_VOLATILES:
                continue
            self.assertIn(clave, canonico, f"{clave} no entró al validador")
        self.assertEqual(set(CAMPOS_VOLATILES), set(VOLATILES))

    def test_el_validador_cambia_con_el_corte_efectivo(self) -> None:
        base = sobre_de_prueba(corte=CORTE)
        otro = sobre_de_prueba(corte=OTRO_CORTE)

        self.assertEqual(base.datos, otro.datos, "los datos son idénticos")
        self.assertNotEqual(base.meta.corte_utc, otro.meta.corte_utc)
        self.assertNotEqual(self.etag_de(base), self.etag_de(otro))

    def test_el_validador_es_reproducible_entre_llamadas(self) -> None:
        sobre = sobre_de_prueba()

        self.assertEqual(self.etag_de(sobre), self.etag_de(sobre))
        self.assertEqual(self.canonico(sobre), self.canonico(sobre))


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class RespuestaCondicionalTest(unittest.TestCase):
    """Comportamiento HTTP del ayudante en un router y una app aislados."""

    def setUp(self) -> None:
        self.cliente = TestClient(crear_app_prueba())

    def get(self, **opciones: Any) -> Any:
        cabeceras = opciones.pop("headers", None) or {"Authorization": TOKEN}
        return self.cliente.get(
            f"/api/v1{RUTA}", headers=cabeceras, params=opciones or None
        )

    def test_el_200_declara_etag_vary_y_cache_privada(self) -> None:
        from app.contrato.cache import POLITICA_CACHE, VARY
        from app.contrato.sobre import Sobre

        respuesta = self.get()
        cuerpo = respuesta.json()

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertEqual(list(cuerpo["meta"]), CLAVES_META)
        self.assertEqual(respuesta.headers["vary"], VARY)
        self.assertIn("private", respuesta.headers["cache-control"])
        self.assertIn("no-cache", respuesta.headers["cache-control"])
        self.assertEqual(respuesta.headers["cache-control"], POLITICA_CACHE)
        self.assertNotIn("public", respuesta.headers["cache-control"])

        # El validador publicado describe el cuerpo que se acaba de servir.
        from app.contrato.cache import etag_de

        sobre = Sobre.model_validate(cuerpo)
        self.assertEqual(respuesta.headers["etag"], etag_de(sobre))
        self.assertEqual(respuesta.headers["x-traza-id"], cuerpo["meta"]["traza_id"])

    def test_el_validador_es_estable_entre_peticiones(self) -> None:
        primera = self.get()
        segunda = self.get()

        self.assertEqual(primera.status_code, 200, primera.text)
        self.assertEqual(segunda.status_code, 200, segunda.text)
        self.assertNotEqual(
            primera.json()["meta"]["traza_id"], segunda.json()["meta"]["traza_id"]
        )
        self.assertEqual(primera.headers["etag"], segunda.headers["etag"])

    def test_if_none_match_igual_devuelve_304_sin_cuerpo(self) -> None:
        from app.contrato.cache import POLITICA_CACHE, VARY

        primera = self.get()
        etag = primera.headers["etag"]

        segunda = self.get(headers={"Authorization": TOKEN, "If-None-Match": etag})

        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"", segunda.text)
        self.assertEqual(segunda.headers["etag"], etag)
        self.assertEqual(segunda.headers["vary"], VARY)
        self.assertEqual(segunda.headers["cache-control"], POLITICA_CACHE)
        self.assertTrue(segunda.headers["x-traza-id"])
        self.assertNotIn("content-type", segunda.headers)

    def test_if_none_match_igual_repone_la_traza_de_la_peticion(self) -> None:
        import uuid

        etag = self.get().headers["etag"]
        segunda = self.get(headers={"Authorization": TOKEN, "If-None-Match": etag})

        traza = segunda.headers["x-traza-id"]
        self.assertEqual(uuid.UUID(traza).version, 4)

    def test_if_none_match_distinto_devuelve_el_cuerpo_completo(self) -> None:
        primera = self.get()
        otra = self.get(escaneo=OTRO_ESCANEO)

        self.assertNotEqual(
            primera.headers["etag"],
            otra.headers["etag"],
            "cambiar los datos visibles debe cambiar el validador",
        )
        respuesta = self.get(
            headers={"Authorization": TOKEN, "If-None-Match": primera.headers["etag"]},
            escaneo=OTRO_ESCANEO,
        )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["escaneos"], [OTRO_ESCANEO])
        self.assertEqual(respuesta.headers["etag"], otra.headers["etag"])

    def test_if_none_match_cambia_con_el_corte(self) -> None:
        primera = self.get(corte=CORTE)
        segunda = self.get(corte=OTRO_CORTE)

        self.assertNotEqual(primera.headers["etag"], segunda.headers["etag"])
        respuesta = self.get(
            headers={"Authorization": TOKEN, "If-None-Match": primera.headers["etag"]},
            corte=OTRO_CORTE,
        )
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["corte_utc"], OTRO_CORTE)

    def test_if_none_match_admite_la_forma_fuerte_las_listas_y_el_comodin(self) -> None:
        from app.contrato.cache import PREFIJO_DEBIL

        etag = self.get().headers["etag"]
        # Forma fuerte de la misma etiqueta: `"<opaco>"` sin la marca de debilidad.
        fuerte = f'"{etag[len(PREFIJO_DEBIL):]}'

        for condicional in (
            fuerte,
            f'W/"otro-validador", {etag}',
            "*",
        ):
            with self.subTest(if_none_match=condicional):
                respuesta = self.get(
                    headers={
                        "Authorization": TOKEN,
                        "If-None-Match": condicional,
                    }
                )
                self.assertEqual(respuesta.status_code, 304, respuesta.text)
                self.assertEqual(respuesta.content, b"")
                self.assertEqual(respuesta.headers["etag"], etag)

    def test_sin_token_nunca_hay_304(self) -> None:
        etag = self.get().headers["etag"]

        for cabeceras in (
            {"If-None-Match": etag},
            {"Authorization": TOKEN_AJENO, "If-None-Match": etag},
            {"Authorization": "", "If-None-Match": etag},
        ):
            with self.subTest(cabeceras=cabeceras):
                respuesta = self.cliente.get(
                    f"/api/v1{RUTA}", headers=cabeceras
                )
                self.assertEqual(respuesta.status_code, 401, respuesta.text)
                self.assertNotIn("etag", respuesta.headers)
                cuerpo = respuesta.json()
                self.assertEqual(list(cuerpo), CLAVES_SOBRE)
                self.assertIs(cuerpo["ok"], False)
                self.assertEqual(cuerpo["error"]["codigo"], "NO_AUTENTICADO")

    def test_el_ayudante_se_niega_si_la_ruta_no_declara_la_autorizacion(self) -> None:
        from app.contrato.cache import respuesta_condicional

        sobre = sobre_de_prueba()
        with self.assertRaises(ValueError):
            respuesta_condicional(
                peticion(authorization=TOKEN),
                Response(),
                sobre=sobre,
                autorizado=False,
            )

    def test_el_ayudante_se_niega_sin_credencial_en_la_peticion(self) -> None:
        from app.contrato.cache import respuesta_condicional

        for cabeceras in ({}, {"authorization": "   "}):
            with self.subTest(cabeceras=cabeceras):
                with self.assertRaises(ValueError):
                    respuesta_condicional(
                        peticion(**cabeceras),
                        Response(),
                        sobre=sobre_de_prueba(),
                        autorizado=True,
                    )

    def test_el_ayudante_rechaza_un_sobre_de_error(self) -> None:
        from app.contrato.cache import respuesta_condicional
        from app.contrato.errores import MENSAJES
        from app.contrato.modelos import CodigoError, ErrorApi
        from app.contrato.sobre import Sobre, crear_meta

        traza = "0b7d9c22-5a41-4d33-8f60-77c9de1a2b03"
        error = Sobre[None](
            ok=False,
            datos=None,
            error=ErrorApi(
                codigo=CodigoError.NO_ENCONTRADO,
                mensaje=MENSAJES[CodigoError.NO_ENCONTRADO],
                detalle={},
                traza_id=traza,
            ),
            meta=crear_meta(
                recurso="equipajes.estado",
                traza_id=traza,
                origen="servicio",
                version_datos="no_aplica",
            ),
            avisos=[],
        )

        with self.assertRaises(ValueError):
            respuesta_condicional(
                peticion(authorization=TOKEN),
                Response(),
                sobre=error,
                autorizado=True,
            )

    def test_el_ayudante_solo_responde_a_get(self) -> None:
        from app.contrato.cache import respuesta_condicional

        for metodo in ("POST", "PUT", "DELETE", "HEAD"):
            with self.subTest(metodo=metodo):
                with self.assertRaises(ValueError):
                    respuesta_condicional(
                        peticion(metodo, authorization=TOKEN),
                        Response(),
                        sobre=sobre_de_prueba(),
                        autorizado=True,
                    )

    def test_sin_if_none_match_conserva_el_cuerpo_de_la_ruta_de_control(self) -> None:
        """Conserva el comportamiento previo: mismas cinco claves, mismos valores."""

        respuesta = self.get()
        control = self.cliente.get(f"/api/v1{RUTA_CONTROL}", headers={"Authorization": TOKEN})

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(control.status_code, 200, control.text)
        cuerpo = respuesta.json()
        esperado = control.json()

        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertEqual(list(cuerpo["meta"]), CLAVES_META)
        self.assertEqual(cuerpo["ok"], esperado["ok"])
        self.assertEqual(cuerpo["datos"], esperado["datos"])
        self.assertEqual(cuerpo["error"], esperado["error"])
        self.assertEqual(cuerpo["avisos"], esperado["avisos"])
        for clave in CLAVES_META:
            if clave in VOLATILES:
                continue
            self.assertEqual(cuerpo["meta"][clave], esperado["meta"][clave], clave)

        # La ruta de control no usa el ayudante: no publica validador.
        self.assertNotIn("etag", control.headers)
        self.assertIn("etag", respuesta.headers)

    def test_conserva_el_vary_por_defecto_sin_prefijos_ni_duplicados(self) -> None:
        """Preserva el comportamiento previo: sin ``Vary`` previo, solo la credencial."""

        primera = self.get()
        self.assertEqual(primera.status_code, 200, primera.text)
        self.assertEqual(primera.headers["vary"], "Authorization")
        self.assertEqual(tokens_de_vary(primera.headers["vary"]), ["authorization"])

        segunda = self.get(
            headers={"Authorization": TOKEN, "If-None-Match": primera.headers["etag"]}
        )
        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        self.assertEqual(segunda.headers["vary"], "Authorization")

    def test_el_vary_previo_se_combina_sin_duplicar_en_el_200(self) -> None:
        casos = [
            ("Accept-Encoding", "Accept-Encoding, Authorization"),
            ("accept-encoding, origin", "accept-encoding, origin, Authorization"),
            ("authorization", "authorization"),
            ("AUTHORIZATION, Accept-Encoding", "AUTHORIZATION, Accept-Encoding"),
            (" ", "Authorization"),
        ]

        for previo, esperado in casos:
            with self.subTest(vary=previo):
                respuesta = self.get(vary=previo)
                self.assertEqual(respuesta.status_code, 200, respuesta.text)
                self.assertEqual(respuesta.headers["vary"], esperado)
                self.assertEqual(
                    tokens_de_vary(respuesta.headers["vary"]).count("authorization"),
                    1,
                    "Authorization se duplicó al combinar Vary",
                )

    def test_el_vary_previo_se_combina_tambien_en_el_304(self) -> None:
        previo = "Accept-Encoding"
        etag = self.get(vary=previo).headers["etag"]

        respuesta = self.get(
            vary=previo, headers={"Authorization": TOKEN, "If-None-Match": etag}
        )

        self.assertEqual(respuesta.status_code, 304, respuesta.text)
        self.assertEqual(respuesta.headers["vary"], "Accept-Encoding, Authorization")
        self.assertEqual(
            tokens_de_vary(respuesta.headers["vary"]).count("authorization"), 1
        )

    def test_un_vary_comodin_previo_no_se_amplifica(self) -> None:
        for previo in ("*", "Accept-Encoding, *"):
            with self.subTest(vary=previo):
                primera = self.get(vary=previo)
                self.assertEqual(primera.status_code, 200, primera.text)
                self.assertEqual(primera.headers["vary"], "*")

                segunda = self.get(
                    vary=previo,
                    headers={
                        "Authorization": TOKEN,
                        "If-None-Match": primera.headers["etag"],
                    },
                )
                self.assertEqual(segunda.status_code, 304, segunda.text)
                self.assertEqual(segunda.headers["vary"], "*")


if __name__ == "__main__":
    unittest.main()
