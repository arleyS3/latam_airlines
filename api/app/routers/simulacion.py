"""``POST /api/v1/simulacion/avanzar`` (T13 · S3·S5·S8 · §5.5/§7.4/§8).

La ruta **enchufa** las piezas ya commiteadas en lugar de reimplementarlas:

- ``app.seguridad.dependencia.identidad_actual`` verifica el JWT y entrega la
  ``Identidad`` (``sub``, ``rol``, ``aeropuerto``) construida solo desde
  ``app_metadata`` (§8); OpenAPI hereda de ahí el esquema Bearer. La ruta
  declara el alias limitado ``IdentidadConLectura`` de
  ``app.seguridad.limites_http``, que autentica y luego cobra cupo, así que un
  ``401`` no consume;
- ``app.contrato.simulacion`` valida el cuerpo y la cabecera
  ``Idempotency-Key`` (UUID v4, ``pasos`` entero 1–100000 y ``hasta_utc`` con
  zona) y tipa el ``datos`` de ocho campos de §5.5;
- ``app.db.simulacion.RepositorioSimulacion`` aplica la guarda de privilegio,
  fija los claims de la transacción y llama **una sola vez** a
  ``public.avanzar_simulacion_generador`` con ``p_origen => 'MANUAL'`` (§7.4):
  la **única** entrada de generación, que delega el reloj de demostración en
  ``public.avanzar_simulacion`` y materializa la ventana viva;
- ``app.contrato.sobre`` y ``app.contrato.errores`` publican el sobre único y
  el catálogo de error de §4.1/§4.3.

Decisiones de esta unidad:

- **Una sola autoridad de idempotencia.** La ruta no guarda nada ni deduplica:
  la entrada SQL es la **misma** que usa el cron (``T14``) y decide repetición
  (``idempotente: true``), conflicto de carga (``409``) y estado terminal
  (§5.5, §7.4). Aquí solo se valida la forma de la clave y se traduce la
  respuesta.
- **Identidad y rol primero.** El ``pasajero`` y el ``presentador`` reciben
  ``403`` y el ``operador`` necesita su aeropuerto; todo eso ocurre antes de
  abrir la conexión. La autenticación (``401``) precede incluso a la validación
  del cuerpo y de la cabecera, porque es una dependencia de la operación.
- **Cubo del límite: cubo compartido de lectura (decisión explícita).** §8 fija
  60 req/min por usuario en ``copiloto`` y 240 req/min «en lectura», y el
  limitador commiteado (``app/seguridad/limites.py``) solo define esos dos
  cubos: ``copiloto`` y ``lectura``. Esta unidad no puede inventar un tercer
  cubo sin cambiar la pieza de seguridad commiteada, así que el avance manual
  —mutación del operador— **cobra el cubo compartido de lectura** y no el de
  Copiloto: el ``sub`` que agota lectura ve ``429`` también aquí, mientras el
  cubo de Copiloto sigue intacto. Agotar este cubo nunca bloquea la salud, que
  es pública y no cobra. Si más adelante se necesita un cubo propio de
  mutaciones, es una decisión de §8 que debe tomarla la pieza de seguridad, no
  una ruta;
- **Forma antes que almacén.** Una clave que no es UUID v4, un ``pasos`` fuera
  de rango o un ``hasta_utc`` sin zona se rechazan con ``400`` sin abrir
  conexión.
- **Estados documentados, respuestas fijas.** ``LAT01`` ⇒
  ``409 CONFLICTO_IDEMPOTENCIA``; ``LAT02``/``22023`` ⇒ ``400
  PETICION_INVALIDA``; ``42501`` ⇒ ``403 SIN_PERMISO``; ``LAT03``/``LAT04``/
  ``LAT05``/``LAT06`` ⇒ ``500 ERROR_INTERNO``; cualquier otro fallo del motor ⇒
  ``503 DEPENDENCIA_NO_DISPONIBLE`` con ``detalle`` de ruta (§4.3). Nunca se
  publica SQL, DSN, rol ni el estado del motor.
- **Sin caché para ``POST``.** §4.2 reserva ``ETag``/``304`` para ``GET``: la
  respuesta no publica validador, solo el ``X-Traza-Id`` de la petición.
- **``meta`` del avance.** ``meta.recurso`` es ``simulacion.avanzar``,
  ``meta.corte_utc`` es ``null`` (§4.2: el avance no depende de un corte) y el
  aviso fijo de §5.5 declara que las cifras son del escenario de demostración.

Fuera de esta unidad: el SQL (``004`` para el reloj de demostración y ``010``
para la generación viva), el cerrojo, la idempotencia, la inicialización del
reloj y la agenda del cron. ``import app.main`` no arrastra ``psycopg``: el
repositorio y el pool se importan dentro del manejador.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Header, Request, Response

from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.idempotencia import (
    CABECERA,
    MOTIVO_CUERPO_DISTINTO,
    RechazoDeIdempotencia,
    respuesta_de_rechazo,
)
from app.contrato.modelos import CodigoError
from app.contrato.simulacion import AvanceSimulacion, SolicitudAvance, clave_v4
from app.contrato.sobre import (
    Aviso,
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)
from app.db import pool
from app.seguridad.dependencia import IdentidadVerificada
from app.seguridad.jwt import Identidad
from app.seguridad.limites_http import IdentidadConLectura

#: Ruta relativa; ``app/main.py`` la publica bajo el prefijo ``/api/v1``.
RUTA = "/simulacion/avanzar"
#: ``meta.recurso`` de la ruta (§4.2).
RECURSO = "simulacion.avanzar"
#: ``meta.origen``: la respuesta sale del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2). Igual que en las
#: demás rutas: el importador (§7.2) no la publica en el almacén.
VERSION_DATOS = "semilla-2026-11-18"
#: Aviso fijo de §5.5: el reloj es un escenario de demostración.
AVISOS: tuple[Aviso, ...] = (
    Aviso(
        codigo="EJEMPLO_ILUSTRATIVO",
        nivel="info",
        mensaje=(
            "Cifras del escenario de demostración; no provienen de una "
            "ejecución productiva del simulador."
        ),
    ),
)

#: Errores publicados por la ruta (§4.3), en el orden del catálogo.
ERRORES = (
    CodigoError.PETICION_INVALIDA,
    CodigoError.NO_AUTENTICADO,
    CodigoError.SIN_PERMISO,
    CodigoError.CONFLICTO_IDEMPOTENCIA,
    CodigoError.LIMITE_EXCEDIDO,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE,
    CodigoError.ERROR_INTERNO,
)

SobreAvance = Sobre[AvanceSimulacion]

router = APIRouter(tags=["simulacion"])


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


def _exigir_operador(request: Request, identidad: Identidad) -> None:
    """§8: solo el ``operador`` con aeropuerto puede avanzar; antes de la base."""

    if identidad.rol != "operador" or identidad.aeropuerto is None:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        )


def _avanzar(
    request: Request,
    identidad: Identidad,
    solicitud: SolicitudAvance,
    clave: str,
) -> dict[str, Any]:
    """``datos`` del repositorio; traduce sus fallos al catálogo de §4.3.

    El repositorio, el pool y el driver se importan aquí: así ``import
    app.main`` no arrastra ``psycopg``. Los rechazos de rol, contexto y forma
    ya ocurrieron antes; aquí solo quedan los estados documentados del motor.
    """

    from app.db import simulacion as repositorio

    pasos, hasta_utc = solicitud.como_parametros()
    try:
        return repositorio.RepositorioSimulacion(
            pool.abrir_conexiones(request.app)
        ).avanzar(
            identidad, pasos=pasos, clave=clave, hasta_utc=hasta_utc
        )
    except repositorio.ErrorPeticion as error:
        raise _rechazo(
            request,
            CodigoError.PETICION_INVALIDA,
            {"campo": error.campo, "motivo": error.motivo},
        ) from None
    except repositorio.ErrorConflictoIdempotencia:
        # §5.5: misma clave, otra carga. Un código por caso del catálogo.
        raise _rechazo(
            request,
            CodigoError.CONFLICTO_IDEMPOTENCIA,
            {"campo": CABECERA, "motivo": MOTIVO_CUERPO_DISTINTO},
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorOperacionSimulacion:
        # Fallo de operación (§7.4): reloj sin inicializar o semilla ausente.
        raise _rechazo(
            request, CodigoError.ERROR_INTERNO, {}
        ) from None
    except (repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        # Fallo de despliegue, no de la petición: nunca se publica como
        # «no encontrado» ni con datos de la conexión (§4.3, §8).
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.post(
    RUTA,
    summary="Avanza la simulación de demostración con una clave idempotente",
    description=(
        "Mueve el reloj de la simulación en intervalos de 5 minutos usando la "
        "misma función que el cron: `pasos` es el presupuesto de intervalos "
        "(1 a 100000) y `hasta_utc` solo lo recorta. Exige token de Supabase "
        "Auth de un operador con aeropuerto (el pasajero y el presentador no "
        "tienen acceso) y la cabecera `Idempotency-Key` con un UUID v4. "
        "Repetir la clave con el mismo cuerpo devuelve el mismo `datos` con "
        "`idempotente: true` sin volver a escribir; con otra carga responde "
        "409 `CONFLICTO_IDEMPOTENCIA`. Una simulación `TERMINAL` congela el "
        "reloj y sus llamadas son no-ops idempotentes."
    ),
    response_model=SobreAvance,
    responses=respuestas_de_error(*ERRORES),
)
def avanzar_simulacion(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
    solicitud: SolicitudAvance = Body(
        ...,
        description=(
            "Presupuesto de intervalos de 5 minutos y tope opcional en UTC."
        ),
    ),
    clave: str = Header(
        ...,
        alias=CABECERA,
        description=(
            "UUID v4 obligatorio de la mutación (§4.2, §5.5). Repetirlo con el "
            "mismo cuerpo devuelve el mismo `datos` con `idempotente: true`."
        ),
    ),
) -> Any:
    """Sobre único con el ``datos`` de ``AvanceSimulacion`` o el error §4.3."""

    try:
        _exigir_operador(request, identidad)
        clave_validada = clave_v4(clave)
        datos = _avanzar(request, identidad, solicitud, clave_validada)
    except RechazoDeIdempotencia as rechazo:
        return respuesta_de_rechazo(request, rechazo)
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=AvanceSimulacion.model_validate(datos),
        recurso=RECURSO,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: el avance de simulación no depende de un corte temporal.
        corte_utc=None,
        avisos=list(AVISOS),
    )
    # §4.2: el traza_id viaja también en la cabecera; una mutación no se cachea.
    respuesta.headers["X-Traza-Id"] = sobre.meta.traza_id
    return sobre
