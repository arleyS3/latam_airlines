"""Errores de la verificación de identidad (``AGENT.md`` §8).

Tres fallas distintas no se confunden entre sí, porque el contrato de §4.3
reserva un código HTTP para cada una:

- ``ErrorToken``: el token falta, está vencido, no corresponde a esta audiencia
  o emisor, no trae ``sub`` o su firma no es válida ⇒ ``401 NO_AUTENTICADO``;
- ``ErrorRol``: el token es válido pero no autoriza nada, porque
  ``app_metadata`` no trae un ``rol`` del vocabulario de §2 o trae un
  ``aeropuerto`` fuera de él ⇒ ``403 SIN_PERMISO``;
- ``ErrorJwks``: el JWKS no se pudo descargar, no tiene la forma esperada o no
  publica ninguna clave utilizable ⇒ ``503 DEPENDENCIA_NO_DISPONIBLE``. Un fallo
  de infraestructura nunca se disfraza de “token inválido”.
- ``ErrorConfiguracion``: faltan o son inválidas las variables de §3
  (``SUPABASE_URL``, ``SUPABASE_JWT_AUD``); el servicio falla cerrado.

``motivo`` es texto interno para diagnósticos: no lleva el token, ni los
claims, ni el JWKS, y no se publica en la respuesta de error.
"""

from __future__ import annotations


class ErrorSeguridad(Exception):
    """Base de la verificación de identidad; nunca se publica tal cual."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


class ErrorConfiguracion(ErrorSeguridad):
    """Variable de entorno ausente o inválida para verificar tokens (§3)."""


class ErrorToken(ErrorSeguridad):
    """Token ausente o inválido (firma, ``aud``, ``iss``, ``exp``, ``sub``)."""


class ErrorRol(ErrorSeguridad):
    """Token válido sin claims de autorización utilizables (``app_metadata``)."""


class ErrorJwks(ErrorSeguridad):
    """JWKS no disponible o sin claves utilizables (fallo de dependencia)."""
