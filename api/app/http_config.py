"""Configuración HTTP del servicio (T23 · S3/S5): CORS, cabeceras y tope de cuerpo.

Este módulo concentra lo que el navegador necesita para consumir la API sin
abrir la superficie del servicio, y lo enchufa como *middleware* de ``app.main``
sin tocar rutas, contratos ni modelos:

- **CORS restringido** (``LATAM_ORIGENES_PERMITIDOS``). Solo los orígenes de la
  lista reciben permiso; la lista vacía deja el servicio **sin CORS**, y nunca
  se publica ``*`` (las peticiones llevan ``Authorization`` y el sobre admite
  credenciales). Las cabeceras permitidas son las que el contrato ya usa
  (§4.2, §8): ``Authorization``, ``Idempotency-Key``, ``If-None-Match`` y
  ``Content-Type``; ``ETag`` y ``X-Traza-Id`` quedan expuestas y el preflight se
  cachea poco tiempo.
- **Cabeceras de endurecimiento** en toda respuesta, incluidos los sobres de
  error: ``X-Content-Type-Options: nosniff`` y ``Referrer-Policy: no-referrer``.
  ``Strict-Transport-Security`` se publica **solo** con ``ENTORNO=produccion``:
  anunciar HSTS en local dejaría el navegador recordando un origen sin TLS.
- **Tope de cuerpo** (``LATAM_CUERPO_MAXIMO_BYTES``, 64 KiB por defecto). Un
  cuerpo mayor se rechaza con el sobre único de §4.1 y el error del catálogo
  ``400 PETICION_INVALIDA`` con ``detalle {campo: cuerpo, motivo:
  demasiado_grande}`` **antes** de que la ruta se ejecute y, por lo tanto, antes
  de cualquier uso del pool. Se revisa ``Content-Length`` y, si la petición no
  lo declara (cuerpo en *streaming*), se cuenta lo recibido hasta el límite.

La configuración se lee **solo** del entorno en el momento de construir la app
(``crear_app``); no hay archivo de configuración ni valores versionados. Un
valor inválido de ``LATAM_CUERPO_MAXIMO_BYTES`` vuelve al valor por defecto, y
de ``LATAM_ORIGENES_PERMITIDOS`` se descartan los elementos que no sean orígenes
``https`` (incluido ``*``). Los valores se restauran en las pruebas, que fijan
el entorno antes de crear cada app.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.contrato.errores import respuesta_de_error
from app.contrato.modelos import CodigoError

#: Orígenes del front permitidos, separados por coma (§9 · Vercel).
VARIABLE_ORIGENES = "LATAM_ORIGENES_PERMITIDOS"
#: Tope del cuerpo de una petición, en bytes.
VARIABLE_CUERPO_MAXIMO = "LATAM_CUERPO_MAXIMO_BYTES"
#: Entorno del despliegue: ``produccion`` habilita HSTS y desactiva ``docs``.
VARIABLE_ENTORNO = "ENTORNO"

#: Tope por defecto: 64 KiB bastan para las cargas del contrato (§5).
CUERPO_MAXIMO_BYTES_POR_DEFECTO = 64 * 1024
#: Cabeceras que el front puede enviar en una petición cruzada (§4.2, §8).
CABECERAS_PERMITIDAS: tuple[str, ...] = (
    "Authorization",
    "Idempotency-Key",
    "If-None-Match",
    "Content-Type",
)
#: Cabeceras que el navegador puede leer de la respuesta (§4.2).
CABECERAS_EXPUESTAS: tuple[str, ...] = ("ETag", "X-Traza-Id")
#: Métodos publicados por el servicio (§5).
METODOS_PERMITIDOS: tuple[str, ...] = ("GET", "POST", "OPTIONS")
#: El preflight se cachea poco: 10 minutos es el máximo del navegador.
PREVUELO_MAX_AGE_SEGUNDOS = 600

#: Cabeceras de endurecimiento presentes en toda respuesta HTTP.
CABECERAS_SEGURIDAD: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)
#: HSTS de un año con subdominios; solo se publica en producción.
HSTS_VALOR = "max-age=31536000; includeSubDomains"

#: ``detalle`` del rechazo por tamaño: el mismo nombre que usa el contrato.
CAMPO_CUERPO = "cuerpo"
MOTIVO_DEMASIADO_GRANDE = "demasiado_grande"


def _variables(entorno: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if entorno is None else entorno


def es_produccion(entorno: Mapping[str, str] | None = None) -> bool:
    """``ENTORNO=produccion`` (sin distinguir mayúsculas ni espacios)."""

    return (
        _variables(entorno).get(VARIABLE_ENTORNO, "local").strip().lower()
        == "produccion"
    )


def _origen_valido(texto: str) -> str | None:
    """Origen ``https`` normalizado, o ``None`` si no es un origen admisible.

    Se acepta un ``/`` final (se descarta) y se normaliza el host a minúsculas
    para que la comparación con la cabecera ``Origin`` del navegador sea estable.
    Se rechazan comodines, esquemas distintos de ``https``, credenciales en la
    URL, ruta, consulta y fragmento.
    """

    limpio = texto.strip()
    if not limpio or limpio == "*":
        return None
    partes = urlsplit(limpio)
    if partes.scheme.lower() != "https" or not partes.netloc:
        return None
    if partes.username or partes.password:
        return None
    if partes.query or partes.fragment:
        return None
    if partes.path not in ("", "/"):
        return None
    return f"https://{partes.netloc.lower()}"


def origenes_permitidos(entorno: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Orígenes ``https`` de ``LATAM_ORIGENES_PERMITIDOS``, sin duplicados.

    Una lista vacía o ausente significa **sin CORS**: el servicio no publica
    ninguna cabecera ``Access-Control-Allow-*`` y no hay comodín de reemplazo.
    """

    crudo = _variables(entorno).get(VARIABLE_ORIGENES) or ""
    vistos: dict[str, None] = {}
    for trozo in crudo.split(","):
        origen = _origen_valido(trozo)
        if origen is not None:
            vistos.setdefault(origen, None)
    return tuple(vistos)


