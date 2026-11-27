"""Configuración de la verificación JWT de Supabase Auth (``AGENT.md`` §8, §3).

La verificación es *estática*: el emisor y el JWKS se derivan de la variable
``SUPABASE_URL`` y nunca del propio token. Un token no puede elegir su URL de
claves (``jku``, ``x5u`` o el ``iss`` recibido), así que no hay forma de apuntar
la verificación a un emisor ajeno.

Valores fijados por §8:

- JWKS ``https://<proyecto>.supabase.co/auth/v1/.well-known/jwks.json``;
- audiencia ``SUPABASE_JWT_AUD`` con ``authenticated`` por defecto (§3);
- ``exp`` con 30 s de tolerancia y caché de JWKS de 10 min;
- solo algoritmos asimétricos: ES256 y RS256. HS256 se rechaza aunque el JWKS
  publique una clave ``oct``, porque aceptar HMAC con una clave pública es la
  confusión de algoritmo clásica.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlparse

from app.seguridad.errores import ErrorConfiguracion

#: Variable de §3 de la que se derivan el emisor y el JWKS.
VARIABLE_URL = "SUPABASE_URL"
#: Variable de §3 de la audiencia esperada.
VARIABLE_AUDIENCIA = "SUPABASE_JWT_AUD"

#: Audiencia por defecto de Supabase Auth (§3).
AUDIENCIA_POR_DEFECTO = "authenticated"
#: Algoritmos de firma aceptados (§8): solo asimétricos, en ese orden.
ALGORITMOS_PERMITIDOS: tuple[str, ...] = ("ES256", "RS256")
#: ``exp`` con 30 s de tolerancia (§8).
TOLERANCIA_SEGUNDOS = 30
#: Caché de JWKS de 10 min (§8).
VIGENCIA_CACHE_SEGUNDOS = 600
#: Ruta del JWKS dentro del proyecto Supabase (§8).
RUTA_JWKS = "/auth/v1/.well-known/jwks.json"
#: Ruta del emisor (``iss``) del proyecto Supabase (§8).
RUTA_EMISOR = "/auth/v1"


def _exigir_https(url: str, nombre: str) -> None:
    """El emisor y el JWKS son HTTPS, sin credenciales en la URL."""

    partes = urlparse(url)
    if partes.scheme != "https" or not partes.netloc or partes.username or partes.password:
        raise ErrorConfiguracion(
            f"{nombre} inválida: se espera una URL https con host: {url}"
        )


def _exigir_origen(url: str, nombre: str) -> None:
    """``SUPABASE_URL`` es un origen: sin ruta extra, consulta ni fragmento."""

    _exigir_https(url, nombre)
    partes = urlparse(url)
    if partes.query or partes.fragment or partes.path not in ("", "/"):
        raise ErrorConfiguracion(
            f"{nombre} inválida: se espera solo el origen del proyecto, "
            f"sin ruta, consulta ni fragmento: {url}"
        )


@dataclass(frozen=True)
class ConfiguracionJwt:
    """Parámetros de verificación ya resueltos; inmutable por diseño.

    ``jwks_url`` y ``emisor`` son la **única** fuente de claves y de emisor
    aceptada: el token nunca los aporta.
    """

    jwks_url: str
    emisor: str
    audiencia: str = AUDIENCIA_POR_DEFECTO
    algoritmos: tuple[str, ...] = ALGORITMOS_PERMITIDOS
    tolerancia_segundos: int = TOLERANCIA_SEGUNDOS
    vigencia_cache_segundos: int = VIGENCIA_CACHE_SEGUNDOS

    def __post_init__(self) -> None:
        _exigir_https(self.jwks_url, "jwks_url")
        _exigir_https(self.emisor, "emisor")
        if not self.audiencia.strip():
            raise ErrorConfiguracion("la audiencia no puede estar vacía")
        if not self.algoritmos:
            raise ErrorConfiguracion("se requiere al menos un algoritmo de firma")
        fuera = [algoritmo for algoritmo in self.algoritmos if algoritmo not in ALGORITMOS_PERMITIDOS]
        if fuera:
            raise ErrorConfiguracion(
                "algoritmos no permitidos por AGENT.md §8: " + ", ".join(fuera)
            )
        if self.tolerancia_segundos < 0:
            raise ErrorConfiguracion("la tolerancia de exp no puede ser negativa")
        if self.vigencia_cache_segundos <= 0:
            raise ErrorConfiguracion("la vigencia del caché de JWKS debe ser positiva")


def configuracion_desde_entorno(
    entorno: Mapping[str, str] | None = None,
) -> ConfiguracionJwt:
    """Lee ``SUPABASE_URL`` y ``SUPABASE_JWT_AUD`` (§3) y deriva emisor y JWKS.

    Falla cerrado: sin ``SUPABASE_URL`` no hay verificación posible y se informa
    la variable faltante, nunca se acepta un token sin comprobar la firma.
    """

    variables = os.environ if entorno is None else entorno
    base = (variables.get(VARIABLE_URL) or "").strip().rstrip("/")
    if not base:
        raise ErrorConfiguracion(
            f"falta {VARIABLE_URL}: no se puede verificar la firma de los tokens"
        )
    _exigir_origen(base, VARIABLE_URL)
    audiencia = (variables.get(VARIABLE_AUDIENCIA) or "").strip()
    return ConfiguracionJwt(
        jwks_url=f"{base}{RUTA_JWKS}",
        emisor=f"{base}{RUTA_EMISOR}",
        audiencia=audiencia or AUDIENCIA_POR_DEFECTO,
    )
