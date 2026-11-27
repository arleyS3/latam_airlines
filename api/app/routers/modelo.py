"""``GET /api/v1/modelo/metricas`` (T25 · S7·S8).

Ruta de **solo lectura** que publica las métricas del último lote del modelo
predictivo, tal como las reportó el cuaderno (partición temporal, SVM RBF
``C=0.1`` y umbral por F2 en validación, ``AGENT.md`` §6.1), sin recalcular
nada y sin exponer datos por fila.

Enchufa las piezas ya commiteadas en lugar de reimplementarlas:

- ``app.seguridad.dependencia.identidad_actual`` verifica el JWT y entrega la
  ``Identidad`` (``sub``, ``rol``, ``aeropuerto``) construida solo desde
  ``app_metadata`` (§8); la ruta declara el alias limitado
  ``IdentidadConLectura`` de ``app.seguridad.limites_http``, que autentica y
  **después** cobra el cubo compartido de lectura (240/min por usuario, §8): un
  ``401`` nunca consume cupo y esta lectura gasta el mismo cubo que las demás;
- ``app.db.modelo.RepositorioModelo`` llama, bajo el rol ``api_app``, a la única
  función acotada ``public.metricas_modelo_ultimas()`` de
  ``012_metricas_modelo.sql``: ``security definer`` con guardas de canal y sin
  privilegios de tabla para el API;
- ``app.contrato.modelo`` tipa el ``datos`` (catálogos y métricas acotadas) y
  ``app.contrato.cache`` publica ``ETag``/``304``.

Orden de la petición, que la suite verifica: **identidad, cupo y rol antes que
cualquier consulta y antes del validador**. Un llamador no autenticado recibe
``401`` sin consumir cupo; un ``pasajero`` recibe ``403`` **sin abrir conexión**
(la matriz de §8 le niega esta auditoría y la función acotada también le
devolvería ``NULL``: el privilegio no depende de una sola capa); nadie
rechazado recibe ``ETag`` ni ``304``.

Decisiones de esta unidad:

- **Sin publicaciones es ``404``.** La auditoría nace vacía y el servicio no
  inventa métricas: la ausencia de lotes publicados se publica con el
  ``NO_ENCONTRADO`` del catálogo (§4.3), no con un cuerpo a medias ni con ceros.
- **Solo agregados del lote.** El ``datos`` lleva modelo, versión, umbral,
  partición, tamaño de las tres particiones, F2 y AP de validación, puntajes
  publicados, evidencias registradas, ``calculado_en`` del servidor y la bandera
  ``puntajes_legibles``. Nunca un ``equipaje_id``/``vuelo_id``, un puntaje
  individual ni el umbral de una maleta.
- **La bandera es del sistema, no de una fila.** ``puntajes_legibles`` informa
  si hoy existe algún puntaje legible por la ruta del detalle, con las mismas
  guardas de ``007`` (par exacto, procedencia held-out, prueba de transacción,
  corte y observación no posteriores a la alerta y alerta visible al corte). Es
  un booleano: no revela cuántos ni de quién.
- **``meta.corte_utc`` es ``null``.** La respuesta describe un lote ya
  publicado; el instante que informa es ``datos.calculado_en``, no un corte
  consultable, y §4.2 solo publica el corte efectivo aplicado a la lectura.
- **Migración ausente es despliegue.** Sin ``012_metricas_modelo.sql`` el
  repositorio lo detecta por catálogo y la ruta responde
  ``503 DEPENDENCIA_NO_DISPONIBLE`` con el mensaje del catálogo y un ``detalle``
  que solo repite la ruta pedida: nunca el DSN, el rol ni nombres de tabla.

Fuera de esta unidad: el SQL, la autenticación, el cálculo del lote y su
publicación (``api/ml/publicar.py``). ``import app.main`` no arrastra
``psycopg``: el repositorio y el pool se importan dentro del manejador.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from app.contrato.cache import respuesta_condicional
from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.modelo import MetricasModelo
from app.contrato.modelos import CodigoError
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
RUTA = "/modelo/metricas"
#: ``meta.recurso`` de la ruta (§4.2).
RECURSO = "modelo.metricas"
#: ``meta.origen``: la respuesta sale del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2), igual que en el
#: resto de las rutas de lectura.
VERSION_DATOS = "semilla-2026-11-18"
#: Roles que leen la auditoría del modelo (§8). ``pasajero`` no accede.
ROLES_QUE_LEEN: tuple[str, ...] = ("operador", "presentador")
#: Errores publicados por la ruta (§4.3).
ERRORES = (
    CodigoError.NO_AUTENTICADO,
    CodigoError.SIN_PERMISO,
    CodigoError.NO_ENCONTRADO,
    CodigoError.LIMITE_EXCEDIDO,
    CodigoError.DEPENDENCIA_NO_DISPONIBLE,
    CodigoError.ERROR_INTERNO,
)

router = APIRouter(tags=["modelo"])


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
    """§8: ``pasajero`` no lee la auditoría del modelo; antes de la base."""

    if identidad.rol not in ROLES_QUE_LEEN:
        raise _rechazo(request, CodigoError.SIN_PERMISO, {"rol": identidad.rol})


def _consultar(request: Request, identidad: Identidad) -> Any:
    """Métricas del repositorio; traduce sus fallos al catálogo de §4.3.

    El repositorio, el pool y el driver se importan aquí: así ``import
    app.main`` no arrastra ``psycopg`` y la salud se puede probar sin base.
    """

    from app.db import modelo as repositorio
    from app.db import rampa as rampa_repositorio

    try:
        return repositorio.RepositorioModelo(
            pool.abrir_conexiones(request.app)
        ).metricas(identidad)
    except repositorio.ErrorSinMetricas:
        # Todavía no se publicó ningún lote: no es un fallo del almacén.
        raise _rechazo(
            request, CodigoError.NO_ENCONTRADO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRolNoPermitido:
        raise _rechazo(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        ) from None
    except repositorio.ErrorRespuestaInesperada:
        raise _rechazo(request, CodigoError.ERROR_INTERNO, {}) from None
    except (rampa_repositorio.ErrorConfiguracionRepositorio, pool.ErrorAlmacen):
        # Fallo de despliegue, no de la petición: nunca se publica como «no
        # encontrado» ni con datos de la conexión (§4.3, §8).
        raise _rechazo(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        ) from None


@router.get(
    RUTA,
    summary="Métricas publicadas del modelo predictivo",
    description=(
        "Devuelve las métricas del último lote publicado del modelo predictivo "
        "—partición temporal, SVM RBF `C=0.1` y umbral fijado por F2 en "
        "validación—: versión del artefacto, umbral, partición, filas de "
        "entrenamiento/validación/prueba, F2 y AP de validación, puntajes "
        "publicados, evidencias registradas, el instante del servidor y la "
        "bandera `puntajes_legibles`, que informa si hoy existe algún puntaje "
        "legible por el detalle de alerta. No publica datos por fila: ni "
        "maletas, ni puntajes individuales, ni umbrales de equipajes. Exige "
        "token de Supabase Auth; el operador y el presentador leen, el pasajero "
        "no tiene acceso. Sin ningún lote publicado responde 404."
    ),
    response_model=Sobre[MetricasModelo],
    responses=respuestas_de_error(*ERRORES),
)
def metricas_del_modelo(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConLectura,
) -> Any:
    """Sobre único con el ``datos`` de ``MetricasModelo`` o el error de §4.3."""

    try:
        _exigir_lectura(request, identidad)
        metricas = _consultar(request, identidad)
    except _Rechazo as rechazo:
        return rechazo.respuesta

    sobre = sobre_de_exito(
        datos=MetricasModelo.model_validate(metricas.como_dict()),
        recurso=RECURSO,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        # §4.2: la respuesta describe un lote publicado; el instante del lote
        # viaja en ``datos.calculado_en`` y no es un corte consultable.
        corte_utc=None,
        avisos=[],
    )
    # Solo aquí, con la lectura ya autorizada, se publica el validador (§4.2, §8).
    return respuesta_condicional(request, respuesta, sobre=sobre, autorizado=True)
