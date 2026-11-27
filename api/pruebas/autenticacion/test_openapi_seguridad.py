#!/usr/bin/env python3
"""El OpenAPI declara el esquema Bearer de §5 sin cambiar el runtime (T15 · S2·S3).

Reglas verificables:

- ``/api/v1/openapi.json`` declara **un** esquema de seguridad ``http`` con
  ``scheme: bearer`` (y formato JWT): es el que consumen los clientes y ``docs``.
  El nombre del esquema es parte del contrato publicado, así que la prueba lo
  fija literal.
- la ruta protegida ``GET /api/v1/equipajes/{codigo}/estado`` exige ese esquema
  en su operación;
- ``GET /api/v1/salud`` sigue **sin** esquema: es el healthcheck y no lleva
  token; el documento no publica un requisito global que se lo imponga;
- cualquier ruta publicada distinta de la salud exige el esquema: una ruta
  protegida nueva que use la misma dependencia lo hereda sin tocar el router.
  El snapshot literal de las cinco rutas de ``T15`` se mantiene aparte; esta
  prueba fija la regla que debe sobrevivir a esa integración;
- declarar el esquema **no** cambia el runtime: sin cabecera, con otro esquema
  o con un token inválido la respuesta sigue siendo el sobre único de §4.1 con
  ``401 NO_AUTENTICADO``; un rol ausente sigue siendo ``403 SIN_PERMISO`` y un
  JWKS que no responde sigue siendo ``503 DEPENDENCIA_NO_DISPONIBLE``. El
  rechazo de ``HTTPBearer`` (``403`` con cuerpo plano) no aparece nunca.

Las rutas de sonda existen **solo** en la instancia de app que arma cada prueba:
el servicio publicado conserva únicamente las rutas del contrato.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/autenticacion -v

Claves efímeras en memoria y transporte del JWKS simulado: sin red, sin base y
sin credenciales. Si el intérprete no tiene las dependencias, se omite.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Annotated, Any

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    import soporte

    from fastapi import Depends
    from fastapi.testclient import TestClient

    from app.main import crear_app
    from app.seguridad.configuracion import ConfiguracionJwt
    from app.seguridad.dependencia import identidad_actual
    from app.seguridad.jwks import CacheJwks
    from app.seguridad.jwt import Identidad, VerificadorJwt

    CONFIGURACION = ConfiguracionJwt(
        jwks_url=soporte.JWKS_URL, emisor=soporte.EMISOR
    )
    #: Ruta de sonda: no forma parte del servicio publicado.
    RUTA_SONDA = "/api/v1/sonda-openapi-seguridad"
except ModuleNotFoundError as error:  # pragma: no cover
    if error.name not in {"jwt", "cryptography", "fastapi", "httpx"}:
        raise
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )
else:
    MOTIVO_OMISION = ""

# -- contrato publicado, fijado literal (independiente del código) -----------

#: Ruta sin token: el healthcheck de §4/§5.
RUTA_SALUD = "/api/v1/salud"
#: Ruta protegida de la unidad de estado (§5.1/§8).
RUTA_ESTADO = "/api/v1/equipajes/{codigo}/estado"
#: Nombre del esquema de seguridad publicado en OpenAPI (§5).
ESQUEMA = "SupabaseJwt"
#: Requisito que declara una operación protegida: el esquema, sin scopes.
REQUISITO: list[dict[str, list[str]]] = [{ESQUEMA: []}]
#: Métodos HTTP de una operación en OpenAPI.
METODOS = {
    "get",
    "put",
    "post",
    "delete",
    "options",
    "head",
    "patch",
    "trace",
}
#: ``meta.recurso`` de la sonda, en la forma ``<dominio>.<accion>`` (§4.2).
RECURSO_SONDA = "pruebas.sonda"

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
MENSAJES = {
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
}
ESTADOS = {"NO_AUTENTICADO": 401, "SIN_PERMISO": 403, "DEPENDENCIA_NO_DISPONIBLE": 503}


def _aplicacion(verificador: Any = None) -> Any:
    """App real del servicio más una ruta de sonda con la misma dependencia."""

    app = crear_app()
    if verificador is not None:
        app.state.verificador_jwt = verificador

    def sonda(
        identidad: Annotated[Identidad, Depends(identidad_actual)],
    ) -> dict[str, Any]:
        return {"rol": identidad.rol}

    app.add_api_route(RUTA_SONDA, sonda, methods=["GET"])
    app.state.recursos[RUTA_SONDA] = RECURSO_SONDA
    return app


def _openapi(app: Any) -> dict[str, Any]:
    """Documento OpenAPI de la app, sin tocar red ni base."""

    respuesta = TestClient(app).get("/api/v1/openapi.json")
    if respuesta.status_code != 200:  # pragma: no cover - defensa
        raise AssertionError(f"openapi no publicado: {respuesta.status_code}")
    return respuesta.json()


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class EsquemaPublicadoTest(unittest.TestCase):
    """El ``securitySchemes`` y el ``security`` de cada operación."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.documento = _openapi(_aplicacion())

    def test_el_documento_declara_el_esquema_http_bearer(self) -> None:
        esquemas = self.documento["components"]["securitySchemes"]

        self.assertIn(ESQUEMA, esquemas)
        self.assertEqual(esquemas[ESQUEMA]["type"], "http")
        self.assertEqual(esquemas[ESQUEMA]["scheme"], "bearer")
        self.assertEqual(esquemas[ESQUEMA]["bearerFormat"], "JWT")

    def test_la_ruta_de_estado_exige_el_esquema(self) -> None:
        operacion = self.documento["paths"][RUTA_ESTADO]["get"]

        self.assertEqual(operacion["security"], REQUISITO)

    def test_la_salud_no_exige_esquema(self) -> None:
        self.assertIn(RUTA_SALUD, self.documento["paths"])

        for operacion in self.documento["paths"][RUTA_SALUD].values():
            self.assertNotIn("security", operacion)

    def test_el_documento_no_impone_un_requisito_global(self) -> None:
        # El requisito se declara por operación: si fuera global, la salud
        # dejaría de ser el healthcheck sin token de §4/§5.
        self.assertNotIn("security", self.documento)

    def test_toda_ruta_distinta_de_salud_exige_el_esquema(self) -> None:
        # Regla que debe sobrevivir a la integración de las cinco rutas de
        # T15: solo la salud queda fuera del esquema.
        rutas = self.documento["paths"]
        self.assertIn(RUTA_SALUD, rutas)
        protegidas = {
            ruta: operacion["security"]
            for ruta, operaciones in rutas.items()
            if ruta != RUTA_SALUD
            for metodo, operacion in operaciones.items()
            if metodo in METODOS
        }

        self.assertIn(RUTA_ESTADO, protegidas)
        for ruta, declarado in protegidas.items():
            with self.subTest(ruta=ruta):
                self.assertEqual(declarado, REQUISITO)

    def test_una_ruta_nueva_con_la_dependencia_hereda_el_esquema(self) -> None:
        documento = _openapi(_aplicacion())

        self.assertEqual(documento["paths"][RUTA_SONDA]["get"]["security"], REQUISITO)

    def test_el_esquema_declarado_existe_en_components(self) -> None:
        # Un requisito que nombra un esquema inexistente rompe los clientes
        # generados y la página ``docs``.
        declarados = self.documento["components"]["securitySchemes"]
        for ruta, operaciones in self.documento["paths"].items():
            for metodo, operacion in operaciones.items():
                if metodo not in METODOS:
                    continue
                for requisito in operacion.get("security", []):
                    with self.subTest(ruta=ruta, metodo=metodo):
                        self.assertTrue(set(requisito) <= set(declarados))


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class RuntimeSinCambiosTest(unittest.TestCase):
    """PRESERVE: el rechazo sigue siendo el sobre de §4.1, no el de ``HTTPBearer``."""

    def setUp(self) -> None:
        self.claves = soporte.Claves()
        self.transporte = soporte.JwksSimulado(self.claves.jwks())
        cache = CacheJwks(
            CONFIGURACION, obtener=self.transporte, reloj=soporte.RelojFalso()
        )
        self.cliente = TestClient(_aplicacion(VerificadorJwt(CONFIGURACION, cache)))

    def _pedir(self, *, cabecera: str | None = None) -> Any:
        if cabecera is None:
            return self.cliente.get(RUTA_SONDA)
        return self.cliente.get(RUTA_SONDA, headers={"Authorization": cabecera})

    def _error(self, respuesta: Any, codigo: str, *, token: str | None = None) -> None:
        self.assertEqual(respuesta.status_code, ESTADOS[codigo], respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], codigo)
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES[codigo])
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(sobre["meta"]["recurso"], RECURSO_SONDA)
        if token is not None:
            self.assertNotIn(token, respuesta.text)

    def test_el_token_valido_sigue_entregando_la_identidad(self) -> None:
        respuesta = self._pedir(
            cabecera=f"Bearer {soporte.token(self.claves)}"
        )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json(), {"rol": "operador"})

    def test_sin_cabecera_sigue_siendo_401_en_sobre(self) -> None:
        self._error(self._pedir(), "NO_AUTENTICADO")

    def test_esquema_distinto_sigue_siendo_401_en_sobre(self) -> None:
        token = soporte.token(self.claves)

        self._error(
            self._pedir(cabecera=f"Basic {token}"), "NO_AUTENTICADO", token=token
        )

    def test_bearer_sin_token_sigue_siendo_401_en_sobre(self) -> None:
        for cabecera in ("Bearer", "Bearer ", "Bearer    "):
            with self.subTest(cabecera=cabecera):
                self._error(self._pedir(cabecera=cabecera), "NO_AUTENTICADO")

    def test_rol_ausente_sigue_siendo_403_en_sobre(self) -> None:
        token = soporte.token(self.claves, quitar=("app_metadata",))

        self._error(self._pedir(cabecera=f"Bearer {token}"), "SIN_PERMISO", token=token)

    def test_jwks_que_no_responde_sigue_siendo_503_en_sobre(self) -> None:
        token = soporte.token(self.claves)
        self.transporte.fallo = OSError("el JWKS no responde")

        self._error(
            self._pedir(cabecera=f"Bearer {token}"),
            "DEPENDENCIA_NO_DISPONIBLE",
            token=token,
        )


if __name__ == "__main__":
    unittest.main()
