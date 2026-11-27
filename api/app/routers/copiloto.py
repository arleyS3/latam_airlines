"""``POST /api/v1/copiloto/consultas`` (T12 · S3·S5·S8 · §5.2/§6.2/§8).

Ruta que **enchufa** las piezas ya commiteadas en lugar de reimplementarlas.
Se publica desde ``app/main.py`` bajo el prefijo ``/api/v1`` (:data:`RUTA`) y
``app.state.recursos`` la registra con :data:`RECURSO`, así que el recurso
viaja en ``meta.recurso`` también en los errores de la guarda.

Orden de la petición, que la suite verifica:

1. **Cabecera y cuerpo antes de tocar el almacén.** ``Idempotency-Key`` se
   valida con ``app.contrato.idempotencia`` (UUID canónico, §4.2) y el cuerpo
   con la frontera pública commiteada de §5.2
   (``app.servicios.copiloto_estado.validar_peticion_publica``): pregunta vacía
   o de más de 450 caracteres, dos o más códigos ``BAG-`` distintos, corte
   futuro o sin zona. Además el ``equipaje_id`` tiene que cumplir
   ``BAG-\\d{6}`` y, si la pregunta nombra un código, tiene que ser **el mismo**
   equipaje: una consulta habla de un solo equipaje explícito. Esa frontera ya
   no vive aquí: la ejecuta el **paso 1** de
   ``app.servicios.orquestador.orquestar_consulta``, que la ruta invoca antes de
   pedir el pool —así un ``400`` no abre conexión ni construye el repositorio—
   y cuyo rechazo (``PeticionInvalida``) se traduce aquí a
   ``PETICION_INVALIDA``.
2. **Autorización antes de consultar.** ``app.seguridad.dependencia`` verifica
   el JWT y entrega la ``Identidad`` construida solo desde ``app_metadata``
   (§8); el repositorio rechaza al ``presentador``, al ``operador`` sin
   aeropuerto y al sujeto que no es un UUID **antes** de abrir la conexión. La
   ruta declara el alias limitado ``IdentidadConCopiloto`` de
   ``app.seguridad.limites_http``: el JWT se verifica primero y solo después se
   cobra el **cubo propio de Copiloto** (60/min por usuario, §8), así que un
   ``401`` no consume cupo y este cubo nunca gasta ni libera el de lectura.
3. **Una transacción.** ``app.db.copiloto.RepositorioCopiloto`` lee el estado al
   corte con las políticas commiteadas, compone la respuesta mixta con la capa
   pura de §6.2 y registra la consulta con ``public.registrar_consulta`` en la
   **misma** transacción, con la huella canónica de
   ``app.contrato.idempotencia.huella_del_cuerpo``. No hay un segundo almacén:
   la función SQL es la única autoridad de la clave.
4. **Sobre único.** ``Sobre[ConsultaCopiloto]`` con ``meta.recurso``
   ``copiloto.consultas``, el corte efectivo en ``meta.corte_utc`` y el aviso
   ``RESPUESTA_MIXTA`` cuando la respuesta combina estado y procedimiento.

La composición usa **solo** el JSON local aprobado
(``datasets/agentes/base_conocimiento.json``, cargado una vez por app con
``app.servicios.documentos.cargar_base_conocimiento``) y los escaneos
confirmados del equipaje ya autorizado: no hay texto de contacto generado y la
pregunta cruda nunca se publica ni se almacena (§8: «Nunca … la pregunta cruda
del pasajero»).

**Orquestador explícito de los cinco pasos (T36 · S6.2).** Los pasos que esta
ruta siempre recorrió están ahora nombrados, ordenados y registrados por
``app.servicios.orquestador``, sin cambiar la respuesta: **1** validar la
petición, **2** resolver el canal y omitir el resto si una guarda niega, **3**
consultar el clasificador externo solo si la configuración lo permite, **4**
recuperar el documento y evaluar umbral y margen, **5** componer los segmentos.
``orquestar_consulta`` ejecuta los pasos 1–4 fuera de la transacción y
``ConsultaOrquestada.componer`` ejecuta el paso 5 con el estado ya autorizado,
que es lo único que no existe antes de abrir el almacén. La traza resultante
—nombre, resultado y motivo de cada paso— se registra por ``traza_id`` en el
seam de ``logging`` del orquestador (``INFO`` en ``local``/``demo``, ``DEBUG`` en
``produccion``) y **nunca** viaja en el cuerpo: el sobre de §4.1 y los campos de
§5.2 no cambian.

**Clasificador externo opcional y apagado por defecto** (§6.2 puntos 1–4).
``app.servicios.clasificador`` lee su configuración **solo** del entorno
(``COPILOTO_CLASIFICADOR`` y las variables ``OPENCODE_GO_*``) y solo se consulta
si el proveedor está encendido. ``modo`` es, entonces, honesto: ``ESTRUCTURADO``
cuando el proveedor está apagado, falta su configuración o su URL base no es
válida —el servicio responde exactamente como hoy y no se construye ningún
cliente—; ``CLASIFICADOR_EXTERNO`` solo cuando el proveedor contestó una clave
del catálogo cerrado; ``RESPALDO_ESTRUCTURADO`` en cualquier fallo —estado no
``2xx``, JSON roto, clave fuera del catálogo, timeout o transporte caído— y la
recuperación TF-IDF local sigue su curso, sin excepción hacia el cliente y sin
cachear el fallo. La llamada al proveedor ocurre **antes** de abrir la
transacción (nunca con el almacén abierto) y **después** de las guardas de canal:
una pregunta que una guarda ya rechazó no se envía a nadie. Lo único que sale
del despliegue es la pregunta —ya validada y con los códigos ``BAG-``/``ALT-``/
``VUE-``/``CON-``, los correos y los teléfonos enmascarados— más el catálogo
cerrado; nunca el estado del equipaje, el corte, la identidad del llamador ni la
clave del proveedor. Las pruebas inyectan un transporte falso en
``app.state.transporte_clasificador`` (:data:`ATRIBUTO_TRANSPORTE`): no hay
sockets de proveedor ni credenciales reales.

Registro obligatorio de toda respuesta. ``006_consultas.sql`` y su reemplazo
aditivo ``009_consulta_fuente_opcional.sql`` admiten la forma que la composición
de §6.2 produce, incluidas las respuestas **sin cita** (guardas de canal y
«Actualización pendiente»), así que **todo** ``200`` queda registrado y publica
un ``consulta_id`` real, con repetición idempotente reconocida por la misma
clave (``idempotente: true``). La ruta ya no conoce un camino sin registro: un
rechazo del almacén sale del catálogo de §4.3 y nunca como ``consulta_id:
null``.

``POST`` no publica ``ETag`` ni responde ``304``: el validador de caché es de
``GET`` (§4.2). ``X-Traza-Id`` viaja igual que en las demás rutas.

``import app.main`` no arrastra ``psycopg``: el repositorio y el pool se
importan dentro del manejador.
"""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Optional