def cuerpo_maximo_bytes(entorno: Mapping[str, str] | None = None) -> int:
    """Tope de cuerpo en bytes; un valor inválido o no positivo usa el defecto."""

    crudo = (_variables(entorno).get(VARIABLE_CUERPO_MAXIMO) or "").strip()
    try:
        valor = int(crudo)
    except (TypeError, ValueError):
        return CUERPO_MAXIMO_BYTES_POR_DEFECTO
    return valor if valor > 0 else CUERPO_MAXIMO_BYTES_POR_DEFECTO


def cabeceras_de_seguridad(
    entorno: Mapping[str, str] | None = None,
) -> tuple[tuple[str, str], ...]:
    """Cabeceras de endurecimiento; HSTS solo cuando ``ENTORNO=produccion``."""

    cabeceras = list(CABECERAS_SEGURIDAD)
    if es_produccion(entorno):
        cabeceras.append(("Strict-Transport-Security", HSTS_VALOR))
    return tuple(cabeceras)


@dataclass(frozen=True)
class ConfiguracionHttp:
    """Configuración HTTP ya resuelta para una app."""

    origenes: tuple[str, ...]
    cuerpo_maximo_bytes: int
    cabeceras: tuple[tuple[str, str], ...]


def configuracion_http(entorno: Mapping[str, str] | None = None) -> ConfiguracionHttp:
    """Resuelve la configuración del entorno una vez, al construir la app."""

    return ConfiguracionHttp(
        origenes=origenes_permitidos(entorno),
        cuerpo_maximo_bytes=cuerpo_maximo_bytes(entorno),
        cabeceras=cabeceras_de_seguridad(entorno),
    )


