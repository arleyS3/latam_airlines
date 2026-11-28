"""Alertas de rampa: ``GET /api/v1/rampa/alertas`` y ``/alertas/{id}`` (S3·S5·S7).

Las dos rutas de ``AGENT.md`` §5.3/§5.4 **enchufan** las piezas ya commiteadas
en lugar de reimplementarlas:

- ``app.seguridad.dependencia.identidad_actual`` verifica el JWT y entrega la
  ``Identidad`` (``sub``, ``rol``, ``aeropuerto``) construida solo desde
  ``app_metadata`` (§8); las dos rutas declaran el alias limitado
  ``IdentidadConLectura`` de ``app.seguridad.limites_http``, que autentica y
  cobra el **cubo compartido de lectura** (240/min por usuario, §8): listado y
  detalle gastan el mismo cupo que el estado de equipaje y el ``401`` nunca
  consume;
- ``app.db.rampa.RepositorioRampa`` lee Postgres bajo el rol ``api_app`` con la
  guarda de privilegio, una transacción por petición y RLS (§8), y aplica el
  alcance territorial del operador y la paginación keyset; en el detalle llama,
  dentro de esa misma transacción y solo con la alerta ya autorizada, al lector
  acotado de riesgo de ``007_publicacion_riesgo.sql`` (§5.4, ``T16``);
- ``app.servicios.paginacion_rampa`` decide orden, recorte y ``siguiente_cursor``
  (§4.2, §5.3) y ``app.servicios.rampa.componer_detalle`` compone ``ruta``
  (Centinela A*, §6.1), ``riesgo`` y avisos del detalle;
- ``app.contrato.rampa`` tipa el ``datos`` de cada ruta (listado y detalle son
  modelos independientes) y ``app.contrato.cache`` publica ``ETag``/``304``.
- ``POST``/``GET /rampa/alertas/{alerta_id}/decision`` (``T20``) son la decisión
  humana de la alerta: ``app.db.decision.RepositorioDecision`` llama a la única
  función de escritura de ``011_decision_alerta.sql`` y lee la auditoría; el
  ``POST`` exige ``Idempotency-Key`` (``app.contrato.simulacion.clave_v4``) y no
  publica validador, y el ``GET`` revalida con ``ETag``/``304``. El detalle de la
  alerta consulta la decisión para informar que ya hay confirmación sin agregar
  claves al contrato.
- ``GET /rampa/ruta`` (``S12``, ``§6.1``) es el what-if de cierre de tramos:
  valida el formato y el tope de cierres, carga el grafo del aeropuerto del nodo
  de origen con ``app.db.rampa`` y **delega** el cálculo en
  ``app.servicios.cierre.evaluar_cierre`` (el mismo A* del Centinela). No
  persiste nada y publica ``rampa.ruta`` con ``ETag``/``304`` y el cubo
  compartido de lectura.

Orden de la petición, que la suite verifica: **identidad, cupo y alcance antes
que cualquier consulta y antes del validador**. Un llamador no autenticado
recibe ``401`` **sin consumir cupo**; un ``pasajero``, un ``operador`` sin
aeropuerto y un ``operador`` que pide un ``airport`` ajeno reciben ``403`` **sin
abrir conexión**; nadie rechazado recibe ``ETag`` ni ``304``. Solo tras una
lectura autorizada se emite el validador. Agotado el cubo compartido, el
rechazo es ``429 LIMITE_EXCEDIDO`` con ``Retry-After`` (§4.3, §8).

Decisiones de esta unidad:

- **Dos rutas, un solo contrato.** Ambas comparten el sobre de §4.1, el catálogo
  de error de §4.3 y el vocabulario de §2; ``meta.recurso`` es
  ``rampa.alertas``/``rampa.alerta`` (§4.2) y ``meta.corte_utc`` es ``null`` en
  el listado y ``fecha_alerta_utc`` en el detalle, que es el corte de la alerta.
- **Alcance explícito.** ``airport`` está en el catálogo (``SCL``/``LIM``): un
  valor fuera del vocabulario es ``400 PETICION_INVALIDA`` y un aeropuerto del
  catálogo que no es el del operador es ``403 SIN_PERMISO``, ambos antes de la
  base. Sin ``airport`` el operador lee su aeropuerto y el presentador ambos.
- **Invisible es inexistente.** El repositorio no distingue una alerta de otro
  aeropuerto de una ``alerta_id`` inexistente: las dos producen el mismo
  ``404 NO_ENCONTRADO`` con el mismo ``detalle``, sin sonda privilegiada ni
  ``service_role`` (decisión de privacidad de esta ruta).
- **``presentador`` sin ``riesgo``.** La matriz de §8 le entrega el detalle sin
  ``riesgo``: la ruta construye ``AlertaDetalle`` sin ese campo y publica
  ``response_model_exclude_unset``, así que el cuerpo omite la clave en vez de
  enviarla en ``null``. El repositorio ni siquiera invoca el lector de puntaje
  para ese rol. El ``operador`` siempre recibe la clave.
- **``operador`` con la variante resuelta por el lector.** ``riesgo`` se publica
  tal como lo resolvió ``app.db.rampa``: la variante ``disponible: true`` de
  §5.4 cuando ``007`` está instalada y la función acotada devuelve el par
  evidenciado, o la variante genérica ``disponible: false`` con su ``motivo``
  cuando no hay evidencia, cuando la migración opcional falta o cuando la forma
  leída no es la del contrato. La causa de la degradación es interna y no viaja
  en el cuerpo; tampoco ``observado_en``, ``disponible_desde`` ni
  ``txid_insercion``.
- **Almacén no disponible.** Un DSN ausente, un pool que no abre o un fallo del
  motor se publican como ``503 DEPENDENCIA_NO_DISPONIBLE`` con el mensaje del
  catálogo y un ``detalle`` que solo repite la ruta pedida (§4.3): nunca el DSN,
  el usuario, el rol ni nombres de tabla.

Fuera de esta unidad: el SQL, la paginación, la composición del detalle, la
verificación del token y el cálculo del ``ETag``. ``import app.main`` no
arrastra ``psycopg``: el repositorio y el pool se importan dentro del manejador.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Body, Header, Path, Query, Request, Response

from app.contrato.cache import respuesta_condicional
from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.idempotencia import (
    CABECERA,
    MOTIVO_CUERPO_DISTINTO,
    RechazoDeIdempotencia,
    respuesta_de_rechazo,
)
from app.contrato.modelos import CodigoError
from app.contrato.rampa import (
    Aeropuerto,
    AlertaDetalle,
    AlertaResumen,
    DecisionEjecutada,
    DecisionRegistrada,
    EstadoAlerta,
    EvaluacionRuta,
    PrioridadAlerta,
    SolicitudDecision,
)
from app.contrato.simulacion import clave_v4
from app.contrato.sobre import (
    Aviso,
    Lista,
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)
from app.db import pool
from app.seguridad.jwt import Identidad
from app.seguridad.limites_http import IdentidadConLectura
from app.servicios.centinela import NodoDesconocido
from app.servicios.cierre import (
    AristaDesconocida,
    CierreEntreAeropuertos,
    CierreInvalido,
    EvaluacionCierre,
)
from app.servicios.paginacion_rampa import (
    LIMITE_MAXIMO,
    LIMITE_MINIMO,
    LIMITE_POR_DEFECTO,
    ErrorPaginacion,
)
from app.servicios.riesgo import RiesgoDisponible

#: Rutas relativas; ``app/main.py`` las publica bajo el prefijo ``/api/v1``.
RUTA_LISTA = "/rampa/alertas"
RUTA_DETALLE = "/rampa/alertas/{alerta_id}"
RUTA_DECISION = "/rampa/alertas/{alerta_id}/decision"
#: What-if de cierre de tramos sobre el grafo del Centinela (S12, §6.1).
RUTA_RUTA = "/rampa/ruta"
#: ``meta.recurso`` de cada ruta (§4.2). El ``POST`` y el ``GET`` de la decisión
#: publican el mismo recurso: es el mismo registro, escrito o leído.
RECURSO_LISTA = "rampa.alertas"
RECURSO_DETALLE = "rampa.alerta"
RECURSO_DECISION = "rampa.decision"
#: El what-if informa; no persiste ni decide (§6.1, S12).
RECURSO_RUTA = "rampa.ruta"
#: ``meta.origen``: las dos respuestas salen del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2). Igual que en
#: ``app/routers/equipajes.py``: el importador (§7.2) no la publica en el
#: almacén y esta unidad no la inventa por petición.
VERSION_DATOS = "semilla-2026-11-18"
#: Formato del path del detalle y de la decisión (§4.2, §5.4).
PATRON_ALERTA = r"^ALT-(?:\d{5}|9\d{12})$"
#: Formato del identificador de nodo del grafo (``SCL01``…``LIM07``, §6.1).
PATRON_NODO = r"^[A-Z]{3}\d{2}$"
#: Un cierre es un arco **dirigido** ``NODO_A>NODO_B`` (§6.1).
PATRON_CIERRE = re.compile(r"^[A-Z]{3}\d{2}>[A-Z]{3}\d{2}$")
#: Tope de cierres por consulta: más es ``PETICION_INVALIDA`` antes del grafo.
CIERRES_MAXIMOS = 8
#: Motivos publicados en ``error.detalle`` para los rechazos del what-if.
MOTIVO_FORMATO_INVALIDO = "formato_invalido"
MOTIVO_DEMASIADOS_CIERRES = "demasiados_cierres"
MOTIVO_ARCO_DESCONOCIDO = "arco_desconocido"
MOTIVO_CIERRE_ENTRE_AEROPUERTOS = "cierre_entre_aeropuertos"
MOTIVO_CIERRE_INVALIDO = "cierre_invalido"
#: Motivo del ``409`` cuando la alerta ya tiene una decisión registrada.
#: El catálogo de §4.3 solo tiene un ``409`` (``CONFLICTO_IDEMPOTENCIA``); el
#: caso se distingue en ``detalle`` sin inventar códigos.
MOTIVO_YA_DECIDIDA = "ya_decidida"

#: Errores publicados por el listado (§4.3). Sin ``NO_ENCONTRADO``: la colección
#: no direcciona una alerta concreta.
ERRORES_LISTA = (
    CodigoError.PETICION_INVALIDA,
    CodigoError.NO_AUTENTICADO,
    CodigoError.SIN_PERMISO,
    CodigoError.LIMITE_EXCEDIDO,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE,
    CodigoError.ERROR_INTERNO,
)
#: Errores publicados por el detalle: agrega ``NO_ENCONTRADO`` (§5.4).
ERRORES_DETALLE = (
    CodigoError.PETICION_INVALIDA,
    CodigoError.NO_AUTENTICADO,
    CodigoError.SIN_PERMISO,
    CodigoError.NO_ENCONTRADO,
    CodigoError.LIMITE_EXCEDIDO,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE,
    CodigoError.ERROR_INTERNO,
)
#: Errores de la decisión: el ``POST`` agrega el conflicto de idempotencia y de
#: alerta ya decidida (el mismo código, con ``detalle`` distinto).
ERRORES_DECISION_POST = ERRORES_DETALLE + (CodigoError.CONFLICTO_IDEMPOTENCIA,)
ERRORES_DECISION_GET = ERRORES_DETALLE
#: Errores del what-if: dirección concreta de nodos, así que publica
#: ``NO_ENCONTRADO`` para un nodo desconocido o invisible (§6.1, §5.4).
ERRORES_RUTA = ERRORES_DETALLE

#: Respuesta del detalle. ``operador`` recibe ``riesgo`` y ``presentador`` no
#: (§8): el modelo lo declara opcional y la ruta publica ``exclude_unset`` para
#: que el cuerpo del presentador omita la clave en lugar de enviarla en ``null``.
SobreDetalle = Sobre[AlertaDetalle]
#: Respuesta del what-if de cierre: solo el ``datos`` de §6.1.
SobreRuta = Sobre[EvaluacionRuta]
#: Respuesta de la decisión: el ``POST`` publica el indicador de idempotencia de
#: §4.2 y el ``GET`` solo el registro.
SobreDecisionPost = Sobre[DecisionEjecutada]
SobreDecisionGet = Sobre[DecisionRegistrada]

router = APIRouter(tags=["rampa"])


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


def _exigir_alcance(request: Request, identidad: Identidad) -> None:
    """Rechaza al ``operador`` sin aeropuerto antes de tocar el almacén (§8).

    Sin ``app_metadata.aeropuerto`` un operador no tiene alcance territorial y
    no hay consulta que hacer. ``pasajero`` y ``airport`` ajeno los rechaza el
    repositorio **antes** de abrir la conexión, así que no se duplican aquí.
    """

    if identidad.rol == "operador" and identidad.aeropuerto is None:
        raise _rechazo(request, CodigoError.SIN_PERMISO, {"rol": identidad.rol})


def _exigir_operador(request: Request, identidad: Identidad) -> None:
    """§8: solo el ``operador`` con aeropuerto decide; antes de la base.

    La matriz de permisos le entrega al ``presentador`` lectura de alertas y
    ninguna mutación; el ``pasajero`` no accede a ``rampa/alertas``. Los dos, y
    el operador sin aeropuerto, reciben ``403`` sin abrir conexión.
    """

    if identidad.rol != "operador" or identidad.aeropuerto is None:
        raise _rechazo(request, CodigoError.SIN_PERMISO, {"rol": identidad.rol})


def _listar(
    request: Request,
    identidad: Identidad,
    *,
    airport: Optional[Aeropuerto],
    estado: Optional[EstadoAlerta],
    prioridad: Optional[PrioridadAlerta],
    limite: int,
    cursor: Optional[str],
) -> Any:
    """Página del repositorio; traduce sus fallos al catálogo de §4.3.

    El repositorio, el pool y el driver se importan aquí: así ``import
    app.main`` no arrastra ``psycopg`` y la salud se puede probar sin base. Los
    rechazos de rol, alcance y paginación ocurren dentro del repositorio
    **antes** de abrir la conexión, así que un ``403``/``400`` no consulta filas.
    """

    from app.db import rampa as repositorio

    try:
        return repositorio.RepositorioRampa(
            pool.abrir_conexiones(request.app)
        ).listar(
            identidad,
            aeropuerto=airport,
            estado=estado,
            prioridad=prioridad,
            limite=limite,
            cursor=cursor,
        )
    except ErrorPaginacion as error:
        raise _rechazo(
            request, CodigoError.PETICION_INVALIDA, error.como_detalle()
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorFueraDeAlcance:
        # El aeropuerto pedido es del catálogo pero no del operador (§8).
        raise _rechazo(
            request,
            CodigoError.SIN_PERMISO,
            {"rol": identidad.rol, "campo": "airport"},
        ) from None
    except (repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        # Fallo de despliegue, no de la petición: nunca se publica como
        # «no encontrado» ni con datos de la conexión (§4.3, §8).
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


def _componer_detalle(
    request: Request,
    identidad: Identidad,
    alerta_id: str,
    *,
    decision_registrada: bool = False,
) -> tuple[Any, Any]:
    """Detalle autorizado con su ruta A* y la variante de ``riesgo`` (§5.4).

    Devuelve la composición pura (que publica la ruta y una variante genérica de
    ``riesgo``) y la variante que resolvió el repositorio en la misma
    transacción: ``None`` para los roles sin puntaje y la variante disponible o
    genérica para el operador. ``decision_registrada`` lo resuelve la ruta de
    lectura y solo cambia ``confirmacion_requerida`` (§5.4).
    """

    from app.db import rampa as repositorio
    from app.servicios.rampa import componer_detalle

    try:
        autorizado = repositorio.RepositorioRampa(
            pool.abrir_conexiones(request.app)
        ).detalle(alerta_id, identidad)
        # La composición es pura: recibe la alerta ya autorizada y el grafo del
        # aeropuerto de la alerta; no consulta ni recalcula la ruta.
        return (
            componer_detalle(
                autorizado.alerta,
                autorizado.grafo,
                decision_registrada=decision_registrada,
            ),
            autorizado.riesgo,
        )
    except repositorio.ErrorNoVisible:
        # Misma respuesta para «no existe» y «no es visible»: sin sonda
        # privilegiada de existencia (§5.4, §8).
        raise _rechazo(
            request, CodigoError.NO_ENCONTRADO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except (repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.get(
    RUTA_LISTA,
    summary="Lista las alertas de rampa con orden estable",
    description=(
        "Devuelve las alertas de rampa en la colección única "
        "`{items, siguiente_cursor}`, ordenadas por prioridad (`ALTA` primero), "
        "fecha descendente y `alerta_id` ascendente. Exige token de Supabase "
        "Auth: el operador lee su aeropuerto (un `airport` ajeno es 403), el "
        "presentador lee ambos y el pasajero no tiene acceso. `limite` va de 1 "
        "a 200 (50 por defecto) y `cursor` es opaco y está atado a su alcance."
    ),
    response_model=Sobre[Lista[AlertaResumen]],
    responses=respuestas_de_error(*ERRORES_LISTA),
)
def listado_de_alertas(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    airport: Optional[Aeropuerto] = Query(
        default=None,
        description="Aeropuerto del catálogo (`SCL` o `LIM`); ausente = alcance del rol.",
    ),
    estado: Optional[EstadoAlerta] = Query(
        default=None,
        description=(
            "Estado de la alerta: `PENDIENTE_REVISION` (inicial), `EN_REVISION` "
            "(escalada), `CONFIRMADA` o `RECHAZADA`."
        ),
    ),
    prioridad: Optional[PrioridadAlerta] = Query(
        default=None, description="Prioridad de la alerta (`ALTA` o `MEDIA`)."
    ),
    limite: int = Query(
        default=LIMITE_POR_DEFECTO,
        ge=LIMITE_MINIMO,
        le=LIMITE_MAXIMO,
        description="Tamaño de página: 1 a 200 (50 por defecto).",
    ),
    cursor: Optional[str] = Query(
        default=None,
        description="Cursor opaco de la página anterior; está atado al alcance.",
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``Lista<AlertaResumen>`` o el error."""

    try:
        _exigir_alcance(request, identidad)
        pagina = _listar(
            request,
            identidad,
            airport=airport,
            estado=estado,
            prioridad=prioridad,
            limite=limite,
            cursor=cursor,
        )
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=Lista[AlertaResumen].model_validate(pagina.como_dict()),
        recurso=RECURSO_LISTA,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: el listado de alertas no depende de un corte temporal.
        corte_utc=None,
        # §5.3: el listado no declara avisos.
        avisos=[],
    )
    # Solo aquí, con la lectura ya autorizada, se publica el validador (§4.2, §8).
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)


