"""JWKS de Supabase Auth con caché de 10 min (``AGENT.md`` §8).

El servicio descarga el JWKS desde la URL **configurada** (§8, ``SUPABASE_URL``)
y cachea las claves ``vigencia_cache_segundos`` (600 s por §8). Dentro de la
ventana no se vuelve a pedir el documento; al cumplirla se refresca una vez y
el resto de peticiones reutilizan el resultado.

Reglas de seguridad del caché:

- una clave simétrica (``kty: oct``) o con ``use: enc`` nunca verifica firmas:
  el catálogo de algoritmos permitidos es solo ``ES256``/``RS256``;
- un ``kid`` que el JWKS no publica no es válido y no fuerza descargas
  adicionales (un ``kid`` inventado no puede martillar el endpoint);
- un fallo de descarga **no** se cachea: se informa ``ErrorJwks`` y la petición
  siguiente lo vuelve a intentar.

La descarga real usa ``urllib`` con tiempo límite; las pruebas inyectan su propio
transporte, así que no hay red ni credenciales en la suite.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping
from urllib.request import urlopen

import jwt

from app.seguridad.configuracion import ConfiguracionJwt
from app.seguridad.errores import ErrorJwks, ErrorToken

#: Tiempo límite de la descarga del JWKS, en segundos.
TIEMPO_LIMITE_SEGUNDOS = 5.0


def obtener_jwks(url: str, *, tiempo_limite: float = TIEMPO_LIMITE_SEGUNDOS) -> Any:
    """Descarga el JWKS configurado y devuelve su JSON ya decodificado."""

    with urlopen(url, timeout=tiempo_limite) as respuesta:  # noqa: S310 - URL configurada
        return json.loads(respuesta.read().decode("utf-8"))


class CacheJwks:
    """Claves públicas del JWKS configurado, cacheadas por ventana de tiempo.

    ``obtener`` y ``reloj`` son inyectables para que las pruebas usen un
    transporte simulado y un reloj falso sin tocar la red ni el reloj real.
    """

    def __init__(
        self,
        configuracion: ConfiguracionJwt,
        *,
        obtener: Callable[[str], Any] = obtener_jwks,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self.configuracion = configuracion
        self._obtener = obtener
        self._reloj = reloj
        self._claves: dict[str | None, jwt.PyJWK] | None = None
        self._consultado_en = 0.0

    # -- API -------------------------------------------------------------

    def clave(self, *, kid: str | None, algoritmo: str) -> jwt.PyJWK:
        """Clave pública que corresponde al ``kid`` y al algoritmo del token."""

        if algoritmo not in self.configuracion.algoritmos:
            raise ErrorToken(f"algoritmo de firma no permitido: {algoritmo}")
        claves = self._vigentes()
        if kid is None:
            candidatas = [
                clave
                for clave in claves.values()
                if clave.algorithm_name == algoritmo
            ]
            if len(candidatas) == 1:
                return candidatas[0]
            raise ErrorToken("el token no declara 'kid' y el JWKS no tiene una sola clave")
        clave = claves.get(kid)
        if clave is None:
            raise ErrorToken(f"el JWKS no publica la clave '{kid}'")
        if clave.algorithm_name != algoritmo:
            raise ErrorToken(
                f"la clave '{kid}' es {clave.algorithm_name} y el token declara {algoritmo}"
            )
        return clave

    # -- caché -----------------------------------------------------------

    def _vigentes(self) -> dict[str | None, jwt.PyJWK]:
        ahora = self._reloj()
        vencido = (
            self._claves is None
            or ahora - self._consultado_en >= self.configuracion.vigencia_cache_segundos
        )
        if vencido:
            self._claves = self._descargar()
            self._consultado_en = ahora
        claves = self._claves
        if claves is None:  # pragma: no cover - _descargar nunca devuelve vacío
            raise ErrorJwks("no hay claves de firma disponibles")
        return claves

    def _descargar(self) -> dict[str | None, jwt.PyJWK]:
        url = self.configuracion.jwks_url
        try:
            documento = self._obtener(url)
        except (OSError, ValueError) as error:
            raise ErrorJwks(f"no se pudo descargar el JWKS de {url}") from error
        if not isinstance(documento, Mapping):
            raise ErrorJwks("el JWKS no tiene la forma de un objeto JSON")
        try:
            conjunto = jwt.PyJWKSet.from_dict(dict(documento))
        except jwt.PyJWTError as error:
            raise ErrorJwks(f"el JWKS de {url} no es válido") from error

        claves: dict[str | None, jwt.PyJWK] = {}
        for clave in conjunto.keys:
            if clave.algorithm_name not in self.configuracion.algoritmos:
                continue
            if clave.public_key_use not in (None, "sig"):
                continue
            claves.setdefault(clave.key_id, clave)
        if not claves:
            raise ErrorJwks(f"el JWKS de {url} no publica claves de firma utilizables")
        return claves
