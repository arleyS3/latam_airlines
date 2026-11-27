"""Error único (§4.3): catálogo, sobre de error y manejadores HTTP comunes.

Toda respuesta de error del servicio —ruta inexistente, validación fallida o
fallo inesperado— sale de aquí con la misma forma: el sobre de §4.1, un
``codigo`` del catálogo, su mensaje exacto y su estado HTTP, el mismo
``traza_id`` en ``error``, ``meta`` y ``X-Traza-Id``, y un ``detalle`` que solo
lleva datos del contrato.

``detalle`` nunca transporta ``exc.detail``, trazas de Python, SQL ni nombres de
tabla: la causa interna se queda en el proceso y el cliente recibe el
identificador de traza.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from types import NoneType
from typing import Any, Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as HTTPExceptionStarlette

from app.contrato.modelos import CodigoError, ErrorApi
from app.contrato.sobre import Origen, Sobre, crear_meta, traza_de_la_peticion

#: Mensaje exacto por código (§4.3). No se redacta uno nuevo en cada ruta.
MENSAJES: dict[CodigoError, str] = {
    CodigoError.PETICION_INVALIDA: (
        "La petición no cumple el contrato: revisa los campos indicados en detalle."
    ),
    CodigoError.NO_AUTENTICADO: "Falta el token de acceso o no es válido.",
    CodigoError.SIN_PERMISO: "Tu rol no permite esta operación sobre este recurso.",
    CodigoError.NO_ENCONTRADO: "No existe el recurso solicitado.",
    CodigoError.CONFLICTO_IDEMPOTENCIA: (
        "La clave de idempotencia ya se usó con otra carga."
    ),
    CodigoError.LIMITE_EXCEDIDO: "Se superó el límite de consultas. Reintenta más tarde.",
    CodigoError.DEPENDENCIA_NO_DISPONIBLE: (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
    CodigoError.ERROR_INTERNO: (
        "Ocurrió un error no esperado. Informa el identificador de traza."
    ),
}

#: Estado HTTP por código: uno y solo uno por código (§4.3).
ESTADO_HTTP: dict[CodigoError, int] = {
    CodigoError.PETICION_INVALIDA: 400,
    CodigoError.NO_AUTENTICADO: 401,
    CodigoError.SIN_PERMISO: 403,
    CodigoError.NO_ENCONTRADO: 404,
    CodigoError.CONFLICTO_IDEMPOTENCIA: 409,
    CodigoError.LIMITE_EXCEDIDO: 429,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE: 503,
    CodigoError.ERROR_INTERNO: 500,
}

#: Vuelta de estado HTTP a código, para los ``HTTPException`` del framework.
CODIGO_POR_ESTADO: dict[int, CodigoError] = {
    estado: codigo for codigo, estado in ESTADO_HTTP.items()
}

#: ``meta.recurso`` cuando la petición no corresponde a ningún recurso declarado.
RECURSO_DESCONOCIDO = "api.error"
#: Las respuestas de error no leen el almacén: no hay origen de datos ni corte.
ORIGEN_ERROR: Origen = "servicio"
VERSION_DATOS_ERROR = "no_aplica"

#: Sobre de error: ``datos`` solo admite ``null`` (§4.1).
SobreError = Sobre[NoneType]


def respuesta_de_error(
    request: Request, codigo: CodigoError, detalle: dict[str, Any]
) -> JSONResponse:
    """Sobre de error completo para la petición en curso."""

    traza_id = traza_de_la_peticion(request)
    sobre = SobreError(
        ok=False,
        datos=None,
        error=ErrorApi(
            codigo=codigo,
            mensaje=MENSAJES[codigo],
            detalle=detalle,
            traza_id=traza_id,
        ),
        meta=crear_meta(
            recurso=recurso_de_la_peticion(request),
            traza_id=traza_id,
            origen=ORIGEN_ERROR,
            version_datos=VERSION_DATOS_ERROR,
        ),
        avisos=[],
    )
    return JSONResponse(
        status_code=ESTADO_HTTP[codigo],
        content=sobre.model_dump(mode="json"),
        headers={"X-Traza-Id": traza_id},
    )


def recurso_de_la_peticion(request: Request) -> str:
    """``meta.recurso`` del recurso direccionado, en la forma ``<dominio>.<accion>``.

    Se resuelve con la **operación registrada** que atendió la petición, así que
    una validación fallida informa el recurso real y no un nombre inventado. No
    se adivina con ``request.url.path``: dos operaciones distintas pueden
    compartir la misma plantilla relativa (``/alertas/{alerta_id}``) bajo
    prefijos diferentes.

    Si la petición no coincide con ningún recurso declarado —una ruta
    inexistente, por ejemplo— se informa ``api.error``.
    """

    recursos: Mapping[str, str] = getattr(request.app.state, "recursos", {})
    ruta = request.scope.get("route")
    formato = getattr(ruta, "path_format", None)
    if isinstance(formato, str) and formato in recursos:
        return recursos[formato]
    publicado = _ruta_publicada(request.app, ruta)
    if publicado is not None and publicado in recursos:
        return recursos[publicado]
    return RECURSO_DESCONOCIDO


def _ruta_publicada(app: FastAPI, ruta: Any) -> str | None:
    """Ruta completa con la que se publicó ``ruta``, buscada por identidad.

    La búsqueda es por el objeto de la operación, no por el texto de la ruta
    pedida: eso mantiene exacta la coincidencia de las rutas con parámetros.
    """

    if ruta is None:
        return None
    for operacion, formato in _operaciones(getattr(app.router, "routes", ())):
        if operacion is ruta:
            return formato
    return None


def _operaciones(rutas: Sequence[Any], prefijo: str = "") -> Iterator[tuple[Any, str]]:
    """Operaciones declaradas con la ruta completa con la que se publican.

    En el runtime actual de FastAPI, ``include_router`` no copia las rutas: la
    app guarda un ramillete que conserva los objetos ``APIRoute`` originales,
    cuyo ``path_format`` es relativo al prefijo de inclusión. El ramillete sí
    conoce el contexto de inclusión, así que se recorre para recomponer la ruta
    publicada. Con versiones que sí copian la ruta, el ``path_format`` ya es la
    ruta publicada y esta misma función la devuelve tal cual.
    """

    for ruta in rutas:
        candidatos = getattr(ruta, "effective_candidates", None)
        if callable(candidatos):
            for candidato in candidatos():
                operacion = getattr(candidato, "original_route", None)
                formato = getattr(candidato, "path_format", None)
                if operacion is not None and isinstance(formato, str):
                    yield operacion, f"{prefijo}{formato}"
                else:
                    # Ramillete anidado: ya trae su contexto combinado.
                    yield from _operaciones([candidato], prefijo)
            continue
        formato = getattr(ruta, "path_format", None)
        if isinstance(formato, str):
            yield ruta, f"{prefijo}{formato}"
            continue
        # ``Mount``: sus rutas se publican bajo su propio camino.
        camino = getattr(ruta, "path", None)
        if isinstance(camino, str):
            anidado = f"{prefijo}{camino.rstrip('/')}"
            yield from _operaciones(getattr(ruta, "routes", ()), anidado)


def manejar_http(request: Request, exc: HTTPExceptionStarlette) -> JSONResponse:
    """``HTTPException`` del framework, traducida al catálogo único.

    El estado del catálogo manda: un 422 del framework no se publica como 422
    porque §4.3 fija un estado por código. El ``detail`` del framework se
    descarta para no filtrar internos; se informa la ruta pedida.
    """

    codigo = CODIGO_POR_ESTADO.get(exc.status_code)
    if codigo is None:
        codigo = (
            CodigoError.PETICION_INVALIDA
            if 400 <= exc.status_code < 500
            else CodigoError.ERROR_INTERNO
        )
    return respuesta_de_error(request, codigo, detalle={"ruta": request.url.path})


def manejar_validacion(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Validación de entrada fallida: ``400 PETICION_INVALIDA`` (§4.3).

    ``detalle.campos`` enumera campo, motivo y tipo de cada error; no se copia
    el valor recibido para no devolver datos del cliente en la respuesta.
    """

    campos = [
        {
            "campo": ".".join(str(parte) for parte in error.get("loc", ())),
            "motivo": str(error.get("msg", "")),
            "tipo": str(error.get("type", "")),
        }
        for error in exc.errors()
    ]
    return respuesta_de_error(
        request, CodigoError.PETICION_INVALIDA, detalle={"campos": campos}
    )


