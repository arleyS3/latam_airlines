"""Seguridad e identidad del servicio (``AGENT.md`` §8).

Verificación del JWT de Supabase Auth con JWKS cacheado, y la dependencia
FastAPI que las rutas protegidas de §5 declaran:

- ``configuracion``: emisor, JWKS y audiencia derivados de ``SUPABASE_URL`` y
  ``SUPABASE_JWT_AUD`` (§3), con algoritmos asimétricos y tolerancia de §8;
- ``jwks``: claves públicas del JWKS configurado, cacheadas 10 min;
- ``jwt``: verificación de firma, ``aud``, ``iss``, ``exp`` y ``sub``, e
  ``Identidad`` construida solo desde ``app_metadata``;
- ``dependencia``: ``identidad_actual`` para las firmas de las rutas;
- ``errores``: token inválido (401), rol no autorizado (403) y JWKS no
  disponible (503), sin mezclarlos.

Nada de este paquete se registra en ``app/main.py``: el cableado de las rutas
protegidas corresponde a la unidad del endpoint.
"""

from __future__ import annotations

from app.seguridad.configuracion import (
    ALGORITMOS_PERMITIDOS,
    AUDIENCIA_POR_DEFECTO,
    TOLERANCIA_SEGUNDOS,
    VIGENCIA_CACHE_SEGUNDOS,
    ConfiguracionJwt,
    configuracion_desde_entorno,
)
from app.seguridad.dependencia import (
    ATRIBUTO_VERIFICADOR,
    IdentidadVerificada,
    identidad_actual,
    token_de_la_cabecera,
    verificador_de,
)
from app.seguridad.errores import (
    ErrorConfiguracion,
    ErrorJwks,
    ErrorRol,
    ErrorSeguridad,
    ErrorToken,
)
from app.seguridad.jwks import CacheJwks
from app.seguridad.jwt import AEROPUERTOS, ROLES, Identidad, Rol, VerificadorJwt

__all__ = [
    "AEROPUERTOS",
    "ALGORITMOS_PERMITIDOS",
    "ATRIBUTO_VERIFICADOR",
    "AUDIENCIA_POR_DEFECTO",
    "CacheJwks",
    "ConfiguracionJwt",
    "ErrorConfiguracion",
    "ErrorJwks",
    "ErrorRol",
    "ErrorSeguridad",
    "ErrorToken",
    "Identidad",
    "IdentidadVerificada",
    "ROLES",
    "Rol",
    "TOLERANCIA_SEGUNDOS",
    "VIGENCIA_CACHE_SEGUNDOS",
    "VerificadorJwt",
    "configuracion_desde_entorno",
    "identidad_actual",
    "token_de_la_cabecera",
    "verificador_de",
]
