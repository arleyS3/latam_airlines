#!/usr/bin/env python3
"""Pruebas de la dependencia FastAPI que verifica el JWT (T11 · §8).

Reglas verificables de ``AGENT.md`` §8:

- toda ruta protegida exige ``Authorization: Bearer <jwt>``; sin token, con
  esquema distinto o con token inválido responde ``401 NO_AUTENTICADO`` con el
  sobre y el mensaje exactos de §4.3;
- se verifican firma, ``aud`` = ``SUPABASE_JWT_AUD``, ``exp`` con 30 s de
  tolerancia, ``iss`` emitido por Supabase e ``sub`` presente; los algoritmos
  permitidos son solo asimétricos (ES256/RS256);
- la autorización sale **solo** de ``app_metadata.rol`` y
  ``app_metadata.aeropuerto``: ``user_metadata`` o un ``rol`` de nivel superior
  no autorizan y un rol/aeropuerto fuera del vocabulario de §2 responde
  ``403 SIN_PERMISO``;
- un JWKS que no responde responde ``503 DEPENDENCIA_NO_DISPONIBLE`` y no se
  convierte en “token inválido”;
- el token completo nunca viaja en la respuesta de error (§8, logs);
- el JWKS se descarga una vez por ventana de caché aunque haya varias
  peticiones;
- el servicio publicado no cambia: ``GET /api/v1/salud`` sigue sin token y el
  OpenAPI publica exactamente las rutas del registro ``app.main.RECURSOS`` (la
  dependencia no registra rutas).

Las rutas de prueba se agregan **solo dentro de la instancia de app de la
prueba**: el servicio publicado sigue teniendo únicamente las rutas del
contrato.

Ejecución::

    python3 -m unittest discover -s api/pruebas/autenticacion -v

Claves efímeras en memoria y transporte del JWKS simulado: sin red y sin
credenciales. Si el intérprete no tiene las dependencias, se omiten.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from typing import Annotated, Any
from unittest import mock

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    import soporte

    from fastapi import Depends
    from fastapi.testclient import TestClient

    from app.contrato import PREFIJO
    from app.main import RECURSOS, crear_app
    from app.seguridad.configuracion import ConfiguracionJwt
    from app.seguridad.dependencia import identidad_actual
    from app.seguridad.jwks import CacheJwks
    from app.seguridad.jwt import Identidad, VerificadorJwt

    CONFIGURACION = ConfiguracionJwt(
        jwks_url=soporte.JWKS_URL, emisor=soporte.EMISOR
    )
    #: Ruta de sonda: solo existe dentro de la app que arma cada prueba.
    RUTA_SONDA = f"{PREFIJO}/sonda-autenticacion"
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


RECURSO_SONDA = "equipajes.estado"

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
MENSAJES = {
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
}
ESTADOS = {"NO_AUTENTICADO": 401, "SIN_PERMISO": 403, "DEPENDENCIA_NO_DISPONIBLE": 503}


def _aplicacion(verificador: Any) -> Any:
    """App real del servicio + ruta de sonda protegida por la dependencia."""

    app = crear_app()
    app.state.verificador_jwt = verificador

    def sonda(
        identidad: Annotated[Identidad, Depends(identidad_actual)],
    ) -> dict[str, Any]:
        return {
            "sub": identidad.sub,
            "rol": identidad.rol,
            "aeropuerto": identidad.aeropuerto,
        }

    app.add_api_route(RUTA_SONDA, sonda, methods=["GET"])
    app.state.recursos[RUTA_SONDA] = RECURSO_SONDA
    return app


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class DependenciaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.claves = soporte.Claves()

    def setUp(self) -> None:
        self.transporte = soporte.JwksSimulado(self.claves.jwks())
        self.cache = CacheJwks(
            CONFIGURACION, obtener=self.transporte, reloj=soporte.RelojFalso()
        )
        self.app = _aplicacion(VerificadorJwt(CONFIGURACION, self.cache))
        self.cliente = TestClient(self.app)

    # -- utilidades ------------------------------------------------------

    def _pedir(self, token: str | None, *, cabecera: str | None = None) -> Any:
        if cabecera is not None:
            return self.cliente.get(RUTA_SONDA, headers={"Authorization": cabecera})
        if token is None:
            return self.cliente.get(RUTA_SONDA)
        return self.cliente.get(
            RUTA_SONDA, headers={"Authorization": f"Bearer {token}"}
        )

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
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        if token is not None:
            self.assertNotIn(token, respuesta.text)
        self.assertNotIn("app_metadata", respuesta.text)

    # -- servicio publicado sin cambios (PRESERVE) -----------------------

    def test_salud_sigue_responsiendo_sin_token(self) -> None:
        respuesta = self.cliente.get(f"{PREFIJO}/salud")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["estado"], "ok")

    def test_el_openapi_solo_publica_las_rutas_del_contrato(self) -> None:
        publicada = TestClient(crear_app())

        rutas = publicada.get(f"{PREFIJO}/openapi.json").json()["paths"]

        # ``RECURSOS`` es el registro que declara cada ruta publicada (§4.2):
        # un router nuevo entra ahí al incluirse, así que esta prueba no fija
        # una lista literal de rutas. El snapshot literal de rutas lo mantiene
        # ``T15``; aquí solo se comprueba que la dependencia no publica nada
        # fuera del registro.
        self.assertEqual(sorted(rutas), sorted(RECURSOS))
        self.assertNotIn(RUTA_SONDA, rutas)

    # -- token válido ----------------------------------------------------

    def test_token_es256_valido_entrega_la_identidad(self) -> None:
        respuesta = self._pedir(soporte.token(self.claves))

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(
            respuesta.json(),
            {
                "sub": soporte.SUB_OPERADOR,
                "rol": "operador",
                "aeropuerto": "SCL",
            },
        )

    def test_token_rs256_valido_entrega_la_identidad(self) -> None:
        token = soporte.token(
            self.claves,
            algoritmo="RS256",
            kid=soporte.KID_RSA,
            sub=soporte.SUB_PRESENTADOR,
            app_metadata={"rol": "presentador"},
        )

        respuesta = self._pedir(token)

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["rol"], "presentador")
        self.assertIsNone(respuesta.json()["aeropuerto"])

    def test_el_esquema_bearer_no_distingue_mayusculas(self) -> None:
        respuesta = self._pedir(
            None,
            cabecera=f"bearer {soporte.token(self.claves)}",
        )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)

    def test_dos_peticiones_dentro_de_la_ventana_usan_una_sola_descarga(self) -> None:
        self._pedir(soporte.token(self.claves))
        self._pedir(soporte.token(self.claves))

        self.assertEqual(self.transporte.descargas, 1)
        self.assertEqual(self.transporte.urls, [soporte.JWKS_URL])

    # -- credencial ausente o mal formada --------------------------------

    def test_sin_cabecera_authorization_responde_401(self) -> None:
        self._error(self._pedir(None), "NO_AUTENTICADO")

    def test_esquema_distinto_de_bearer_responde_401(self) -> None:
        token = soporte.token(self.claves)

        self._error(
            self._pedir(None, cabecera=f"Basic {token}"), "NO_AUTENTICADO", token=token
        )

    def test_bearer_sin_token_responde_401(self) -> None:
        for cabecera in ("Bearer", "Bearer ", "Bearer    "):
            with self.subTest(cabecera=cabecera):
                self._error(
                    self._pedir(None, cabecera=cabecera), "NO_AUTENTICADO"
                )

    # -- token inválido --------------------------------------------------

    def test_token_expirado_responde_401(self) -> None:
        token = soporte.token(self.claves, exp=int(time.time()) - 45)

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_la_tolerancia_de_30_segundos_se_aplica(self) -> None:
        token = soporte.token(self.claves, exp=int(time.time()) - 20)

        respuesta = self._pedir(token)

        self.assertEqual(respuesta.status_code, 200, respuesta.text)

    def test_audiencia_incorrecta_responde_401(self) -> None:
        token = soporte.token(self.claves, aud="otra-audiencia")

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_emisor_incorrecto_responde_401(self) -> None:
        token = soporte.token(
            self.claves, iss="https://otro-proyecto.supabase.co/auth/v1"
        )

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_firma_manipulada_responde_401(self) -> None:
        original = soporte.token(self.claves)
        token = soporte.firma_alterada(original)

        self.assertNotEqual(
            soporte.firma_bytes(token), soporte.firma_bytes(original)
        )
        self.assertEqual(token.split(".")[:2], original.split(".")[:2])
        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_la_firma_alterada_cambia_los_bytes_y_el_primer_caracter(self) -> None:
        # Regresión del fixture: alterar solo el último carácter base64url podía
        # tocar únicamente bits de relleno y dejar la firma intacta, y elegir el
        # reemplazo mirando el último carácter podía repetir el primero.
        for algoritmo, kid in (("ES256", soporte.KID_EC), ("RS256", soporte.KID_RSA)):
            with self.subTest(algoritmo=algoritmo):
                original = soporte.token(self.claves, algoritmo=algoritmo, kid=kid)
                alterada = soporte.firma_alterada(original)
                firma_original = original.split(".")[2]
                firma_alterada = alterada.split(".")[2]

                self.assertNotEqual(
                    soporte.firma_bytes(alterada), soporte.firma_bytes(original)
                )
                self.assertEqual(
                    len(soporte.firma_bytes(alterada)),
                    len(soporte.firma_bytes(original)),
                )
                self.assertNotEqual(firma_alterada[0], firma_original[0])
                self.assertNotEqual(firma_alterada, firma_original)
                self.assertEqual(
                    alterada.split(".")[:2], original.split(".")[:2]
                )
                # Determinista: la misma entrada produce siempre la misma alteración.
                self.assertEqual(alterada, soporte.firma_alterada(original))

    def test_token_sin_firma_responde_401(self) -> None:
        token = soporte.token_sin_firma(soporte.claims())

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_token_hs256_con_la_clave_publica_responde_401(self) -> None:
        token = soporte.token_hs256_con_clave_publica(self.claves)

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_token_sin_sub_responde_401(self) -> None:
        token = soporte.token(self.claves, quitar=("sub",))

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    def test_token_de_otro_kid_responde_401(self) -> None:
        token = soporte.token(self.claves, kid="clave-que-no-publica-el-jwks")

        self._error(self._pedir(token), "NO_AUTENTICADO", token=token)

    # -- autorización: solo app_metadata ---------------------------------

    def test_sin_app_metadata_responde_403(self) -> None:
        token = soporte.token(self.claves, quitar=("app_metadata",))

        self._error(self._pedir(token), "SIN_PERMISO", token=token)

    def test_rol_en_user_metadata_no_autoriza(self) -> None:
        token = soporte.token(
            self.claves,
            quitar=("app_metadata",),
            user_metadata={"rol": "operador", "aeropuerto": "SCL"},
        )

        self._error(self._pedir(token), "SIN_PERMISO", token=token)

    def test_rol_de_nivel_superior_no_autoriza(self) -> None:
        token = soporte.token(
            self.claves,
            quitar=("app_metadata",),
            rol="operador",
            aeropuerto="SCL",
        )

        self._error(self._pedir(token), "SIN_PERMISO", token=token)

    def test_rol_fuera_del_vocabulario_responde_403(self) -> None:
        for rol in ("admin", "", None):
            with self.subTest(rol=rol):
                token = soporte.token(
                    self.claves,
                    app_metadata={"rol": rol, "aeropuerto": "SCL"},
                )
                self._error(self._pedir(token), "SIN_PERMISO", token=token)

    def test_aeropuerto_fuera_del_vocabulario_responde_403(self) -> None:
        token = soporte.token(
            self.claves,
            app_metadata={"rol": "operador", "aeropuerto": "GRU"},
        )

        self._error(self._pedir(token), "SIN_PERMISO", token=token)

    # -- JWKS no disponible ----------------------------------------------

    def test_jwks_no_disponible_responde_503(self) -> None:
        self.transporte.fallo = OSError("el JWKS no responde")

        self._error(self._pedir(soporte.token(self.claves)), "DEPENDENCIA_NO_DISPONIBLE")

    def test_servicio_sin_configuracion_falla_cerrado(self) -> None:
        cliente = TestClient(_aplicacion(None))

        with mock.patch.dict("os.environ", {"SUPABASE_URL": ""}):
            self._error(
                cliente.get(
                    RUTA_SONDA,
                    headers={"Authorization": f"Bearer {soporte.token(self.claves)}"},
                ),
                "DEPENDENCIA_NO_DISPONIBLE",
            )


if __name__ == "__main__":
    unittest.main()