from fastapi import APIRouter, Header, Request, Response

from app.contrato.copiloto import ConsultaCopiloto, SolicitudConsulta
from app.contrato.errores import respuesta_de_error, respuestas_de_error
from app.contrato.idempotencia import (
    CABECERA,
    MOTIVO_CUERPO_DISTINTO,
    RechazoDeIdempotencia,
    clave_de_idempotencia,
    huella_del_cuerpo,
    respuesta_de_rechazo,
)
from app.contrato.modelos import CodigoError
from app.contrato.sobre import (
    Aviso,
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)
from app.seguridad.limites_http import IdentidadConCopiloto
from app.servicios import orquestador
from app.servicios.copiloto import PeticionInvalida
from app.servicios.documentos import (
    RUTA_CATALOGO_POR_OMISION,
    ErrorBaseConocimiento,
    cargar_base_conocimiento,
)

#: Ruta relativa; se publica bajo el prefijo ``/api/v1`` al incluir el router.
RUTA = "/copiloto/consultas"
#: ``meta.recurso`` de la ruta (§4.2).
RECURSO = "copiloto.consultas"
#: ``meta.origen``: la respuesta sale del almacén (§4.2).
ORIGEN: Origen = "postgres"
#: Versión de la semilla importada que el sobre informa (§4.2).
VERSION_DATOS = "semilla-2026-11-18"
#: Atributo de ``app.state`` donde queda la base documental ya cargada.
ATRIBUTO_BASE = "base_conocimiento"
#: Atributo de ``app.state`` con el transporte del clasificador (§6.2).
#: Existe para que las pruebas inyecten un transporte falso: en producción no
#: se define y el clasificador usa su transporte HTTP de biblioteca estándar.
ATRIBUTO_TRANSPORTE = "transporte_clasificador"
#: Catálogo versionado del Copiloto (§6.2: ``base_conocimiento.json``).
#: La ruta la resuelve el lector (`app.servicios.documentos`), no el router: con
#: almacén configurado no se abre, y sin él es el archivo por omisión.
RUTA_BASE_CONOCIMIENTO = RUTA_CATALOGO_POR_OMISION

