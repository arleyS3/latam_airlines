"""Verificación de firma y claims del JWT de Supabase Auth (``AGENT.md`` §8).

Un token se acepta solo si:

1. trae ``kid`` de una clave publicada por el JWKS **configurado** y su
   algoritmo de firma es ``ES256`` o ``RS256``;
2. la firma valida con esa clave pública, la audiencia es
   ``SUPABASE_JWT_AUD``, el emisor es el del proyecto configurado y ``exp``
   todavía no venció con los 30 s de tolerancia de §8;
3. trae ``sub`` no vacío.

La autorización se lee **exclusivamente** de ``app_metadata.rol`` y
``app_metadata.aeropuerto`` (§8). ``user_metadata`` es editable por el usuario,
así que un ``rol`` ahí —o en el nivel superior de los claims— no autoriza nada:
el token es válido pero no tiene permisos (``ErrorRol`` ⇒ 403).

``Identidad`` no transporta el token: lo que viaja al resto del servicio son el
``sub`` y los dos claims de autorización, y §8 prohíbe además registrarlos
completos en logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

import jwt

from app.seguridad.configuracion import ConfiguracionJwt
from app.seguridad.errores import ErrorRol, ErrorToken
from app.seguridad.jwks import CacheJwks

#: Roles del vocabulario controlado de ``AGENT.md`` §2.
Rol = Literal["pasajero", "operador", "presentador"]
ROLES: tuple[Rol, ...] = ("pasajero", "operador", "presentador")
#: Aeropuertos del vocabulario controlado de ``AGENT.md`` §2.
Aeropuerto = Literal["SCL", "LIM"]
AEROPUERTOS: tuple[Aeropuerto, ...] = ("SCL", "LIM")


@dataclass(frozen=True)
class Identidad:
    """Sujeto autenticado: principal y claims de autorización de ``app_metadata``."""

    sub: str
    rol: Rol
    aeropuerto: Aeropuerto | None


class VerificadorJwt:
    """Verifica el JWT y construye la ``Identidad`` de la petición."""

    def __init__(
        self, configuracion: ConfiguracionJwt, jwks: CacheJwks | None = None
    ) -> None:
        self.configuracion = configuracion
        self.jwks = jwks if jwks is not None else CacheJwks(configuracion)

    def verificar(self, token: str) -> Identidad:
        """Devuelve la identidad del token o levanta un error de seguridad."""

        if not isinstance(token, str) or not token.strip():
            raise ErrorToken("falta el token")
        encabezado = self._encabezado(token)
        algoritmo = encabezado.get("alg")
        if not isinstance(algoritmo, str) or algoritmo not in self.configuracion.algoritmos:
            raise ErrorToken(f"algoritmo de firma no permitido: {algoritmo!r}")
        kid = encabezado.get("kid")
        if kid is not None and not isinstance(kid, str):
            raise ErrorToken("el token declara un 'kid' que no es texto")
        clave = self.jwks.clave(kid=kid, algoritmo=algoritmo)
        claims = self._claims(token, clave, algoritmo)
        return self._identidad(claims)

    # -- pasos -----------------------------------------------------------

    @staticmethod
    def _encabezado(token: str) -> Mapping[str, Any]:
        try:
            encabezado = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError as error:
            raise ErrorToken(f"el token no tiene un encabezado JWT válido: {error}") from error
        if not isinstance(encabezado, Mapping):
            raise ErrorToken("el encabezado del token no es un objeto JSON")
        return encabezado

    def _claims(
        self, token: str, clave: jwt.PyJWK, algoritmo: str
    ) -> Mapping[str, Any]:
        try:
            claims = jwt.decode(
                token,
                key=clave.key,
                algorithms=[algoritmo],
                audience=self.configuracion.audiencia,
                issuer=self.configuracion.emisor,
                leeway=self.configuracion.tolerancia_segundos,
                options={
                    "require": ["exp", "aud", "iss", "sub"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_aud": True,
                    "verify_iss": True,
                },
            )
        except jwt.InvalidTokenError as error:
            raise ErrorToken(f"el token no supera la verificación: {error}") from error
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise ErrorToken("el token no declara un 'sub' utilizable")
        return claims

    @staticmethod
    def _identidad(claims: Mapping[str, Any]) -> Identidad:
        app_metadata = claims.get("app_metadata")
        if not isinstance(app_metadata, Mapping):
            raise ErrorRol("el token no declara 'app_metadata'")
        rol = app_metadata.get("rol")
        if rol not in ROLES:
            raise ErrorRol(f"app_metadata.rol fuera del vocabulario: {rol!r}")
        aeropuerto = app_metadata.get("aeropuerto")
        if aeropuerto is not None and aeropuerto not in AEROPUERTOS:
            raise ErrorRol(
                f"app_metadata.aeropuerto fuera del vocabulario: {aeropuerto!r}"
            )
        return Identidad(
            sub=str(claims["sub"]).strip(), rol=rol, aeropuerto=aeropuerto
        )