def manejar_inesperado(request: Request, _exc: Exception) -> JSONResponse:
    """Fallo no esperado: ``500 ERROR_INTERNO`` con ``detalle`` vacío (§4.3)."""

    return respuesta_de_error(request, CodigoError.ERROR_INTERNO, detalle={})


def respuestas_de_error(*codigos: CodigoError) -> dict[int | str, dict[str, Any]]:
    """Respuestas de error para declarar en el OpenAPI de una ruta (§4.4)."""

    return {
        ESTADO_HTTP[codigo]: {
            "model": SobreError,
            "description": f"{codigo.value}: {MENSAJES[codigo]}",
        }
        for codigo in codigos
    }


def registrar_manejadores(
    app: FastAPI, recursos: Mapping[str, str]
) -> None:
    """Registra los manejadores comunes y el mapa ``path_format`` → recurso.

    ``recursos`` es el mapa de rutas declaradas a su ``meta.recurso``; lo arma
    ``app/main.py`` al incluir los routers, para que el contrato no dependa del
    orden de importación de los módulos.
    """

    app.state.recursos = dict(recursos)
    app.add_exception_handler(HTTPExceptionStarlette, manejar_http)
    app.add_exception_handler(RequestValidationError, manejar_validacion)
    app.add_exception_handler(Exception, manejar_inesperado)