#: Aviso de la respuesta mixta (§5.2, texto exacto).
AVISO_RESPUESTA_MIXTA = Aviso(
    codigo="RESPUESTA_MIXTA",
    nivel="info",
    mensaje="La respuesta combina estado confirmado y procedimiento documental.",
)

#: Cerrojo del arranque perezoso de la base documental. La primera petición
#: carga el catálogo y las concurrentes esperan a que esté: sin él, cuatro
#: peticiones simultáneas abren cuatro conexiones para el mismo resultado.
_CANDADO = threading.Lock()

router = APIRouter(tags=["copiloto"])


def _base_documental(app: Any) -> Any:
    """Base de conocimiento de la app, cargada una sola vez (§6.2).

    Se guarda en ``app.state`` para que la primera petición la cargue y las
    siguientes la reutilicen; las pruebas pueden inyectar la suya. La fuente la
    decide el lector: el almacén si hay ``DATABASE_URL`` y, solo sin él, el
    archivo versionado. Su error de carga es un fallo de despliegue.

    Doble comprobación con cerrojo, igual que ``app/db/pool.py``: la primera
    petición construye y las concurrentes esperan y reutilizan, sin abrir una
    conexión cada una.
    """

    base = getattr(app.state, ATRIBUTO_BASE, None)
    if base is not None:
        return base
    with _CANDADO:
        base = getattr(app.state, ATRIBUTO_BASE, None)
        if base is None:
            base = cargar_base_conocimiento()
            setattr(app.state, ATRIBUTO_BASE, base)
        return base


def _detalle_ruta(request: Request) -> dict[str, Any]:
    """``detalle`` de un fallo de dependencia: solo la ruta pedida (§4.3)."""

    return {"ruta": request.url.path}


def _transporte_del_clasificador(app: Any) -> Any:
    """Transporte inyectado del clasificador, o ``None`` para el de producción."""

    return getattr(app.state, ATRIBUTO_TRANSPORTE, None)


def _composicion(orquestada: Any) -> Any:
    """Paso 5 del orquestador: ``datos`` de §5.2 con el estado ya autorizado.

    Devuelve el ``datos`` **sin** ``consulta_id`` ni ``idempotente``: son los
    campos que fija ``registrar_consulta`` y la forma exacta que exige
    ``consulta_snapshot_seguro``. El corte declarado es el del estado
    proyectado, que es el mismo ``request.corte_utc`` de la transacción. Los
    pasos 1–4 ya se ejecutaron **fuera** de la transacción: esta composición no
    abre red ni lectura adicional, y registra la traza completa una sola vez.
    """

    def componer(estado: Any) -> dict[str, Any]:
        return orquestada.componer(estado).datos

    return componer


def _avisos(datos: ConsultaCopiloto) -> list[Aviso]:
    """Avisos del sobre: ``RESPUESTA_MIXTA`` solo cuando la respuesta lo es."""

    return [AVISO_RESPUESTA_MIXTA] if datos.intencion == "MIXTA" else []


