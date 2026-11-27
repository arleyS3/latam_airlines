#!/usr/bin/env python3
"""Pruebas de configuración y caché del JWKS (T11 · §8 de ``AGENT.md``).

Reglas verificables de ``AGENT.md`` §8 y §3 que cubre este módulo:

- el JWKS se deriva de ``SUPABASE_URL`` con la forma exacta
  ``https://<proyecto>.supabase.co/auth/v1/.well-known/jwks.json`` y el emisor
  esperado es ``https://<proyecto>.supabase.co/auth/v1``;
- la audiencia sale de ``SUPABASE_JWT_AUD`` y por defecto es ``authenticated``;
- la configuración solo admite algoritmos asimétricos: jamás HS256 con una
  clave pública (confusión de algoritmo);
- el JWKS se cachea 10 min (600 s): dentro de la ventana no se vuelve a
  descargar y al cumplirla se refresca;
- un fallo de descarga no se cachea como vacío: se informa y el siguiente
  intento vuelve a pedir el JWKS;
- una clave simétrica dentro del JWKS, un ``kid`` desconocido o una clave
  marcada ``use: enc`` no sirven para verificar un token.

Ejecución::

    python3 -m unittest discover -s api/pruebas/autenticacion -v

Todo es local: claves efímeras en memoria, transporte del JWKS inyectado y
reloj falso. Si el intérprete no tiene PyJWT/cryptography, las pruebas se
omiten con motivo explícito.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    import soporte

    from app.seguridad.configuracion import (
        ALGORITMOS_PERMITIDOS,
        AUDIENCIA_POR_DEFECTO,
        TOLERANCIA_SEGUNDOS,
        VIGENCIA_CACHE_SEGUNDOS,
        ConfiguracionJwt,
        ErrorConfiguracion,
        configuracion_desde_entorno,
    )
    from app.seguridad.errores import ErrorJwks, ErrorToken
    from app.seguridad.jwks import CacheJwks, obtener_jwks

    CONFIGURACION = ConfiguracionJwt(jwks_url=soporte.JWKS_URL, emisor=soporte.EMISOR)
except ModuleNotFoundError as error:  # pragma: no cover
    if error.name not in {"jwt", "cryptography", "fastapi"}:
        raise
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )
else:
    MOTIVO_OMISION = ""


@unittest.skipUnless(not MOTIVO_OMISION, MOTIVO_OMISION)
class ConfiguracionTest(unittest.TestCase):
    def test_deriva_jwks_y_emisor_desde_supabase_url(self) -> None:
        configuracion = configuracion_desde_entorno(
            {"SUPABASE_URL": soporte.PROYECTO}
        )

        self.assertEqual(configuracion.jwks_url, soporte.JWKS_URL)
        self.assertEqual(configuracion.emisor, soporte.EMISOR)
        self.assertEqual(configuracion.audiencia, "authenticated")
        self.assertEqual(configuracion.audiencia, AUDIENCIA_POR_DEFECTO)
        self.assertEqual(configuracion.algoritmos, ("ES256", "RS256"))
        self.assertEqual(configuracion.algoritmos, ALGORITMOS_PERMITIDOS)
        self.assertEqual(configuracion.tolerancia_segundos, 30)
        self.assertEqual(configuracion.tolerancia_segundos, TOLERANCIA_SEGUNDOS)
        self.assertEqual(configuracion.vigencia_cache_segundos, 600)
        self.assertEqual(
            configuracion.vigencia_cache_segundos, VIGENCIA_CACHE_SEGUNDOS
        )

    def test_audiencia_configurable_y_barra_final_tolerada(self) -> None:
        configuracion = configuracion_desde_entorno(
            {
                "SUPABASE_URL": f"{soporte.PROYECTO}/",
                "SUPABASE_JWT_AUD": "authenticated-demo",
            }
        )

        self.assertEqual(configuracion.jwks_url, soporte.JWKS_URL)
        self.assertEqual(configuracion.emisor, soporte.EMISOR)
        self.assertEqual(configuracion.audiencia, "authenticated-demo")

    def test_audiencia_vacia_usa_el_valor_por_defecto(self) -> None:
        configuracion = configuracion_desde_entorno(
            {"SUPABASE_URL": soporte.PROYECTO, "SUPABASE_JWT_AUD": "   "}
        )

        self.assertEqual(configuracion.audiencia, "authenticated")

    def test_sin_supabase_url_falla_nombrando_la_variable(self) -> None:
        with self.assertRaises(ErrorConfiguracion) as contexto:
            configuracion_desde_entorno({})

        self.assertIn("SUPABASE_URL", str(contexto.exception))

    def test_rechaza_url_sin_https(self) -> None:
        for invalida in (
            "http://proyecto.supabase.co",
            "proyecto.supabase.co",
            "https://",
            "https://proyecto.supabase.co/ruta/extra",
            "https://proyecto.supabase.co?x=1",
        ):
            with self.subTest(url=invalida):
                with self.assertRaises(ErrorConfiguracion):
                    configuracion_desde_entorno({"SUPABASE_URL": invalida})

    def test_rechaza_algoritmos_simetricos_en_la_configuracion(self) -> None:
        for algoritmos in ((), ("HS256",), ("ES256", "HS512")):
            with self.subTest(algoritmos=algoritmos):
                with self.assertRaises(ErrorConfiguracion):
                    ConfiguracionJwt(
                        jwks_url=soporte.JWKS_URL,
                        emisor=soporte.EMISOR,
                        algoritmos=algoritmos,
                    )


@unittest.skipUnless(not MOTIVO_OMISION, MOTIVO_OMISION)
class CacheJwksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.claves = soporte.Claves()
        self.reloj = soporte.RelojFalso()
        self.transporte = soporte.JwksSimulado(self.claves.jwks())
        self.cache = CacheJwks(
            CONFIGURACION, obtener=self.transporte, reloj=self.reloj
        )

    def test_una_descarga_sirve_varias_claves_dentro_de_la_ventana(self) -> None:
        ec = self.cache.clave(kid=soporte.KID_EC, algoritmo="ES256")
        rsa = self.cache.clave(kid=soporte.KID_RSA, algoritmo="RS256")

        self.assertEqual(self.transporte.descargas, 1)
        self.assertEqual(self.transporte.urls, [soporte.JWKS_URL])
        self.assertEqual(ec.key_id, soporte.KID_EC)
        self.assertEqual(rsa.key_id, soporte.KID_RSA)

    def test_la_cache_dura_600_segundos(self) -> None:
        self.cache.clave(kid=soporte.KID_EC, algoritmo="ES256")

        self.reloj.avanzar(599)
        self.cache.clave(kid=soporte.KID_EC, algoritmo="ES256")
        self.assertEqual(self.transporte.descargas, 1)

        self.reloj.avanzar(1)
        self.cache.clave(kid=soporte.KID_EC, algoritmo="ES256")
        self.assertEqual(self.transporte.descargas, 2)

    def test_un_fallo_de_descarga_informa_y_no_se_cachea(self) -> None:
        self.transporte.fallo = OSError("la red no responde")

        with self.assertRaises(ErrorJwks):
            self.cache.clave(kid=soporte.KID_EC, algoritmo="ES256")

        self.transporte.fallo = None
        self.cache.clave(kid=soporte.KID_EC, algoritmo="ES256")
        self.assertEqual(self.transporte.descargas, 2)

    def test_un_documento_con_forma_invalida_informa(self) -> None:
        cache = CacheJwks(
            CONFIGURACION,
            obtener=soporte.documento_invalido(),
            reloj=self.reloj,
        )

        with self.assertRaises(ErrorJwks):
            cache.clave(kid=soporte.KID_EC, algoritmo="ES256")

    def test_un_jwks_sin_claves_utilizables_informa(self) -> None:
        cache = CacheJwks(
            CONFIGURACION,
            obtener=soporte.JwksSimulado(self.claves.jwks(incluir=())),
            reloj=self.reloj,
        )

        with self.assertRaises(ErrorJwks):
            cache.clave(kid=soporte.KID_EC, algoritmo="ES256")

    def test_kid_desconocido_no_es_valido_ni_refuerza_la_descarga(self) -> None:
        with self.assertRaises(ErrorToken):
            self.cache.clave(kid="otra-clave", algoritmo="ES256")

        self.assertEqual(self.transporte.descargas, 1)

    def test_la_clave_simetrica_del_jwks_nunca_se_usa(self) -> None:
        cache = CacheJwks(
            CONFIGURACION,
            obtener=soporte.JwksSimulado(
                self.claves.jwks(incluir=(soporte.KID_EC, soporte.KID_HMAC))
            ),
            reloj=self.reloj,
        )

        with self.assertRaises(ErrorToken):
            cache.clave(kid=soporte.KID_HMAC, algoritmo="ES256")
        # El JWKS puede publicar la clave `oct`, pero el algoritmo del token
        # también se rechaza antes de tocar cualquier clave.
        with self.assertRaises(ErrorToken):
            cache.clave(kid=soporte.KID_HMAC, algoritmo="HS256")

    def test_una_clave_marcada_para_cifrado_no_verifica_firmas(self) -> None:
        documento = {
            "keys": [
                soporte.jwk_publico(
                    self.claves.ec.public_key(),
                    "ES256",
                    soporte.KID_EC,
                    uso="enc",
                )
            ]
        }
        cache = CacheJwks(
            CONFIGURACION,
            obtener=soporte.JwksSimulado(documento),
            reloj=self.reloj,
        )

        with self.assertRaises(ErrorJwks):
            cache.clave(kid=soporte.KID_EC, algoritmo="ES256")

    def test_token_sin_kid_usa_la_unica_clave_publicada(self) -> None:
        unica = CacheJwks(
            CONFIGURACION,
            obtener=soporte.JwksSimulado(
                self.claves.jwks(incluir=(soporte.KID_EC,))
            ),
            reloj=self.reloj,
        )

        self.assertEqual(
            unica.clave(kid=None, algoritmo="ES256").key_id, soporte.KID_EC
        )

    def test_token_sin_kid_con_varias_claves_no_es_valido(self) -> None:
        documento = {
            "keys": [
                soporte.jwk_publico(self.claves.ec.public_key(), "ES256", "ec-1"),
                soporte.jwk_publico(self.claves.ec.public_key(), "ES256", "ec-2"),
            ]
        }
        cache = CacheJwks(
            CONFIGURACION,
            obtener=soporte.JwksSimulado(documento),
            reloj=self.reloj,
        )

        with self.assertRaises(ErrorToken):
            cache.clave(kid=None, algoritmo="ES256")


@unittest.skipUnless(not MOTIVO_OMISION, MOTIVO_OMISION)
class DescargaTest(unittest.TestCase):
    """El transporte HTTP por defecto solo se ejerce con ``urlopen`` simulado."""

    def test_obtener_jwks_decodifica_el_json_del_transporte_http(self) -> None:
        respuesta = mock.MagicMock()
        respuesta.__enter__.return_value.read.return_value = b'{"keys": []}'

        with mock.patch(
            "app.seguridad.jwks.urlopen", return_value=respuesta
        ) as urlopen:
            documento = obtener_jwks(soporte.JWKS_URL, tiempo_limite=3.0)

        self.assertEqual(documento, {"keys": []})
        urlopen.assert_called_once_with(soporte.JWKS_URL, timeout=3.0)


if __name__ == "__main__":
    unittest.main()
