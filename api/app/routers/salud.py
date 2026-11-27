"""``GET /api/v1/salud``: healthcheck del servicio (``AGENT.md`` §3, §4).

El healthcheck de Railway (T01) se sirve desde el router de salud y publica el
sobre único con un ``response_model`` tipado (T10): ``Sobre[EstadoSalud]``.
No exige token, no abre base de datos y no depende de un corte temporal, así
que su ``meta`` es honesta al respecto:

- ``meta.recurso`` = ``salud.estado`` (``<dominio>.<accion>``, §4.2);
- ``meta.origen`` = ``servicio``, porque la respuesta no sale del almacén;
- ``meta.version_datos`` = ``no_aplica``, porque no hay datos versionados;
- ``meta.corte_utc`` = ``null``, porque la salud no depende de un corte.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.contrato import VERSION_API
from app.contrato.errores import respuestas_de_error
from app.contrato.modelos import CodigoError, EstadoSalud
from app.contrato.sobre import Origen, Sobre, sobre_de_exito, traza_de_la_peticion

#: Ruta relativa; ``app/main.py`` la publica bajo el prefijo ``/api/v1``.
RUTA = "/salud"
#: ``meta.recurso`` del healthcheck (§4.2).
RECURSO = "salud.estado"
ORIGEN: Origen = "servicio"
VERSION_DATOS = "no_aplica"

router = APIRouter(tags=["salud"])


@router.get(
    RUTA,
    summary="Verifica que el servicio responde",
    description=(
        "Healthcheck sin token: informa que el proceso responde y la versión "
        "publicada. No lee el almacén ni aplica corte temporal."
    ),
    response_model=Sobre[EstadoSalud],
    responses=respuestas_de_error(
        CodigoError.PETICION_INVALIDA, CodigoError.ERROR_INTERNO
    ),
)
def salud(request: Request, respuesta: Response) -> Sobre[EstadoSalud]:
    """Devuelve el sobre único con ``datos.estado = "ok"``."""

    traza_id = traza_de_la_peticion(request)
    respuesta.headers["X-Traza-Id"] = traza_id
    return sobre_de_exito(
        datos=EstadoSalud(estado="ok", version=VERSION_API),
        recurso=RECURSO,
        traza_id=traza_id,
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
    )
