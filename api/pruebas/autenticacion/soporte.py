#!/usr/bin/env python3
"""Fixtures compartidas de las pruebas de autenticación (T11 · §8).

Ninguna prueba de esta carpeta toca la red ni Supabase: las claves EC (ES256) y
RSA (RS256) se generan en memoria para cada ejecución, el JWKS se sirve con una
función inyectada y el reloj del caché es falso. Así la firma se ejerce de
verdad con ``cryptography`` sin credenciales, sin endpoints vivos y sin
depender del reloj de la máquina.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Callable, Iterable, Mapping

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

#: Proyecto Supabase simulado: no existe una instancia viva detrás de esta URL.
PROYECTO = "https://proyecto.supabase.co"
#: Emisor esperado, derivado de ``SUPABASE_URL`` (``AGENT.md`` §8).
EMISOR = f"{PROYECTO}/auth/v1"
#: JWKS esperado, derivado de ``SUPABASE_URL`` (``AGENT.md`` §8).
JWKS_URL = f"{EMISOR}/.well-known/jwks.json"
#: Audiencia por defecto de §3 (``SUPABASE_JWT_AUD``).
AUDIENCIA = "authenticated"

#: Sujetos simulados (UUID, sin datos personales: ``AGENT.md`` §8).
SUB_PASAJERO = "11111111-1111-4111-8111-111111111111"
SUB_OPERADOR = "99999999-9999-4999-8999-999999999999"
SUB_PRESENTADOR = "88888888-8888-4888-8888-888888888888"

KID_EC = "clave-ec-prueba"
KID_RSA = "clave-rsa-prueba"
KID_HMAC = "clave-hmac-prueba"
SECRETO_HMAC = "secreto-simetrico-que-el-servicio-no-acepta"


def jwk_publico(clave: Any, algoritmo: str, kid: str, *, uso: str = "sig") -> dict:
    """JWK público de una clave EC/RSA, con ``kid``, ``alg`` y ``use``."""

    clase = (
        jwt.algorithms.ECAlgorithm
        if algoritmo == "ES256"
        else jwt.algorithms.RSAAlgorithm
    )
    datos = json.loads(clase.to_jwk(clave))
    datos.update({"kid": kid, "alg": algoritmo, "use": uso})
    return datos


def jwk_hmac(secreto: str = SECRETO_HMAC) -> dict:
    """JWK simétrico (``oct``): el servicio nunca debe aceptarlo."""

    codificado = base64.urlsafe_b64encode(secreto.encode("utf-8")).rstrip(b"=")
    return {
        "kty": "oct",
        "kid": KID_HMAC,
        "alg": "HS256",
        "use": "sig",
        "k": codificado.decode("ascii"),
    }


class Claves:
    """Par de claves efímeras: una EC (ES256) y una RSA (RS256)."""

    def __init__(self) -> None:
        self.ec = ec.generate_private_key(ec.SECP256R1())
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def privada(self, algoritmo: str) -> Any:
        return self.ec if algoritmo == "ES256" else self.rsa

    def jwks(self, *, incluir: Iterable[str] = (KID_EC, KID_RSA)) -> dict:
        """Documento JWKS con las claves indicadas, en el orden pedido."""

        disponibles: dict[str, dict] = {
            KID_EC: jwk_publico(self.ec.public_key(), "ES256", KID_EC),
            KID_RSA: jwk_publico(self.rsa.public_key(), "RS256", KID_RSA),
            KID_HMAC: jwk_hmac(),
        }
        return {"keys": [disponibles[kid] for kid in incluir]}


def claims(*quitar: str, **cambios: Any) -> dict:
    """Payload válido por defecto: cualquier campo se reemplaza o se quita."""

    base: dict[str, Any] = {
        "iss": EMISOR,
        "aud": AUDIENCIA,
        "exp": int(time.time()) + 300,
        "sub": SUB_OPERADOR,
        "app_metadata": {"rol": "operador", "aeropuerto": "SCL"},
    }
    for nombre in quitar:
        base.pop(nombre, None)
    base.update(cambios)
    return base


def token(
    claves: Claves,
    *,
    algoritmo: str = "ES256",
    kid: str | None = KID_EC,
    quitar: tuple[str, ...] = (),
    **cambios: Any,
) -> str:
    """JWT firmado con la clave efímera correspondiente al algoritmo."""

    encabezado = {"kid": kid} if kid is not None else None
    return jwt.encode(
        claims(*quitar, **cambios),
        claves.privada(algoritmo),
        algorithm=algoritmo,
        headers=encabezado,
    )


def firma_bytes(token: str) -> bytes:
    """Bytes reales de la firma del JWT, ya decodificados de base64url."""

    partes = token.split(".")
    if len(partes) != 3 or not partes[2]:
        raise ValueError("el token no tiene una firma base64url")
    return _decodificar_base64url(partes[2])


def firma_alterada(token: str, *, byte: int = 0, xor: int = 0xFF) -> str:
    """Token con un byte real de la firma alterado y la firma recodificada.

    Se decodifica la firma, se cambia un byte y se vuelve a codificar: los bytes
    de firma cambian de verdad, no solo bits de relleno que base64url ignora.
    Con el byte 0 y ``xor=0xFF`` también cambia el primer carácter base64url
    (los seis bits altos se invierten), así que la prueba nunca deja el token
    intacto ni depende del último carácter.
    """

    partes = token.split(".")
    if len(partes) != 3:
        raise ValueError("el token no tiene tres segmentos")
    firma = _decodificar_base64url(partes[2]) if partes[2] else b""
    if not firma:
        raise ValueError("el token no tiene firma que alterar")
    alterada = bytearray(firma)
    alterada[byte % len(alterada)] ^= xor
    if bytes(alterada) == firma:  # pragma: no cover - un xor distinto de 0 lo impide
        raise ValueError("la alteración no cambió ningún byte de la firma")
    recodificada = base64.urlsafe_b64encode(bytes(alterada)).rstrip(b"=").decode("ascii")
    return f"{partes[0]}.{partes[1]}.{recodificada}"


def _decodificar_base64url(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def token_sin_firma(claims_previos: Mapping[str, Any] | None = None) -> str:
    """JWT con ``alg: none``: un token sin firma nunca es válido."""

    def _b64(datos: Mapping[str, Any]) -> str:
        crudo = json.dumps(datos, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(crudo).rstrip(b"=").decode("ascii")

    return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(claims_previos or {})}."


def token_hs256_con_clave_publica(claves: Claves, **cambios: Any) -> str:
    """Confusión de algoritmo clásica: HS256 usando el PEM público como secreto.

    PyJWT se niega a firmar HS256 con una clave asimétrica, así que la firma se
    arma a mano: es exactamente lo que haría un atacante con un token
    ``alg: HS256`` y ``kid`` de la clave EC publicada.
    """

    publica = claves.ec.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    def _b64(crudo: bytes) -> str:
        return base64.urlsafe_b64encode(crudo).rstrip(b"=").decode("ascii")

    cabecera = _b64(
        json.dumps(
            {"alg": "HS256", "typ": "JWT", "kid": KID_EC}, separators=(",", ":")
        ).encode("utf-8")
    )
    cuerpo = _b64(json.dumps(claims(**cambios), separators=(",", ":")).encode("utf-8"))
    firma = hmac.new(publica, f"{cabecera}.{cuerpo}".encode("ascii"), hashlib.sha256)
    return f"{cabecera}.{cuerpo}.{_b64(firma.digest())}"


class JwksSimulado:
    """Transporte falso del JWKS: cuenta descargas y permite forzar fallos."""

    def __init__(self, documento: Any) -> None:
        self.documento = documento
        self.descargas = 0
        self.urls: list[str] = []
        self.fallo: Exception | None = None

    def __call__(self, url: str) -> Any:
        self.descargas += 1
        self.urls.append(url)
        if self.fallo is not None:
            raise self.fallo
        return self.documento


class RelojFalso:
    """Reloj monótono controlado por la prueba (segundos)."""

    def __init__(self, inicio: float = 1000.0) -> None:
        self.ahora = inicio

    def __call__(self) -> float:
        return self.ahora

    def avanzar(self, segundos: float) -> None:
        self.ahora += segundos


def documento_invalido() -> Callable[[str], Any]:
    """Transporte que devuelve un JWKS sin la forma ``{"keys": [...]}``."""

    return lambda _url: {"no_es_un_jwks": []}
