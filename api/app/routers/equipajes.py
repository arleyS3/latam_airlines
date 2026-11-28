"""``GET /api/v1/equipajes/{codigo}/estado`` (T11 · S3 · §5.1/§8).

Ruta de lectura que **enchufa** las piezas ya commiteadas en lugar de
reimplementarlas:

- ``app.seguridad.dependencia.identidad_actual`` verifica el JWT y entrega la
  ``Identidad`` (``sub``, ``rol``, ``aeropuerto``) construida solo desde
  ``app_metadata`` (§8); la ruta declara el alias limitado
  ``IdentidadConLectura`` de ``app.seguridad.limites_http``, que autentica y
  cobra el **cubo compartido de lectura** (240/min por usuario, §8): el cobro
  ocurre después de verificar la identidad y antes de tocar el almacén, así
  que el cubo es el mismo en las tres lecturas y un ``401`` no consume cupo;
- ``app.db.estado.RepositorioEstado`` lee y autoriza en Postgres, con una
  transacción por petición, la guarda de privilegio y el corte del servidor
  ``least(coalesce(corte_solicitado, now()), now())``;
- ``app.servicios.estado.proyectar_estado`` decide el payload (solo
  ``CONFIRMADO``, historial ≤ 20, ``ultimo_escaneo`` igual a su último
  elemento);
- ``app.contrato.sobre`` y ``app.contrato.cache`` publican el sobre único y el
  ``ETag``/``304``.

Orden de la petición, que la suite verifica: **identidad, cupo y alcance antes
que cualquier consulta y antes del validador**. Un llamador no autenticado
recibe ``401`` **sin consumir cupo**, y un ``pasajero`` sin alcance ``403`` y un
``operador``/``presentador`` ``404``; ninguno recibe ``ETag`` ni ``304``. Solo
después de una lectura autorizada se emite el validador y se responde ``304`` si
``If-None-Match`` coincide (§4.2, §9). Agotado el cubo, el rechazo es
``429 LIMITE_EXCEDIDO`` con ``Retry-After`` (§4.3, §8).

Decisiones de esta unidad:

- **Corte del query string (§5.1).** ``corte`` es ISO-8601 UTC. Sin ``corte``
  decide el servidor (``now()``). Un corte futuro, sin zona horaria o mal
  formado es ``400 PETICION_INVALIDA``: el cliente sabe que su corte no se
  aplicó. El recorte ``min(corte_solicitado, now())`` sigue en el repositorio
  como defensa en profundidad, con el reloj de la base.
- **Sin sonda de existencia.** El repositorio no distingue «no existe» de «no
  visible»; la ruta traduce ese único error según el rol: ``pasajero`` siempre
  ``403`` (mismo cuerpo para un código ajeno y para uno inexistente) y
  ``operador``/``presentador`` ``404``. Nunca se consulta con ``service_role``.
- **Alcance antes de consultar.** Un ``operador`` sin ``aeropuerto`` en
  ``app_metadata`` recibe ``403`` **antes** de abrir conexión: sin aeropuerto
  no tiene alcance territorial (§8) y no hay consulta que hacer.
- **Almacén no disponible.** Un DSN ausente, un pool que no abre o un error del
  motor se publican como ``503 DEPENDENCIA_NO_DISPONIBLE`` con el mensaje del
  catálogo y un ``detalle`` que solo repite la ruta pedida (§4.3): nunca el DSN,
  el usuario, el rol ni nombres de tabla.

Fuera de esta unidad: el SQL, la proyección, la verificación del token y el
cálculo del ``ETag``. ``import app.main`` no arrastra ``psycopg``: el
repositorio y el pool se importan dentro del manejador.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Path, Query, Request, Response

from app.contrato.cache import respuesta_condicional
from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.modelos import CodigoError, EstadoEquipaje
from app.contrato.sobre import (
    Aviso,
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)
from app.db import pool
from app.seguridad.jwt import Identidad
from app.seguridad.limites_http import IdentidadConLectura

#: Ruta relativa; ``app/main.py`` la publica bajo el prefijo ``/api/v1``.
RUTA = "/equipajes/{codigo}/estado"
#: ``meta.recurso`` de la ruta (§4.2).
RECURSO = "equipajes.estado"
#: ``meta.origen``: la respuesta sale del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2). El importador
#: (§7.2) no publica la versión en el almacén y esta unidad no la inventa por
#: petición: es la del corte de datos del piloto.
VERSION_DATOS = "semilla-2026-11-18"
#: Formato del path (§5.1).
PATRON_CODIGO = r"^BAG-(?:\d{6}|9\d{12})$"
#: Aviso fijo de la respuesta (§4.1): el sobre declara qué se está mostrando.
AVISOS: tuple[Aviso, ...] = (
    Aviso(
        codigo="SOLO_ESCANEOS_CONFIRMADOS",
        nivel="info",
        mensaje="Se muestran únicamente lecturas confirmadas hasta el corte.",
    ),
)

router = APIRouter(tags=["equipajes"])


class _Rechazo(Exception):
    """Rechazo ya publicado con el sobre de error de §4.3."""

    def __init__(self, respuesta: Any) -> None:
        super().__init__("rechazo de la ruta")
        self.respuesta = respuesta


def _detalle_ruta(request: Request) -> dict[str, Any]:
    """``detalle`` de un fallo del servicio: solo la ruta pedida (§4.3)."""

    return {"ruta": request.url.path}


def _rechazo(
    request: Request, codigo: CodigoError, detalle: dict[str, Any]
) -> _Rechazo:
    return _Rechazo(respuesta_de_error(request, codigo, detalle))


def _corte_solicitado(request: Request, corte: datetime | None) -> datetime | None:
    """``corte`` del query string validado según §5.1.

    Sin ``corte`` devuelve ``None`` y decide el servidor. Un corte sin zona, o
    posterior al reloj del proceso, se rechaza con ``PETICION_INVALIDA``: el
    repositorio conserva el recorte ``min(corte, now())`` como defensa, pero el
    cliente no recibe en silencio un corte distinto del que pidió.
    """

    if corte is None:
        return None
    if corte.tzinfo is None or corte.utcoffset() is None:
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {
                "campo": "corte",
                "motivo": (
                    "falta la zona horaria: el corte viaja en ISO-8601 UTC "
                    "con sufijo Z (§5.1)"
                ),
            },
        )
    normalizado = corte.astimezone(timezone.utc)
    if normalizado > datetime.now(timezone.utc):
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {
                "campo": "corte",
                "motivo": "el corte no puede ser futuro (§5.1)",
            },
        )
    return normalizado


def _exigir_alcance(request: Request, identidad: Identidad) -> None:
    """Rechaza al ``operador`` sin aeropuerto antes de tocar el almacén (§8)."""

    if identidad.rol == "operador" and identidad.aeropuerto is None:
        raise _rechazo(
            request,
            CodigoError.SIN_PERMISO,
            {"rol": identidad.rol},
        )


def _sin_visible(request: Request, identidad: Identidad) -> _Rechazo:
    """Traduce el único «no visible o inexistente» del repositorio (§5.1).

    El ``pasajero`` recibe siempre ``403`` —mismo cuerpo para un equipaje ajeno
    y para uno que no existe, sin revelar existencia—; ``operador`` y
    ``presentador`` reciben ``404``. El ``detalle`` no repite el código pedido.
    """

    detalle = {"rol": identidad.rol}
    if identidad.rol == "pasajero":
        return _rechazo(request, CodigoError.SIN_PERMISO, detalle)
    return _rechazo(request, CodigoError.NO_ENCONTRADO, detalle)


def _consultar(
    request: Request,
    codigo: str,
    identidad: Identidad,
    corte: datetime | None,
) -> Any:
    """``datos`` del repositorio; traduce sus fallos al catálogo de §4.3.

    El repositorio, el pool y el driver se importan aquí: así ``import
    app.main`` no arrastra ``psycopg`` y el healthcheck se puede probar sin base.
    """

    from app.db.estado import (
        ErrorConfiguracionRepositorio,
        ErrorNoVisible,
        RepositorioEstado,
    )

    try:
        repositorio = RepositorioEstado(pool.abrir_conexiones(request.app))
        return repositorio.estado(codigo, identidad, corte)
    except ErrorNoVisible:
        raise _sin_visible(request, identidad) from None
    except (ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        # Fallo de despliegue, no de la petición: nunca se publica como
        # «no encontrado» ni con datos de la conexión (§4.3, §8).
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.get(
    RUTA,
    summary="Estado de un equipaje al corte",
    description=(
        "Devuelve el estado del equipaje al corte efectivo "
        "`min(corte, now())`, con solo lecturas `CONFIRMADO` y un historial "
        "acotado a 20 eventos. Exige token de Supabase Auth y aplica el alcance "
        "del rol: el pasajero solo ve su equipaje (403 sin revelar existencia); "
        "operador y presentador leen según aeropuerto."
    ),
    response_model=Sobre[EstadoEquipaje],
    responses=respuestas_de_error(
        CodigoError.PETICION_INVALIDA,
        CodigoError.NO_AUTENTICADO,
        CodigoError.SIN_PERMISO,
        CodigoError.NO_ENCONTRADO,
        CodigoError.LIMITE_EXCEDIDO,
        CodigoError.DEPENDENCIA_NO_DISPONIBLE,
        CodigoError.ERROR_INTERNO,
    ),
)
def estado_del_equipaje(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    codigo: str = Path(
        ...,
        pattern=PATRON_CODIGO,
        description="Código del equipaje, con formato `BAG-######`.",
    ),
    corte: datetime | None = Query(
        default=None,
        description=(
            "Corte ISO-8601 UTC. Por defecto `now()`; nunca futuro ni sin zona."
        ),
    ),
) -> Any:
    """Sobre único con ``datos`` de ``EstadoEquipaje`` o el error de §4.3."""

    try:
        corte_solicitado = _corte_solicitado(request, corte)
        _exigir_alcance(request, identidad)
        salida = _consultar(request, codigo, identidad, corte_solicitado)
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=EstadoEquipaje.model_validate(salida.como_dict()),
        recurso=RECURSO,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        corte_utc=salida.corte_utc,
        avisos=list(AVISOS),
    )
    # Solo aquí, con la lectura ya autorizada, se publica el validador (§4.2, §8).
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)