class CorsRestringidoMiddleware:
    """CORS con lista blanca exacta: sin comodines y sin permisos parciales.

    Un origen que no está en la lista no recibe **ninguna** cabecera
    ``Access-Control-Allow-*`` (solo ``Vary: Origin`` para que las cachés no
    mezclen respuestas); el navegador, por tanto, no puede leer la respuesta.
    El *preflight* de un origen permitido responde con los métodos y cabeceras
    del contrato y una caché breve; el de un origen o cabecera no permitidos se
    rechaza sin permiso.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        origenes: tuple[str, ...],
        cabeceras: tuple[str, ...],
        metodos: tuple[str, ...],
        expuestas: tuple[str, ...],
        max_age: int,
    ) -> None:
        self.app = app
        self.origenes = frozenset(origenes)
        self.cabeceras = cabeceras
        self.cabeceras_permitidas = frozenset(nombre.lower() for nombre in cabeceras)
        self.metodos = tuple(metodo.upper() for metodo in metodos)
        self.expuestas = expuestas
        self.max_age = max_age

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        peticion = Headers(scope=scope)
        origen = peticion.get("origin")
        if origen is None:
            await self.app(scope, receive, send)
            return

        permitido = origen in self.origenes
        if (
            scope["method"].upper() == "OPTIONS"
            and "access-control-request-method" in peticion
        ):
            await self._preflight(send, peticion, origen, permitido)
            return

        async def enviar(mensaje: Message) -> None:
            if mensaje["type"] == "http.response.start":
                cabeceras = MutableHeaders(scope=mensaje)
                _agregar_vary(cabeceras, "Origin")
                if permitido:
                    cabeceras["Access-Control-Allow-Origin"] = origen
                    cabeceras["Access-Control-Allow-Credentials"] = "true"
                    cabeceras["Access-Control-Expose-Headers"] = ", ".join(
                        self.expuestas
                    )
            await send(mensaje)

        await self.app(scope, receive, enviar)

    async def _preflight(
        self,
        send: Send,
        peticion: Headers,
        origen: str,
        permitido: bool,
    ) -> None:
        """Responde el *preflight* sin ejecutar la ruta."""

        metodo = peticion.get("access-control-request-method", "").upper()
        pedidas = peticion.get("access-control-request-headers", "")
        nombres = {nombre.strip().lower() for nombre in pedidas.split(",") if nombre.strip()}
        if not permitido or metodo not in self.metodos or not nombres <= self.cabeceras_permitidas:
            await send(
                {
                    "type": "http.response.start",
                    "status": 400,
                    "headers": [
                        (b"vary", b"Origin"),
                        (b"content-type", b"text/plain; charset=utf-8"),
                        (b"content-length", b"14"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b"CORS rechazado"})
            return

        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (
                        b"vary",
                        b"Origin, Access-Control-Request-Method, Access-Control-Request-Headers",
                    ),
                    (b"access-control-allow-origin", origen.encode("latin-1")),
                    (b"access-control-allow-credentials", b"true"),
                    (
                        b"access-control-allow-methods",
                        ", ".join(self.metodos).encode("latin-1"),
                    ),
                    (
                        b"access-control-allow-headers",
                        ", ".join(self.cabeceras).encode("latin-1"),
                    ),
                    (b"access-control-max-age", str(self.max_age).encode("ascii")),
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", b"2"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"OK"})


def _agregar_vary(cabeceras: MutableHeaders, nombre: str) -> None:
    """Agrega un nombre a ``Vary`` sin duplicarlo ni pisar los existentes."""

    previos = [
        trozo.strip()
        for trozo in cabeceras.get("vary", "").split(",")
        if trozo.strip()
    ]
    if nombre.lower() not in {trozo.lower() for trozo in previos}:
        previos.append(nombre)
    cabeceras["Vary"] = ", ".join(previos)


class CabecerasSeguridadMiddleware:
    """Agrega las cabeceras de endurecimiento a toda respuesta HTTP."""

    def __init__(self, app: ASGIApp, cabeceras: tuple[tuple[str, str], ...]) -> None:
        self.app = app
        self.cabeceras = cabeceras

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def enviar(mensaje: Message) -> None:
            if mensaje["type"] == "http.response.start":
                existentes = list(mensaje.get("headers", ()))
                nombres = {nombre.lower() for nombre, _ in existentes}
                for nombre, valor in self.cabeceras:
                    if nombre.lower().encode("latin-1") in nombres:
                        continue
                    existentes.append(
                        (nombre.encode("latin-1"), valor.encode("latin-1"))
                    )
                mensaje = {**mensaje, "headers": existentes}
            await send(mensaje)

        await self.app(scope, receive, enviar)


def _detalle_rechazo() -> dict[str, Any]:
    """``detalle`` exacto del rechazo por cuerpo grande (§4.3)."""

    return {"campo": CAMPO_CUERPO, "motivo": MOTIVO_DEMASIADO_GRANDE}


class LimiteCuerpoMiddleware:
    """Rechaza cuerpos mayores que el tope antes de ejecutar la ruta.

    El cuerpo admitido se entrega completo a la ruta en un único mensaje
    ``http.request``; así el *middleware* puede contar el *streaming* sin que la
    ruta vea una petición incompleta. El consumo está acotado por el tope, que
    es configurable y por defecto pequeño (64 KiB).
    """

    def __init__(self, app: ASGIApp, maximo: int) -> None:
        self.app = app
        self.maximo = maximo

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declarado = _longitud_declarada(scope)
        if declarado is not None and declarado > self.maximo:
            await _rechazar(scope, receive, send)
            return

        cuerpo, excedido = await _leer_cuerpo(receive, self.maximo)
        if excedido:
            await _rechazar(scope, receive, send)
            return

        entregado = False

        async def recibir() -> Message:
            nonlocal entregado
            if entregado:
                return {"type": "http.request", "body": b"", "more_body": False}
            entregado = True
            return {"type": "http.request", "body": cuerpo, "more_body": False}

        await self.app(scope, recibir, send)


def _longitud_declarada(scope: Scope) -> int | None:
    """``Content-Length`` de la petición, si el cliente la declara y es válida."""

    for nombre, valor in scope.get("headers", ()):
        if nombre.lower() == b"content-length":
            try:
                return int(valor)
            except ValueError:
                return None
    return None


async def _leer_cuerpo(receive: Receive, maximo: int) -> tuple[bytes, bool]:
    """Lee el cuerpo hasta ``maximo`` bytes; ``excedido`` corta la lectura."""

    partes: list[bytes] = []
    total = 0
    while True:
        mensaje = await receive()
        if mensaje["type"] == "http.disconnect":
            return b"".join(partes), False
        if mensaje["type"] != "http.request":
            continue
        trozo = mensaje.get("body", b"")
        total += len(trozo)
        if total > maximo:
            return b"", True
        partes.append(trozo)
        if not mensaje.get("more_body", False):
            return b"".join(partes), False


async def _rechazar(scope: Scope, receive: Receive, send: Send) -> None:
    """Publica el ``400 PETICION_INVALIDA`` con el sobre único de §4.1."""

    peticion = Request(scope, receive)
    respuesta = respuesta_de_error(
        peticion, CodigoError.PETICION_INVALIDA, detalle=_detalle_rechazo()
    )
    await respuesta(scope, receive, send)


def instalar_http(
    app: FastAPI, *, configuracion: ConfiguracionHttp | None = None
) -> ConfiguracionHttp:
    """Instala el tope de cuerpo, CORS y las cabeceras de seguridad.

    Se llama **una sola vez** al construir la app y antes de servir. El orden de
    ``add_middleware`` importa: el último agregado es el más externo, así que
    las cabeceras de seguridad rodean todo, CORS responde el *preflight* antes
    del tope y la ruta nunca ve un cuerpo excedido.
    """

    resuelta = configuracion or configuracion_http()
    app.add_middleware(LimiteCuerpoMiddleware, maximo=resuelta.cuerpo_maximo_bytes)
    if resuelta.origenes:
        app.add_middleware(
            CorsRestringidoMiddleware,
            origenes=resuelta.origenes,
            cabeceras=CABECERAS_PERMITIDAS,
            metodos=METODOS_PERMITIDOS,
            expuestas=CABECERAS_EXPUESTAS,
            max_age=PREVUELO_MAX_AGE_SEGUNDOS,
        )
    app.add_middleware(CabecerasSeguridadMiddleware, cabeceras=resuelta.cabeceras)
    return resuelta
