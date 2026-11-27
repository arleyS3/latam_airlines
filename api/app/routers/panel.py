"""``GET /api/v1/panel/decisiones`` (T3 · S1).

Ruta de **solo lectura** que publica el agregado de las decisiones humanas de
alerta que ``app.servicios.panel`` ya calculaba sin consumidor: cuántas alertas
se confirmaron, rechazaron o escalaron, cuántas por regla, la tasa de
confirmación, el tiempo hasta la decisión y cuántas siguen pendientes (§5.6).
No recalcula nada y no publica ni una fila.

Enchufa las piezas ya commiteadas en lugar de reimplementarlas:

- ``app.seguridad.dependencia.identidad_actual`` verifica el JWT y entrega la
  ``Identidad`` (``sub``, ``rol``, ``aeropuerto``) construida solo desde
  ``app_metadata`` (§8); la ruta declara el alias limitado
  ``IdentidadConLectura`` de ``app.seguridad.limites_http``, que autentica y
  **después** cobra el cubo compartido de lectura (240/min por usuario, §8): un
  ``401`` nunca consume cupo y esta lectura gasta el mismo cubo que las demás;
- ``app.db.panel.RepositorioPanel`` lee, bajo el rol ``api_app``, las decisiones
  que la RLS de ``011_decision_alerta.sql`` deja ver a la identidad —``operador``
  en su aeropuerto, ``presentador`` en ambos— con la guarda de privilegio y una
  transacción por petición de ``app.db.rampa``/``app.db.decision``;
- ``app.servicios.panel.resumen_decisiones`` agrega esas filas ya autorizadas y
  ``app.contrato.panel.PanelDecisiones`` cierra la forma del ``datos``;
- ``app.contrato.cache`` publica ``ETag``/``304``.

Orden de la petición, que la suite verifica: **identidad, cupo y rol antes que
cualquier consulta**. Un llamador no autenticado recibe ``401`` sin consumir
cupo; un ``pasajero`` y un ``operador`` sin aeropuerto reciben ``403`` **sin
abrir conexión**; nadie rechazado recibe ``ETag`` ni ``304``.

Decisiones de esta unidad:

- **Sin decisiones es ``200`` en cero, nunca ``404``.** Una tabla vacía —o una
  instalación sin ``011_decision_alerta.sql``— no es un recurso inexistente: la
  ruta publica ``total: 0``, las tres claves de ``por_decision`` en cero,
  ``por_regla: {}`` y las tres tasas en ``null``. El panel se lee igual el
  primer día que el día ciento.
- **Agregados, no filas.** El ``datos`` no lleva ``alerta_id``,
  ``equipaje_id`` ni ``vuelo_id``, ni el ``motivo`` libre del operador, ni el
  puntaje de un caso. ``por_regla`` agrega por ``alerta.tipo_alerta`` (catálogo
  cerrado) y **nunca** por ``origen_alerta``, que es texto libre del CSV: un
  valor fuera del catálogo rompe el contrato y la ruta falla cerrada.
- **El alcance se publica en ``datos.aeropuerto``.** Para el ``operador`` es su
  aeropuerto —el mismo que aplican los claims y la RLS, y que además se usa como
  filtro del agregado—; para el ``presentador`` es ``null``, porque su lectura
  no está acotada y no se inventa un alcance que no existe.
- **Un reloj imposible no se promedia.** Si una decisión es anterior a su alerta
  (una alerta del simulador con marca futura, por ejemplo), el servicio levanta
  su error tipado y la ruta responde ``500 ERROR_INTERNO`` saneado en vez de
  publicar un tiempo negativo.
- **Migración ausente es estado vacío; almacén caído es ``503``.** Sin
  ``DATABASE_URL``, con un pool que no abre o con un fallo del motor, la ruta
  responde ``DEPENDENCIA_NO_DISPONIBLE`` con el mensaje del catálogo y un
  ``detalle`` que solo repite la ruta pedida: nunca el DSN, el rol ni nombres de
  tabla.

Fuera de esta unidad: el SQL, la autenticación, el sobre, los códigos HTTP, el
``ETag`` y el agregado mismo (``app.servicios.panel``). ``import app.main`` no
arrastra ``psycopg``: el repositorio y el pool se importan dentro del manejador.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import ValidationError

from app.contrato.cache import respuesta_condicional
from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.modelos import CodigoError
from app.contrato.panel import PanelDecisiones
from app.contrato.sobre import (
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)
from app.db import pool
from app.seguridad.jwt import Identidad
from app.seguridad.limites_http import IdentidadConLectura

#: Ruta relativa; ``app/main.py`` la publica bajo el prefijo ``/api/v1``.
RUTA = "/panel/decisiones"
#: ``meta.recurso`` de la ruta (§4.2).
RECURSO = "panel.decisiones"
#: ``meta.origen``: la respuesta sale del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2), igual que en el
#: resto de las rutas de lectura.
VERSION_DATOS = "semilla-2026-11-18"
#: Roles que leen la auditoría de decisiones (§8). ``pasajero`` no accede.
ROLES_QUE_LEEN: tuple[str, ...] = ("operador", "presentador")
#: Errores publicados por la ruta (§4.3). Sin ``NO_ENCONTRADO``: un agregado sin
#: filas es un ``200`` en cero, no un recurso inexistente.
ERRORES = (
    CodigoError.NO_AUTENTICADO,
    CodigoError.SIN_PERMISO,
    CodigoError.LIMITE_EXCEDIDO,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE,
    CodigoError.ERROR_INTERNO,
)

router = APIRouter(tags=["panel"])


class _Rechazo(Exception):
    """Rechazo ya publicado con el sobre de error de §4.3."""

    def __init__(self, respuesta: Any) -> None:
        super().__init__("rechazo de la ruta")
        self.respuesta = respuesta


def _rechazo(
    request: Request, codigo: CodigoError, detalle: dict[str, Any]
) -> _Rechazo:
    return _Rechazo(respuesta_de_error(request, codigo, detalle))


def _detalle_ruta(request: Request) -> dict[str, Any]:
    """``detalle`` de un fallo del servicio: solo la ruta pedida (§4.3)."""

    return {"ruta": request.url.path}


def _exigir_lectura(request: Request, identidad: Identidad) -> None:
    """§8: ni el ``pasajero`` ni un ``operador`` sin aeropuerto leen el panel.

    Los dos rechazos ocurren **antes** de abrir la conexión, así que no sondean
    el almacén ni revelan si hay decisiones guardadas.
    """

    if identidad.rol not in ROLES_QUE_LEEN:
        raise _rechazo(request, CodigoError.SIN_PERMISO, {"rol": identidad.rol})
    if identidad.rol == "operador" and identidad.aeropuerto is None:
        raise _rechazo(request, CodigoError.SIN_PERMISO, {"rol": identidad.rol})


def _consultar(request: Request, identidad: Identidad) -> PanelDecisiones:
    """Agregado del repositorio y del servicio; fallos traducidos a §4.3.

    El repositorio, el servicio, el pool y el driver se importan aquí: así
    ``import app.main`` no arrastra ``psycopg`` y la salud se puede probar sin
    base.
    """

    from app.db import panel as repositorio
    from app.db import rampa as rampa_repositorio
    from app.servicios import panel as servicio

    # El operador está acotado a su aeropuerto: se usa como filtro del agregado
    # además de como claims de la transacción y alcance de la RLS (§8).
    alcance = identidad.aeropuerto if identidad.rol == "operador" else None
    try:
        registros = repositorio.RepositorioPanel(
            pool.abrir_conexiones(request.app)
        ).registros(identidad)
        resumen = servicio.resumen_decisiones(registros, aeropuerto=alcance)
        return PanelDecisiones.model_validate(resumen.como_dict())
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except (servicio.ErrorPanel, ValidationError):
        # Fila incoherente o forma fuera del contrato: fallo interno saneado,
        # nunca un agregado a medias ni el detalle de lo que falló.
        raise _rechazo(request, CodigoError.ERROR_INTERNO, {}) from None
    except (rampa_repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        # Fallo de despliegue, no de la petición: nunca se publica como «no
        # encontrado» ni con datos de la conexión (§4.3, §8).
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.get(
    RUTA,
    summary="Agregado de decisiones humanas de las alertas de rampa",
    description=(
        "Devuelve el agregado de las decisiones humanas registradas sobre las "
        "alertas visibles para la identidad: cuántas se confirmaron, rechazaron "
        "o escalaron (`por_decision`, siempre con las tres claves), cuántas por "
        "regla de la alerta (`por_regla`, catálogo cerrado), la tasa de "
        "confirmación, los minutos medios y el percentil 90 hasta la decisión, "
        "y cuántas siguen pendientes. No publica datos por fila: ni "
        "identificadores de alerta, equipaje o vuelo, ni el motivo libre del "
        "operador, ni puntajes. Exige token de Supabase Auth; el operador lee su "
        "aeropuerto, el presentador los dos y el pasajero no tiene acceso. Sin "
        "decisiones registradas responde 200 con conteos en cero y tasas nulas."
    ),
    response_model=Sobre[PanelDecisiones],
    responses=respuestas_de_error(*ERRORES),
)
def decisiones_del_panel(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
) -> Any:
    """Sobre único con el ``datos`` de ``PanelDecisiones`` o el error de §4.3."""

    try:
        _exigir_lectura(request, identidad)
        datos = _consultar(request, identidad)
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=datos,
        recurso=RECURSO,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: el agregado no se acota a un corte temporal consultable; el
        # filtro aplicado viaja en ``datos.desde_utc`` (hoy siempre nulo).
        corte_utc=None,
        avisos=[],
    )
    # Solo aquí, con la lectura ya autorizada, se publica el validador (§4.2, §8).
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)
