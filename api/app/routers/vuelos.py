"""``GET /api/v1/vuelos/{vuelo_id}/perfil`` (T26 · S7).

Ruta de **solo lectura** que publica el perfil retrospectivo de un vuelo, tal
como lo materializó el lote K-Means (``api/ml/kmeans.py`` → CSV →
``api/ml/cargar_perfiles.py``), sin recalcular nada y sin exponer agregados del
lote.

Enchufa las piezas ya commiteadas en lugar de reimplementarlas:

- ``app.seguridad.dependencia.identidad_actual`` verifica el JWT y entrega la
  ``Identidad`` (``sub``, ``rol``, ``aeropuerto``) construida solo desde
  ``app_metadata`` (§8); la ruta declara el alias limitado
  ``IdentidadConLectura`` de ``app.seguridad.limites_http``, que autentica y
  **después** cobra el cubo compartido de lectura (240/min por usuario, §8): un
  ``401`` nunca consume cupo y esta lectura gasta el mismo cubo que las demás;
- ``app.db.vuelos.RepositorioVuelos`` llama, bajo el rol ``api_app``, a la única
  función acotada ``public.perfil_vuelo_de(text)`` de
  ``013_perfil_vuelo.sql``: ``security definer`` con guardas de canal y sin
  privilegios de tabla para el API;
- ``app.contrato.vuelos`` tipa el ``datos`` y ``app.contrato.cache`` publica
  ``ETag``/``304``.

Orden de la petición, que la suite verifica: **identidad, cupo y rol antes que
cualquier consulta y antes del validador**. Un llamador no autenticado recibe
``401`` sin consumir cupo; un ``pasajero`` recibe ``403`` **sin abrir conexión**
(la matriz de §8 le niega este recurso y la función acotada también le
devolvería ``NULL``: el privilegio no depende de una sola capa); nadie rechazado
recibe ``ETag`` ni ``304``.

Decisiones de esta unidad:

- **Es retrospectivo, no es un riesgo.** ``AGENT.md`` §6.1 mantiene K-Means
  separado del Centinela: el perfil describe una operación ya terminada, no
  predice nada y no alimenta la variante ``riesgo`` del detalle de alerta. La
  descripción publicada, el modelo tipado y el aviso
  ``PERFIL_RETROSPECTIVO`` del cuerpo lo dicen explícitamente, para que ningún
  consumidor lo lea como un puntaje.
- **Invisible es inexistente.** Un vuelo que no existe y un vuelo existente sin
  perfil cargado producen el mismo ``404 NO_ENCONTRADO`` con el mismo
  ``detalle``: la ruta no es un oráculo de existencia.
- **Solo el perfil de ese vuelo.** El ``datos`` lleva los siete campos del
  contrato de una fila; nunca el ``cluster`` interno, un centroide, el tamaño
  de otro grupo ni el perfil de otro vuelo.
- **``meta.corte_utc`` es ``null``.** El perfil no se calcula al corte de una
  consulta: el instante que informa es ``datos.calculado_en``, el del servidor
  cuando se cargó el lote (§4.2).
- **Migración ausente es despliegue.** Sin ``013_perfil_vuelo.sql`` el
  repositorio lo detecta por catálogo y la ruta responde
  ``503 DEPENDENCIA_NO_DISPONIBLE`` con el mensaje del catálogo y un ``detalle``
  que solo repite la ruta pedida: nunca el DSN, el rol ni nombres de tabla.

Fuera de esta unidad: el SQL, la autenticación y la carga del lote. ``import
app.main`` no arrastra ``psycopg``: el repositorio y el pool se importan dentro
del manejador.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Path, Request, Response

from app.contrato.cache import respuesta_condicional
from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.modelos import CodigoError
from app.contrato.sobre import (
    Aviso,
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)
from app.contrato.vuelos import PATRON_VUELO, PerfilVuelo
from app.db import pool
from app.seguridad.jwt import Identidad
from app.seguridad.limites_http import IdentidadConLectura

#: Ruta relativa; ``app/main.py`` la publica bajo el prefijo ``/api/v1``.
RUTA = "/vuelos/{vuelo_id}/perfil"
#: ``meta.recurso`` de la ruta (§4.2).
RECURSO = "vuelos.perfil"
#: ``meta.origen``: la respuesta sale del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2), igual que en el
#: resto de las rutas de lectura.
VERSION_DATOS = "semilla-2026-11-18"
#: Roles que leen el perfil retrospectivo (§8). ``pasajero`` no accede.
ROLES_QUE_LEEN: tuple[str, ...] = ("operador", "presentador")
#: Aviso que documenta en el propio cuerpo el alcance del recurso (§6.1).
AVISO_RETROSPECTIVO = Aviso(
    codigo="PERFIL_RETROSPECTIVO",
    nivel="info",
    mensaje=(
        "El perfil describe un vuelo ya operado: es análisis retrospectivo y no "
        "es un puntaje de riesgo."
    ),
)
#: Errores publicados por la ruta (§4.3).
ERRORES = (
    CodigoError.PETICION_INVALIDA,
    CodigoError.NO_AUTENTICADO,
    CodigoError.SIN_PERMISO,
    CodigoError.NO_ENCONTRADO,
    CodigoError.LIMITE_EXCEDIDO,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE,
    CodigoError.ERROR_INTERNO,
)

router = APIRouter(tags=["vuelos"])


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
    """§8: ``pasajero`` no lee el perfil; rechazo antes de la base."""

    if identidad.rol not in ROLES_QUE_LEEN:
        raise _rechazo(request, CodigoError.SIN_PERMISO, {"rol": identidad.rol})


def _consultar(request: Request, identidad: Identidad, vuelo_id: str) -> Any:
    """Perfil del repositorio; traduce sus fallos al catálogo de §4.3.

    El repositorio, el pool y el driver se importan aquí: así ``import
    app.main`` no arrastra ``psycopg`` y la salud se puede probar sin base.
    """

    from app.db import vuelos as repositorio

    try:
        return repositorio.RepositorioVuelos(
            pool.abrir_conexiones(request.app)
        ).perfil(vuelo_id, identidad)
    except repositorio.ErrorSinPerfil:
        # «No existe» y «sin perfil» comparten respuesta: no son distintos.
        raise _rechazo(
            request, CodigoError.NO_ENCONTRADO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRespuestaInesperada:
        raise _rechazo(request, CodigoError.ERROR_INTERNO, {}) from None
    except repositorio.ErrorConsulta:
        # Formato fuera de catálogo: el path ya lo valida FastAPI; esta es la
        # segunda capa del contrato (§4.3).
        raise _rechazo(
            request, CodigoError.PETICION_INVALIDA, {"campo": "vuelo_id"}
        ) from None
    except (repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        # Fallo de despliegue, no de la petición: nunca se publica como «no
        # encontrado» ni con datos de la conexión (§4.3, §8).
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.get(
    RUTA,
    summary="Perfil retrospectivo de un vuelo",
    description=(
        "Devuelve el perfil **retrospectivo** del vuelo que materializó el lote "
        "K-Means: el grupo asignado (`perfil`), la etiqueta corta de su "
        "centroide, la silueta del `k` elegido, el protocolo del lote, la "
        "identidad de la carga y el instante del servidor. Describe una "
        "operación ya terminada: **es retrospectivo y no es un puntaje de "
        "riesgo**, no predice nada y no alimenta la variante `riesgo` del "
        "detalle de alerta (`AGENT.md` §6.1). Exige token de Supabase Auth; el "
        "operador y el presentador leen, el pasajero no tiene acceso. Un vuelo "
        "inexistente y un vuelo sin perfil cargado responden el mismo 404, sin "
        "revelar existencia."
    ),
    response_model=Sobre[PerfilVuelo],
    responses=respuestas_de_error(*ERRORES),
)
def perfil_del_vuelo(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    vuelo_id: str = Path(
        ...,
        pattern=PATRON_VUELO,
        description="Identificador del vuelo, con formato `VUE-####`.",
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``PerfilVuelo`` o el error de §4.3."""

    try:
        _exigir_lectura(request, identidad)
        leido = _consultar(request, identidad, vuelo_id)
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=PerfilVuelo.model_validate(leido.como_dict()),
        recurso=RECURSO,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: el perfil no se calcula al corte de una consulta; el instante
        # que informa viaja en ``datos.calculado_en``.
        corte_utc=None,
        avisos=[AVISO_RETROSPECTIVO],
    )
    # Solo aquí, con la lectura ya autorizada, se publica el validador (§4.2, §8).
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)