@router.post(
    RUTA,
    summary="Consulta el Copiloto de Equipaje",
    description=(
        "Responde una pregunta de pasajero con una **respuesta mixta** por "
        "segmentos: el estado confirmado del equipaje al corte y el "
        "procedimiento documental citado del catálogo local. Exige token de "
        "Supabase Auth (pasajero sobre su equipaje, operador sobre el de su "
        "aeropuerto) y `Idempotency-Key` (UUID): repetir la clave devuelve el "
        "mismo `datos` con `idempotente: true`; otra carga con la misma clave "
        "es `409 CONFLICTO_IDEMPOTENCIA`."
    ),
    response_model=Sobre[ConsultaCopiloto],
    responses=respuestas_de_error(
        CodigoError.PETICION_INVALIDA,
        CodigoError.NO_AUTENTICADO,
        CodigoError.SIN_PERMISO,
        CodigoError.CONFLICTO_IDEMPOTENCIA,
        CodigoError.LIMITE_EXCEDIDO,
        CodigoError.DEPENDENCIA_NO_DISPONIBLE,
        CodigoError.ERROR_INTERNO,
    ),
)
def consulta_del_copiloto(
    request: Request,
    respuesta: Response,
    identidad: IdentidadConCopiloto,
    cuerpo: SolicitudConsulta,
    clave_idempotencia: Optional[str] = Header(
        default=None,
        alias=CABECERA,
        description=(
            "UUID de idempotencia de la mutación (§4.2). Repetir la clave "
            "devuelve el mismo `datos` con `idempotente: true`."
        ),
    ),
) -> Any:
    """Sobre único con la respuesta mixta o el error del catálogo de §4.3."""

    # Import local: ``import app.main`` y ``import app.routers.copiloto`` no
    # arrastran el driver de Postgres.
    from app.db import copiloto as repositorio
    from app.db import pool

    try:
        clave = clave_de_idempotencia(clave_idempotencia)
        # Pasos 1–4 del orquestador (T36): validación de §5.2, guardas de canal,
        # proveedor opcional y recuperación documental, en ese orden y antes de
        # abrir el almacén. El paso 5 compone con el estado ya autorizado.
        orquestada = orquestador.orquestar_consulta(
            pregunta=cuerpo.pregunta,
            equipaje_id=cuerpo.equipaje_id,
            corte_utc=cuerpo.corte_utc,
            base_documental=lambda: _base_documental(request.app),
            transporte=_transporte_del_clasificador(request.app),
            traza_id=traza_de_la_peticion(request),
        )
        huella = huella_del_cuerpo(cuerpo)
        resultado = repositorio.RepositorioCopiloto(
            pool.abrir_conexiones(request.app)
        ).registrar(
            identidad,
            clave=clave,
            huella=huella,
            equipaje_id=orquestada.equipaje_id,
            canal=cuerpo.canal,
            componer=_composicion(orquestada),
            corte_solicitado=cuerpo.corte_utc,
        )
    except RechazoDeIdempotencia as rechazo:
        return respuesta_de_rechazo(request, rechazo)
    except PeticionInvalida as invalida:
        return respuesta_de_error(
            request, CodigoError.PETICION_INVALIDA, invalida.detalle
        )
    except repositorio.ErrorPeticion as invalida:
        return respuesta_de_error(
            request,
            CodigoError.PETICION_INVALIDA,
            {"campo": invalida.campo, "motivo": invalida.motivo},
        )
    except (repositorio.ErrorRol, repositorio.ErrorNoVisible):
        # Mismo cuerpo para el equipaje ajeno y el inexistente (§5.1, §8).
        return respuesta_de_error(
            request, CodigoError.SIN_PERMISO, {"rol": identidad.rol}
        )
    except repositorio.ErrorNoAutenticado:
        return respuesta_de_error(
            request,
            CodigoError.NO_AUTENTICADO,
            {"campo": "authorization", "motivo": "sin_identidad"},
        )
    except repositorio.ErrorConflictoIdempotencia:
        return respuesta_de_error(
            request,
            CodigoError.CONFLICTO_IDEMPOTENCIA,
            {"campo": CABECERA, "motivo": MOTIVO_CUERPO_DISTINTO},
        )
    except (ErrorBaseConocimiento, pool.ErrorAlmacen):
        return respuesta_de_error(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        )
    except repositorio.ErrorConfiguracionRepositorio:
        return respuesta_de_error(
            request, CodigoError.DEPENDENCIA_NO_DISPONIBLE, _detalle_ruta(request)
        )

    datos = ConsultaCopiloto.model_validate(resultado.datos)
    sobre = sobre_de_exito(
        datos=datos,
        recurso=RECURSO,
        traza_id=traza_de_la_peticion(request),
        origen=ORIGEN,
        version_datos=VERSION_DATOS,
        corte_utc=datos.corte_utc,
        avisos=_avisos(datos),
    )
    # POST no emite ETag (§4.2); el identificador de traza sí viaja siempre.
    respuesta.headers["X-Traza-Id"] = sobre.meta.traza_id
    return sobre
