"""Respuesta condicional de ``GET``: ``ETag`` débil y ``304`` sin cuerpo (§4.2, §9).

``AGENT.md`` §4.2 fija la regla de caché del contrato único («``GET`` devuelve
``ETag``; ``If-None-Match`` igual ⇒ ``304`` sin cuerpo») y §9 la usa para el
polling («``If-None-Match`` con el último ``ETag``; ``304`` no re-renderiza»).
Este módulo es el único lugar donde se calcula ese validador, para que todas
las rutas de lectura respondan igual y ninguna invente su propio ``ETag``.

Decisiones que no se pueden cambiar sin cambiar el contrato:

- **Validador débil** (``W/"…"``). Dos respuestas con el mismo contenido
  visible no son idénticas byte a byte: ``meta.traza_id`` y
  ``meta.generado_en`` cambian en cada petición (§4.2). Por eso la
  representación valida la ``meta`` completa **salvo** esos dos campos
  volátiles —es decir ``api``, ``recurso``, ``corte_utc``, ``origen`` y
  ``version_datos``— junto con ``datos`` y ``avisos``, y el validador se
  publica como débil, que es exactamente lo que RFC 9110 pide para contenido
  equivalente. Si cambia la versión de los datos importados o su origen, lo
  visible puede ser otro: el validador cambia también.
- **Caché privada.** El cuerpo depende de quién consulta (§8: alcance por rol
  y por aeropuerto), así que ninguna caché compartida puede guardarlo:
  ``Cache-Control: private, no-cache``. ``no-cache`` mantiene la revalidación
  por ``If-None-Match``, que es el ciclo de polling de §9; ``no-store`` la
  anularía.
- **``Vary: Authorization`` combinado, no impuesto.** La cabecera se **añade**
  al valor que la ruta ya haya puesto (una dependencia de compresión puede
  declarar ``Accept-Encoding``), sin duplicar la credencial aunque cambie la
  caja, y un ``*`` previo se respeta tal cual porque ya invalida toda caché.
  También en el ``304``: la entrada de caché se indexa por la credencial, y la
  respuesta de un rol nunca se reutiliza para otro.
- **Solo llamadores ya autorizados.** El ayudante no autentica: recibe la
  decisión ya tomada por la guarda de la ruta y **falla cerrado** si falta. Sin
  ``autorizado=True`` explícito, sin cabecera ``Authorization`` o fuera de un
  ``GET`` levanta ``ValueError`` en vez de responder; así ninguna ruta puede
  publicar un ``304`` a quien no está autorizado ni hay un atajo de
  autenticación escondido aquí. Un sobre de error tampoco es condicional: los
  errores de §4.3 no se cachean.

El ``304`` no lleva cuerpo pero conserva ``ETag``, ``Vary``, ``Cache-Control`` y
``X-Traza-Id``: el cliente sigue con el validador que ya tenía y la traza
permite correlacionar la revalidación en los logs (§4.2, §8).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, TypeVar

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder

from app.contrato.sobre import Sobre, traza_de_la_peticion

T = TypeVar("T")

#: Nombre de la cabecera del validador (§4.2).
CABECERA_ETAG = "ETag"
#: Nombre de la cabecera que condiciona la petición (§4.2, §9).
CABECERA_CONDICIONAL = "If-None-Match"
#: ``Vary``: la respuesta cambia según la credencial del llamador (§8).
CABECERA_VARY = "Vary"
#: Política de caché; también viaja en el ``304``.
CABECERA_CACHE = "Cache-Control"
#: La traza de la petición, presente también cuando no hay cuerpo (§4.2).
CABECERA_TRAZA = "X-Traza-Id"

#: Valor de ``Vary``: una sola credencial, nunca una caché compartida (§8).
VARY = "Authorization"
#: Caché privada con revalidación obligatoria: no hay caché compartida posible.
POLITICA_CACHE = "private, no-cache"
#: Marca de validador débil (RFC 9110): el cuerpo es equivalente, no idéntico.
PREFIJO_DEBIL = 'W/"'
#: Estado de «sin cambios»: sin cuerpo por definición (§4.2, §9).
ESTADO_SIN_CAMBIOS = 304
#: Miembros del sobre que cambian en cada petición y no son contenido (§4.2).
#: Solo estos dos quedan fuera de la representación validada.
CAMPOS_VOLATILES = ("traza_id", "generado_en")


def representacion(sobre: Sobre[Any]) -> dict[str, Any]:
    """Lo visible del sobre: la ``meta`` semántica, ``datos`` y ``avisos``.

    Entra la ``meta`` completa —``api``, ``recurso``, ``corte_utc`` (el corte
    efectivo aplicado), ``origen`` y ``version_datos``— para que cualquier
    cambio semántico de la respuesta invalide el validador, incluida una
    reimportación que cambie la versión de los datos.

    Quedan fuera ``meta.traza_id`` y ``meta.generado_en``, los dos únicos
    campos volátiles por petición: si entraran, ningún ``If-None-Match``
    coincidiría nunca y el polling de §9 no ahorraría nada.
    """

    meta = {
        clave: valor
        for clave, valor in sobre.meta.model_dump(mode="json").items()
        if clave not in CAMPOS_VOLATILES
    }
    return jsonable_encoder(
        {
            "meta": meta,
            "datos": sobre.datos,
            "avisos": list(sobre.avisos),
        }
    )


def cuerpo_canonico(sobre: Sobre[Any]) -> str:
    """Representación canónica: JSON con claves ordenadas y sin espacios.

    El orden de claves y la separación se fijan aquí para que el mismo
    contenido dé siempre el mismo texto, en cualquier proceso y en cualquier
    máquina; sin eso el validador cambiaría entre réplicas del servicio.
    """

    return json.dumps(
        representacion(sobre),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def etag_de(sobre: Sobre[Any]) -> str:
    """Validador débil del sobre: ``W/"<sha256 de la representación>"``."""

    resumen = hashlib.sha256(cuerpo_canonico(sobre).encode("utf-8")).hexdigest()
    return f"{PREFIJO_DEBIL}{resumen}\""


def _opaco(etiqueta: str) -> str:
    """Etiqueta sin la marca de debilidad: la comparación de §4.2 es débil."""

    return etiqueta[2:].strip() if etiqueta.startswith("W/") else etiqueta


def _etiquetas(if_none_match: str) -> set[str]:
    """Etiquetas de un ``If-None-Match``; admite listas y ``*`` (RFC 9110)."""

    return {
        _opaco(parte.strip())
        for parte in if_none_match.split(",")
        if _opaco(parte.strip())
    }


def coincide(if_none_match: str, etag: str) -> bool:
    """¿El cliente ya tiene la representación actual?

    ``*`` coincide con cualquier representación existente y la comparación es
    débil en ambos sentidos: un cliente que manda la etiqueta sin ``W/``
    también tiene el contenido equivalente.
    """

    etiquetas = _etiquetas(if_none_match)
    if "*" in etiquetas:
        return True
    return _opaco(etag) in etiquetas


def combinar_vary(existente: str | None) -> str:
    """Combina ``Vary: Authorization`` con el valor que la ruta ya declaró.

    Conserva los tokens de ``existente`` en su orden y su caja, agrega
    ``Authorization`` solo si no está ya (comparación sin distinguir
    mayúsculas) y deja ``*`` intacto: ese valor ya excluye cualquier caché, así
    que ampliarlo con la credencial no aporta y describe mal la respuesta.
    """

    tokens: list[str] = []
    for parte in (existente or "").split(","):
        token = parte.strip()
        if not token:
            continue
        if token == "*":
            return "*"
        if token.casefold() not in {registrado.casefold() for registrado in tokens}:
            tokens.append(token)
    if VARY.casefold() not in {registrado.casefold() for registrado in tokens}:
        tokens.append(VARY)
    return ", ".join(tokens)


def respuesta_condicional(
    request: Request,
    respuesta: Response,
    *,
    sobre: Sobre[T],
    autorizado: bool,
) -> Sobre[T] | Response:
    """Responde ``304`` sin cuerpo si el validador coincide; si no, el sobre.

    Uso desde una ruta de lectura, siempre **después** de su guarda::

        sobre = sobre_de_exito(...)
        return respuesta_condicional(
            request, respuesta, sobre=sobre, autorizado=True
        )

    ``autorizado`` es la decisión de la guarda de la ruta, no un valor que este
    módulo deduzca. El ayudante falla cerrado (``ValueError``) fuera de ``GET``,
    si la ruta no declara la autorización, si la petición no trae cabecera
    ``Authorization`` o si el sobre es de error; en todos esos casos no publica
    ``ETag`` ni ``304``. La traza se toma de la petición, así que el ``304``
    informa el mismo ``X-Traza-Id`` que el resto del contrato (§4.2).
    """

    if request.method != "GET":
        raise ValueError(
            "respuesta_condicional solo atiende GET: "
            f"la petición llegó como {request.method} (AGENT.md §4.2)"
        )
    if not autorizado:
        raise ValueError(
            "respuesta_condicional exige la autorización de la guarda de la ruta: "
            "no hay respuesta condicional para un llamador no autorizado (AGENT.md §8)"
        )
    if not request.headers.get("authorization", "").strip():
        raise ValueError(
            "respuesta_condicional exige la credencial de la petición: "
            "sin Authorization no hay 304 (AGENT.md §8)"
        )
    if not sobre.ok:
        raise ValueError(
            "respuesta_condicional exige un sobre de éxito: "
            "los errores de AGENT.md §4.3 no se cachean"
        )

    etag = etag_de(sobre)
    cabeceras = {
        CABECERA_ETAG: etag,
        CABECERA_VARY: combinar_vary(respuesta.headers.get(CABECERA_VARY)),
        CABECERA_CACHE: POLITICA_CACHE,
        CABECERA_TRAZA: traza_de_la_peticion(request),
    }

    condicional = request.headers.get(CABECERA_CONDICIONAL)
    if condicional is not None and coincide(condicional, etag):
        return Response(status_code=ESTADO_SIN_CAMBIOS, headers=cabeceras)

    for nombre, valor in cabeceras.items():
        respuesta.headers[nombre] = valor
    return sobre