@router.get(
    RUTA_DETALLE,
    summary="Detalle de una alerta con la ruta a estrella",
    description=(
        "Devuelve el detalle operativo de una alerta: sus diez campos del "
        "contrato, la ruta A* entre el último nodo confirmado y el destino de "
        "verificación (redondeada a 3 decimales), la variante de `riesgo` y "
        "`confirmacion_requerida`. El operador la lee en su aeropuerto y recibe "
        "`riesgo`; el presentador la lee en ambos y recibe el detalle **sin** "
        "`riesgo`; el pasajero no tiene acceso. Una alerta de otro aeropuerto y "
        "una inexistente responden el mismo `404`, sin revelar existencia."
    ),
    response_model=SobreDetalle,
    # §8: el cuerpo del ``presentador`` omite ``riesgo``; el del ``operador`` lo
    # lleva siempre porque su modelo instancia sí fija el campo. ``ruta`` se
    # declara requerida, así que un ``null`` de §6.1 nunca se omite.
    response_model_exclude_unset=True,
    responses=respuestas_de_error(*ERRORES_DETALLE),
)
def detalle_de_alerta(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    alerta_id: str = Path(
        ...,
        pattern=PATRON_ALERTA,
        description="Identificador de la alerta, con formato `ALT-#####`.",
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``AlertaDetalle`` o el error de §4.3."""

    try:
        _exigir_alcance(request, identidad)
        # El detalle informa si la alerta ya tiene decisión: es el faro de
        # ``confirmacion_requerida`` y no agrega claves al contrato (§5.4).
        decision = _leer_decision(request, identidad, alerta_id)
        detalle, riesgo = _componer_detalle(
            request,
            identidad,
            alerta_id,
            decision_registrada=decision is not None,
        )
    except _Rechazo as rechazo:
        return rechazo.respuesta

    salida = detalle.como_dict()
    if identidad.rol == "operador":
        if riesgo is not None:
            # T16: el lector acotado ya resolvió la variante (disponible o
            # genérica) en la misma transacción; ``como_dict`` publica solo las
            # claves del contrato, sin causa interna ni marcas del almacén.
            salida["riesgo"] = riesgo.como_dict()
    else:
        # §8: la matriz le entrega al ``presentador`` el detalle sin ``riesgo``.
        # Al construir el modelo sin ese campo, ``exclude_unset`` lo omite del
        # cuerpo publicado.
        salida.pop("riesgo")
    datos = AlertaDetalle.model_validate(salida)

    sobre = sobre_de_exito(
        datos=datos,
        recurso=RECURSO_DETALLE,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2/§5.4: el corte del detalle es la fecha de la alerta.
        corte_utc=datos.fecha_alerta_utc,
        avisos=[Aviso.model_validate(aviso) for aviso in detalle.como_avisos()],
    )
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)


# ---------------------------------------------------------------------------
# Decisión humana de la alerta (T20 · S3·S5·S7)
# ---------------------------------------------------------------------------


def _leer_decision(
    request: Request, identidad: Identidad, alerta_id: str
) -> Any:
    """Decisión registrada de la alerta, o ``None`` si no hay (§5.4, §8).

    La lectura va por RLS: la decisión de una alerta ajena y una alerta
    inexistente producen el mismo «no hay nada» (``404`` en la ruta). Sin
    ``011_decision_alerta.sql`` instalada el repositorio devuelve ``None``.
    """

    from app.db import decision as repositorio
    from app.db import rampa as rampa_repositorio

    try:
        return repositorio.RepositorioDecision(
            pool.abrir_conexiones(request.app)
        ).leer(alerta_id, identidad)
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorPeticion as error:
        raise _rechazo(
            request, CodigoError.PETICION_INVALIDA, error.como_detalle()
        ) from None
    except repositorio.ErrorRespuestaInesperada:
        raise _rechazo(request, CodigoError.ERROR_INTERNO, {}) from None
    except (rampa_repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


def _snapshot_de_la_alerta(detalle: Any, riesgo: Any) -> dict[str, Any]:
    """Snapshot de lo que el operador vio: ruta A* y variante de riesgo (§5.4).

    ``ruta_pasos`` es ``[]`` cuando no hay ruta interna (``SIN_RUTA_INTERNA``) y
    ``riesgo_puntaje`` solo viaja si la variante disponible se mostró. La
    auditoría guarda esto, no una vista recalculada después.
    """

    ruta = detalle.ruta
    return {
        "ruta_minutos": None if ruta is None else ruta.minutos,
        "ruta_pasos": (
            []
            if ruta is None
            else [
                {"nodo_id": paso.nodo_id, "nombre_zona": paso.nombre_zona}
                for paso in ruta.pasos
            ]
        ),
        "riesgo_mostrado": isinstance(riesgo, RiesgoDisponible),
        "riesgo_puntaje": riesgo.puntaje if isinstance(riesgo, RiesgoDisponible) else None,
    }


def _decidir(
    request: Request,
    identidad: Identidad,
    alerta_id: str,
    solicitud: SolicitudDecision,
    clave: str,
) -> tuple[Any, bool]:
    """Ejecuta la decisión y traduce sus fallos al catálogo de §4.3.

    La ruta compone el snapshot con las piezas ya autorizadas (repositorio de
    rampa + Centinela) y la escritura la resuelve, en su propia transacción, la
    **única** función de ``011_decision_alerta.sql``: ella decide repetición,
    conflicto, segunda decisión y estado final. El repositorio, el pool y el
    driver se importan aquí para que ``import app.main`` no arrastre ``psycopg``.
    """

    from app.db import decision as repositorio
    from app.db import rampa as rampa_repositorio

    # La alerta ya autorizada aporta el snapshot; un 404 aquí es el mismo que el
    # del detalle para una alerta ajena o inexistente.
    detalle, riesgo = _componer_detalle(request, identidad, alerta_id)
    snapshot = _snapshot_de_la_alerta(detalle, riesgo)

    try:
        return repositorio.RepositorioDecision(
            pool.abrir_conexiones(request.app)
        ).decidir(
            alerta_id,
            identidad,
            decision=solicitud.decision,
            motivo=solicitud.motivo,
            clave=clave,
            recurso=RECURSO_DECISION,
            **snapshot,
        )
    except repositorio.ErrorConflictoIdempotencia:
        raise _rechazo(
            request,
            CodigoError.CONFLICTO_IDEMPOTENCIA,
            {"campo": CABECERA, "motivo": MOTIVO_CUERPO_DISTINTO},
        ) from None
    except repositorio.ErrorYaDecidida:
        # El historial no se sobrescribe: el catálogo solo tiene un 409 y el
        # caso se distingue en ``detalle``.
        raise _rechazo(
            request,
            CodigoError.CONFLICTO_IDEMPOTENCIA,
            {"campo": "decision", "motivo": MOTIVO_YA_DECIDIDA},
        ) from None
    except repositorio.ErrorNoVisible:
        raise _rechazo(
            request, CodigoError.NO_ENCONTRADO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorPeticion as error:
        raise _rechazo(
            request, CodigoError.PETICION_INVALIDA, error.como_detalle()
        ) from None
    except repositorio.ErrorRespuestaInesperada:
        raise _rechazo(request, CodigoError.ERROR_INTERNO, {}) from None
    except (rampa_repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.post(
    RUTA_DECISION,
    summary="Registra la decisión humana de una alerta de rampa",
    description=(
        "Registra la decisión del operador sobre una alerta de su aeropuerto: "
        "`CONFIRMADA` y `RECHAZADA` cierran la alerta y `ESCALADA` la deja en "
        "`EN_REVISION`. Exige token de Supabase Auth de un operador con "
        "aeropuerto (el pasajero y el presentador no mutan) y la cabecera "
        "`Idempotency-Key` con un UUID v4. La auditoría guarda el snapshot de la "
        "ruta y del riesgo mostrados. Repetir la clave con el mismo cuerpo "
        "devuelve el mismo registro con `idempotente: true` sin volver a "
        "escribir; con otra carga, o con una alerta ya decidida, responde 409 "
        "`CONFLICTO_IDEMPOTENCIA`. Una alerta de otro aeropuerto y una "
        "inexistente responden el mismo 404."
    ),
    response_model=SobreDecisionPost,
    responses=respuestas_de_error(*ERRORES_DECISION_POST),
)
def decidir_de_alerta(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    alerta_id: str = Path(
        ...,
        pattern=PATRON_ALERTA,
        description="Identificador de la alerta, con formato `ALT-#####`.",
    ),
    solicitud: SolicitudDecision = Body(
        ...,
        description="Decisión del operador y su motivo opcional (500 caracteres).",
    ),
    clave: str = Header(
        ...,
        alias=CABECERA,
        description=(
            "UUID v4 obligatorio de la mutación (§4.2). Repetirlo con el mismo "
            "cuerpo devuelve el mismo registro con `idempotente: true`."
        ),
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``DecisionEjecutada`` o el error §4.3."""

    try:
        _exigir_operador(request, identidad)
        clave_validada = clave_v4(clave)
        registro, idempotente = _decidir(
            request, identidad, alerta_id, solicitud, clave_validada
        )
    except RechazoDeIdempotencia as rechazo:
        return respuesta_de_rechazo(request, rechazo)
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=DecisionEjecutada.model_validate(
            {**registro.como_dict(), "idempotente": idempotente}
        ),
        recurso=RECURSO_DECISION,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: la decisión no depende de un corte temporal; el instante que
        # publica es el del servidor en ``datos.decidido_en``.
        corte_utc=None,
        avisos=[],
    )
    # §4.2: una mutación no se cachea; solo publica la traza.
    respuesta.headers["X-Traza-Id"] = sobre.meta.traza_id
    return sobre


@router.get(
    RUTA_DECISION,
    summary="Decisión registrada de una alerta de rampa",
    description=(
        "Devuelve el registro de auditoría de la decisión de una alerta visible "
        "para la identidad: el operador la lee en su aeropuerto y el presentador "
        "en ambos; el pasajero no tiene acceso. Una alerta sin decisión, de otro "
        "aeropuerto o inexistente responde el mismo 404. El cuerpo no incluye el "
        "`sub` del actor ni los datos internos de idempotencia."
    ),
    response_model=SobreDecisionGet,
    responses=respuestas_de_error(*ERRORES_DECISION_GET),
)
def decision_de_alerta(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    alerta_id: str = Path(
        ...,
        pattern=PATRON_ALERTA,
        description="Identificador de la alerta, con formato `ALT-#####`.",
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``DecisionRegistrada`` o el error §4.3."""

    try:
        _exigir_alcance(request, identidad)
        registro = _leer_decision(request, identidad, alerta_id)
        if registro is None:
            # Alerta sin decisión, ajena o inexistente: el mismo 404 (§5.4).
            raise _rechazo(
                request, CodigoError.NO_ENCONTRADO, {"rol": identidad.rol}
            )
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=DecisionRegistrada.model_validate(registro.como_dict()),
        recurso=RECURSO_DECISION,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        corte_utc=None,
        avisos=[],
    )
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)


# ---------------------------------------------------------------------------
# What-if de cierre de tramos (S12 · S6.1)
# ---------------------------------------------------------------------------


def _cierres_solicitados(
    request: Request,
    cerrar: Optional[list[str]],
    cerrar_nodo: Optional[list[str]],
) -> tuple[list[tuple[str, str]], list[str]]:
    """Valida formato y tope de cierres **antes** de tocar el grafo (§6.1).

    ``cerrar`` es repetible y cada valor nombra un arco **dirigido**
    ``NODO_A>NODO_B``; ``cerrar_nodo`` es repetible y cada valor es un
    ``nodo_id``. Cualquier forma que no sea exactamente esa, o más de
    :data:`CIERRES_MAXIMOS` cierres en total, es ``400 PETICION_INVALIDA``
    antes de abrir la conexión: no se adivina ni se descarta nada en silencio.
    """

    aristas: list[tuple[str, str]] = []
    for item in cerrar or []:
        if not isinstance(item, str) or PATRON_CIERRE.match(item) is None:
            raise _rechazo(
                request,
                CodigoError.PETICION_INVALIDA,
                {"campo": "cerrar", "motivo": MOTIVO_FORMATO_INVALIDO},
            )
        origen, destino = item.split(">", 1)
        aristas.append((origen, destino))

    nodos: list[str] = []
    for item in cerrar_nodo or []:
        if not isinstance(item, str) or re.match(PATRON_NODO, item) is None:
            raise _rechazo(
                request,
                CodigoError.PETICION_INVALIDA,
                {"campo": "cerrar_nodo", "motivo": MOTIVO_FORMATO_INVALIDO},
            )
        nodos.append(item)

    if len(aristas) + len(nodos) > CIERRES_MAXIMOS:
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {
                "campo": "cerrar",
                "motivo": MOTIVO_DEMASIADOS_CIERRES,
                "maximo": CIERRES_MAXIMOS,
            },
        )
    return aristas, nodos


def _evaluar_la_ruta(
    request: Request,
    identidad: Identidad,
    origen: str,
    destino: str,
    aristas: list[tuple[str, str]],
    nodos: list[str],
) -> EvaluacionCierre:
    """Carga el grafo del aeropuerto del origen y delega en ``evaluar_cierre``.

    El repositorio, el pool y el driver se importan aquí para que ``import
    app.main`` no arrastre ``psycopg``. El cálculo no se reimplementa: el
    repositorio entrega el grafo del aeropuerto del nodo de origen y
    ``app.servicios.cierre.evaluar_cierre`` aplica el cierre con el A* ya
    commiteado del Centinela. Los rechazos del cierre se traducen al catálogo
    de §4.3 con un ``detalle`` estable, nunca con el mensaje interno.
    """

    from app.db import rampa as repositorio

    try:
        return repositorio.RepositorioRampa(
            pool.abrir_conexiones(request.app)
        ).evaluar_ruta(
            identidad,
            origen,
            destino,
            aristas_cerradas=aristas,
            nodos_cerrados=nodos,
        )
    except (NodoDesconocido, repositorio.ErrorNodoNoVisible):
        # Nodo desconocido o de otro aeropuerto: la misma respuesta (§5.4).
        raise _rechazo(
            request, CodigoError.NO_ENCONTRADO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorFueraDeAlcance:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except CierreEntreAeropuertos:
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {"campo": "cerrar", "motivo": MOTIVO_CIERRE_ENTRE_AEROPUERTOS},
        ) from None
    except AristaDesconocida:
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {"campo": "cerrar", "motivo": MOTIVO_ARCO_DESCONOCIDO},
        ) from None
    except CierreInvalido:
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {"campo": "cerrar", "motivo": MOTIVO_CIERRE_INVALIDO},
        ) from None
    except (
        repositorio.ErrorConfiguracionRepositorio,
        pool.ErrorAlmacen,
    ):
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


def _datos_del_whatif(evaluacion: EvaluacionCierre) -> dict[str, Any]:
    """``datos`` de §6.1: ruta vigente, ruta con cierre, delta y cierres.

    Se descartan los campos de diagnóstico del servicio puro
    (``alternativas_probadas`` y ``motivo``): el contrato publica lo que el
    operador compara antes de decidir, no marcas internas de la búsqueda.
    """

    return {
        "origen": evaluacion.origen,
        "destino": evaluacion.destino,
        "ruta_antes": (
            None
            if evaluacion.ruta_antes is None
            else evaluacion.ruta_antes.como_dict()
        ),
        "ruta_despues": (
            None
            if evaluacion.ruta_despues is None
            else evaluacion.ruta_despues.como_dict()
        ),
        "delta_minutos": evaluacion.delta_minutos,
        "aviso": evaluacion.aviso,
        "explicacion": evaluacion.explicacion,
        "aristas_cerradas": [
            {"nodo_origen": origen, "nodo_destino": destino}
            for origen, destino in evaluacion.aristas_cerradas
        ],
        "nodos_cerrados": list(evaluacion.nodos_cerrados),
    }


@router.get(
    RUTA_RUTA,
    summary="Simula el cierre de tramos sobre el grafo del Centinela",
    description=(
        "Responde «¿qué pasa si se cierra este tramo?» entre dos nodos del "
        "grafo de rampa: la ruta A* vigente (`ruta_antes`), la que queda con el "
        "cierre aplicado (`ruta_despues`), el delta en minutos, el aviso "
        "`SIN_RUTA_INTERNA` cuando no queda ruta y una explicación que nunca "
        "afirma pérdida ni un cierre real. `cerrar` es repetible y cada valor "
        "nombra un arco dirigido `NODO_A>NODO_B`; `cerrar_nodo` es repetible y "
        "cierra todos los arcos incidentes de un nodo. Se admiten hasta 8 "
        "cierres por consulta y el servidor valida su formato antes de leer el "
        "grafo (`400 PETICION_INVALIDA`). El operador solo alcanza el grafo de "
        "su aeropuerto, el presentador lee ambos y el pasajero no tiene acceso. "
        "El what-if no persiste nada: informa, no decide."
    ),
    response_model=SobreRuta,
    responses=respuestas_de_error(*ERRORES_RUTA),
)
def ruta_con_cierre(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    origen: str = Query(
        ...,
        pattern=PATRON_NODO,
        description="Nodo de origen del tramo, con formato `AAA##` (por ejemplo `LIM01`).",
    ),
    destino: str = Query(
        ...,
        pattern=PATRON_NODO,
        description="Nodo de destino del tramo, con formato `AAA##` (por ejemplo `LIM06`).",
    ),
    cerrar: Optional[list[str]] = Query(
        default=None,
        description=(
            "Arco dirigido a cerrar, `NODO_A>NODO_B`; repetible. Hasta 8 "
            "cierres por consulta."
        ),
    ),
    cerrar_nodo: Optional[list[str]] = Query(
        default=None,
        description=(
            "Nodo cuyos arcos incidentes se cierran todos; repetible. Hasta 8 "
            "cierres por consulta."
        ),
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``EvaluacionRuta`` o el error §4.3."""

    try:
        # §8: un operador sin aeropuerto no tiene alcance; antes de la base.
        _exigir_alcance(request, identidad)
        aristas, nodos = _cierres_solicitados(request, cerrar, cerrar_nodo)
        evaluacion = _evaluar_la_ruta(
            request, identidad, origen, destino, aristas, nodos
        )
    except _Rechazo as rechazo:
        return rechazo.respuesta

    datos = EvaluacionRuta.model_validate(_datos_del_whatif(evaluacion))
    sobre = sobre_de_exito(
        datos=datos,
        recurso=RECURSO_RUTA,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: el what-if no depende de un corte temporal.
        corte_utc=None,
        # El aviso de §6.1 viaja en ``datos.aviso``, no en el catálogo de avisos.
        avisos=[],
    )
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)
