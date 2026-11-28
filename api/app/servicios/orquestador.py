"""Orquestador explícito del Copiloto de Equipaje (T36 · S6.2 · ``AGENT.md`` §5.2/§6.2).

El camino de pasajeros ya recorría cinco pasos repartidos en capas
—validación, canal, herramienta externa, recuperación y respuesta— pero nada
los nombraba ni los registraba. Este módulo los hace **explícitos y
auditables**, sin convertirse en un marco de trabajo: no define un motor, ni
un registro de plugins, ni un DSL. Son cinco pasos fijos, en el orden que fija
``AGENT.md``:

1. ``validar_peticion`` — la frontera pública de §5.2
   (:func:`app.servicios.copiloto_estado.validar_peticion_publica`): pregunta
   vacía o de más de 450 caracteres, dos o más códigos ``BAG-`` distintos, corte
   futuro o sin zona, el código de equipaje con la forma de §4.2 y un solo
   equipaje por consulta.
2. ``resolver_canal`` — las guardas de canal de §6.2
   (:func:`app.servicios.copiloto.evaluar_canal`). Si una guarda niega, la
   negativa segura gana: los pasos 3–5 se omiten y una pregunta rechazada
   **nunca** sale del despliegue.
3. ``clasificar_intencion`` — el proveedor opcional de §6.2 puntos 1–4
   (:mod:`app.servicios.clasificador`). Solo se consulta si la configuración lo
   permite: con el interruptor apagado, sin clave o con una URL base inválida el
   paso queda ``omitido`` y el modo sigue siendo ``ESTRUCTURADO``; si el
   proveedor falla el paso queda ``respaldo`` y la recuperación local sigue su
   curso. Nunca se llama con el almacén abierto.
4. ``recuperar_documento`` — la cita documental de §6.2
   (:func:`app.servicios.documentos.recuperar`), con el umbral ``0.24`` y el
   margen ``0.06`` de la capa commiteada. Sin cita defendible el paso queda
   ``negado``: no se cita, no se adivina.
5. ``componer_segmentos`` — ``datos`` de §5.2 con la composición pura ya
   commiteada (:func:`app.servicios.copiloto_estado.componer_respuesta_mixta`).
   Con una guarda activa no hay nada que componer —la negativa viene redactada
   por la propia guarda— y el paso queda ``omitido``.

**Por qué dos llamadas y no una.** La ruta tiene dos fronteras que no se pueden
mover sin cambiar el comportamiento observable: la validación (paso 1) ocurre
**antes** de tocar el almacén y el proveedor externo (paso 3) se consulta
**antes** de abrir la transacción, mientras que la composición (paso 5) necesita
el estado **ya autorizado y proyectado al corte**, que solo existe dentro de esa
transacción. Por eso :func:`orquestar_consulta` ejecuta los pasos 1–4 y devuelve
:class:`ConsultaOrquestada`, y :func:`componer_respuesta` ejecuta el paso 5 con
el estado que entrega la capa de permisos, devolviendo los ``datos`` y la traza
completa. Las dos funciones son el mismo orquestador: la traza siempre publica
los cinco pasos en orden.

**La traza.** :class:`Traza` es una tupla ordenada de :class:`Paso` con
``nombre``, ``resultado`` —catálogo cerrado: ``ejecutado``, ``omitido``,
``negado``, ``respaldo``— y un ``motivo`` corto. Ni el nombre ni el motivo se
construyen con datos de la petición: son constantes del módulo, así que la traza
**nunca** contiene la pregunta, tokens, identificadores de equipaje, datos de
contacto ni puntajes de la recuperación. La traza **no** viaja en la respuesta:
el sobre de §4.1 y los campos de §5.2 no cambian.

**Registro (seam añadido aquí).** El servicio no tenía ningún registro: el único
``logging`` del paquete era una nota en ``app/seguridad/limites.py``. Este módulo
añade el mínimo —un ``logging.getLogger`` de la biblioteca estándar, sin
dependencias nuevas y sin configurar el logger raíz— y registra **una** línea por
respuesta, con clave ``traza_id`` (§4.2), a nivel ``INFO`` en ``local`` y ``demo``
y a nivel ``DEBUG`` en ``produccion`` (:func:`nivel_de_registro`, con el
interruptor documentado :data:`VARIABLE_ENTORNO`; cualquier otro entorno, o su
ausencia, se comporta como ``local``). El registro es diagnóstico del despliegue:
no alimenta la respuesta ni el almacén.

Capa pura respecto al almacén: no abre conexiones, no escribe, no lee el reloj y
no habla HTTP. Su única salida es la que ya existía —el proveedor opcional de
§6.2, solo si está encendido— más la línea de registro.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

from app.servicios import clasificador
from app.servicios.copiloto import (
    MODO_CLASIFICADOR_EXTERNO,
    MODO_ESTRUCTURADO,
    MODO_RESPALDO_ESTRUCTURADO,
    Guarda,
    PeticionInvalida,
    codigos_equipaje,
    evaluar_canal,
)
from app.servicios.copiloto_estado import (
    componer_respuesta_mixta,
    validar_peticion_publica,
)
from app.servicios.documentos import BaseConocimiento, Recuperacion, recuperar
from app.servicios.estado import EstadoEquipaje

# ---------------------------------------------------------------------------
# Catálogo cerrado de pasos y resultados
# ---------------------------------------------------------------------------

#: Paso 1: frontera pública de §5.2.
PASO_VALIDACION = "validar_peticion"
#: Paso 2: guardas de canal de §6.2.
PASO_CANAL = "resolver_canal"
#: Paso 3: clasificador externo opcional de §6.2.
PASO_CLASIFICADOR = "clasificar_intencion"
#: Paso 4: recuperación documental de §6.2 (umbral y margen).
PASO_RECUPERACION = "recuperar_documento"
#: Paso 5: composición de los segmentos de §5.2.
PASO_COMPOSICION = "componer_segmentos"

#: Los cinco pasos, en el orden en que se ejecutan y se publican.
PASOS: tuple[str, ...] = (
    PASO_VALIDACION,
    PASO_CANAL,
    PASO_CLASIFICADOR,
    PASO_RECUPERACION,
    PASO_COMPOSICION,
)

#: El paso se ejecutó y su efecto está en la respuesta.
EJECUTADO = "ejecutado"
#: El paso no se ejecutó; ``motivo`` dice por qué.
OMITIDO = "omitido"
#: El paso se ejecutó y su resultado fue una negativa segura.
NEGADO = "negado"
#: El paso se intentó y falló; se siguió con la recuperación local.
RESPALDO = "respaldo"

#: Resultados admitidos por la traza: un catálogo cerrado, sin valores libres.
RESULTADOS: tuple[str, ...] = (EJECUTADO, OMITIDO, NEGADO, RESPALDO)

#: Motivos de la traza. Son **constantes**: nunca incorporan texto de la
#: petición, identificadores, tokens ni puntajes (solo el nombre de la guarda,
#: que es una etiqueta del catálogo de §6.2).
MOTIVO_VALIDACION = "petición válida del contrato"
MOTIVO_SIN_GUARDA = "ninguna guarda de canal aplica"
MOTIVO_GUARDA = "guarda de canal"
MOTIVO_PROVEEDOR_APAGADO = "proveedor apagado o sin configuración"
MOTIVO_PROVEEDOR_INVALIDO = "configuración del proveedor inválida"
MOTIVO_PROVEEDOR_EJECUTADO = "el proveedor eligió una clave del catálogo"
MOTIVO_PROVEEDOR_RESPALDO = (
    "el proveedor no eligió una clave del catálogo; se usa la recuperación local"
)
MOTIVO_CITA = "cita defendible dentro de umbral y margen"
MOTIVO_SIN_CITA = "sin cita defendible: no se alcanzó el umbral o el margen"
MOTIVO_SALTADO_POR_GUARDA = "la guarda de canal ya negó la pregunta"
MOTIVO_COMPUESTO = "segmentos compuestos según el contrato"
MOTIVO_NEGATIVA_COMPUESTA = "la guarda de canal ya compuso la negativa sin cita"

#: Motivos de la frontera pública, que viajan en ``error.detalle.motivo`` (§4.3).
MOTIVO_FORMATO = "formato"
MOTIVO_EQUIPAJE_DISTINTO = "equipaje_distinto"

#: Forma del código de equipaje de §4.2. La declara el contrato
#: (``app/contrato/copiloto.py``) y el servicio la repite aquí, como ya hacen
#: ``app/servicios/estado.py`` y ``app/servicios/rampa.py``, para que este módulo
#: se pueda importar sin el contrato HTTP (y sin ``pydantic``).
PATRON_EQUIPAJE = re.compile(r"^BAG-(?:\d{6}|9\d{12})$")

# ---------------------------------------------------------------------------
# Seam de registro
# ---------------------------------------------------------------------------

#: Nombre del registro del orquestador: la clave con la que se filtra la traza.
REGISTRO = "latam.equipaje.copiloto.orquestador"
#: Interruptor documentado del nivel de registro: ``ENTORNO`` (§3, despliegue).
VARIABLE_ENTORNO = "ENTORNO"
#: Único entorno que baja la traza a ``DEBUG``; el resto registra en ``INFO``.
ENTORNO_PRODUCCION = "produccion"
#: Nivel fuera de producción (``local``, ``demo`` y cualquier otro).
NIVEL_FUERA_DE_PRODUCCION = logging.INFO
#: Nivel en producción: la traza es diagnóstico fino, no ruido operativo.
NIVEL_PRODUCCION = logging.DEBUG
#: Marca de la traza cuando la ruta no tiene ``traza_id`` (solo en pruebas).
SIN_TRAZA = "-"

LOGGER = logging.getLogger(REGISTRO)


def nivel_de_registro(entorno: Mapping[str, str] | None = None) -> int:
    """Nivel del registro de la traza según ``ENTORNO`` (§3).

    ``produccion`` registra en ``DEBUG``; ``local``, ``demo`` y cualquier otro
    valor —también la variable ausente— registran en ``INFO``. Se lee del
    entorno recibido (o del proceso) en cada llamada, sin caché.
    """
    variables = os.environ if entorno is None else entorno
    crudo = variables.get(VARIABLE_ENTORNO) or "local"
    return (
        NIVEL_PRODUCCION
        if str(crudo).strip().lower() == ENTORNO_PRODUCCION
        else NIVEL_FUERA_DE_PRODUCCION
    )


def registrar_traza(
    traza: "Traza",
    *,
    traza_id: str | None = None,
    entorno: Mapping[str, str] | None = None,
) -> None:
    """Registra la traza completa, con clave ``traza_id`` (§4.2).

    Una sola línea por respuesta, al nivel que fija :func:`nivel_de_registro`.
    La línea lleva el ``traza_id`` y los cinco pasos con su resultado y motivo;
    no lleva la pregunta, tokens, identificadores ni puntajes, porque ninguno de
    esos valores entra en la traza.
    """
    LOGGER.log(
        nivel_de_registro(entorno),
        "copiloto.consultas traza_id=%s %s",
        traza_id or SIN_TRAZA,
        traza.como_texto(),
    )


# ---------------------------------------------------------------------------
# Traza
# ---------------------------------------------------------------------------


class ErrorOrquestacion(ValueError):
    """El orquestador recibió una entrada que no puede ejecutar.

    Es un error de programación del llamador (un paso fuera del catálogo, una
    fuente documental que no es un ``callable``), nunca una petición inválida del
    pasajero: no se traduce a ``PETICION_INVALIDA``.
    """


@dataclass(frozen=True)
class Paso:
    """Un paso de la orquestación: nombre, resultado y motivo corto."""

    nombre: str
    resultado: str
    motivo: str

    def __post_init__(self) -> None:
        if self.nombre not in PASOS:
            raise ErrorOrquestacion(f"paso {self.nombre!r} no pertenece a {list(PASOS)}")
        if self.resultado not in RESULTADOS:
            raise ErrorOrquestacion(
                f"resultado {self.resultado!r} no pertenece a {list(RESULTADOS)}"
            )

    def como_dict(self) -> dict[str, str]:
        return {
            "nombre": self.nombre,
            "resultado": self.resultado,
            "motivo": self.motivo,
        }


@dataclass(frozen=True)
class Traza:
    """Los pasos ordenados de una consulta, en el orden en que se ejecutaron."""

    pasos: tuple[Paso, ...]

    def como_dict(self) -> list[dict[str, str]]:
        return [paso.como_dict() for paso in self.pasos]

    def como_texto(self) -> str:
        return "; ".join(
            f"{indice}:{paso.nombre}={paso.resultado} ({paso.motivo})"
            for indice, paso in enumerate(self.pasos, start=1)
        )

    def __str__(self) -> str:  # pragma: no cover - comodidad de diagnóstico
        return self.como_texto()


# ---------------------------------------------------------------------------
# Pasos 1–4: se ejecutan antes de abrir el almacén
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConsultaOrquestada:
    """Pasos 1–4 ya ejecutados; falta el estado autorizado para el paso 5."""

    #: Pregunta ya validada y recortada por el paso 1 (§5.2).
    texto: str
    #: Código del equipaje ya validado por el paso 1 (§4.2).
    equipaje_id: str
    #: Modo de §5.2 decidido por los pasos 2 y 3.
    modo: str
    #: Guarda de canal que negó la pregunta, o ``None`` (paso 2).
    guarda: Guarda | None
    #: Cita documental elegida por el paso 4, o ``None`` si no hay cita.
    recuperacion: Recuperacion | None
    #: Base documental usada por los pasos 3, 4 y 5 (§6.2).
    base: BaseConocimiento
    #: Pasos 1–4, en orden. El paso 5 lo agrega :func:`componer_respuesta`.
    pasos: tuple[Paso, ...]
    #: ``traza_id`` de la petición (§4.2): la clave del registro.
    traza_id: str | None = None
    #: Entorno de la consulta: proveedor (§6.2) y nivel de registro.
    entorno: Mapping[str, str] | None = None

    def componer(self, estado: EstadoEquipaje) -> "RespuestaOrquestada":
        """Paso 5: compone ``datos`` con el estado ya autorizado y registra la traza."""

        return componer_respuesta(self, estado)


@dataclass(frozen=True)
class RespuestaOrquestada:
    """``datos`` de §5.2 y la traza completa de los cinco pasos."""

    datos: dict[str, Any]
    traza: Traza


def _clasificar(
    texto: str,
    base: BaseConocimiento,
    transporte: clasificador.Transporte | None,
    entorno: Mapping[str, str] | None,
) -> tuple[str, Paso]:
    """Paso 3: consulta el proveedor **solo** si la configuración lo permite.

    Devuelve el modo publicado de §5.2 y el paso con su resultado. Con el
    interruptor apagado, sin clave o con una URL base inválida no se construye
    ningún cliente y el modo es ``ESTRUCTURADO`` —exactamente el de hoy—; una
    respuesta inválida, un ``no 2xx``, un timeout o un fallo de transporte dan
    ``RESPALDO_ESTRUCTURADO`` y el motivo del proveedor **no** se registra: la
    traza solo dice que no eligió una clave y que se sigue con la recuperación
    local.
    """
    try:
        configuracion = clasificador.leer_configuracion(entorno)
    except clasificador.ErrorConfiguracionClasificador:
        return MODO_ESTRUCTURADO, Paso(
            PASO_CLASIFICADOR, OMITIDO, MOTIVO_PROVEEDOR_INVALIDO
        )
    if configuracion is None:
        return MODO_ESTRUCTURADO, Paso(
            PASO_CLASIFICADOR, OMITIDO, MOTIVO_PROVEEDOR_APAGADO
        )
    resultado = clasificador.clasificar(
        texto, base, entorno=entorno, transporte=transporte
    )
    if resultado.modo == MODO_CLASIFICADOR_EXTERNO:
        return resultado.modo, Paso(
            PASO_CLASIFICADOR, EJECUTADO, MOTIVO_PROVEEDOR_EJECUTADO
        )
    if resultado.modo == MODO_RESPALDO_ESTRUCTURADO:
        return resultado.modo, Paso(
            PASO_CLASIFICADOR, RESPALDO, MOTIVO_PROVEEDOR_RESPALDO
        )
    return MODO_ESTRUCTURADO, Paso(
        PASO_CLASIFICADOR, OMITIDO, MOTIVO_PROVEEDOR_APAGADO
    )


def orquestar_consulta(
    *,
    pregunta: object,
    equipaje_id: object,
    base_documental: Callable[[], BaseConocimiento],
    corte_utc: datetime | None = None,
    transporte: clasificador.Transporte | None = None,
    entorno: Mapping[str, str] | None = None,
    traza_id: str | None = None,
) -> ConsultaOrquestada:
    """Ejecuta los pasos 1–4 de la consulta del Copiloto (§5.2, §6.2).

    Las entradas son las **ya autorizadas** por las capas anteriores: la
    pregunta y el código del equipaje del cuerpo de §5.2, el corte solicitado y
    una fuente para la base documental local. ``base_documental`` es un
    ``callable`` porque la base se pide en el paso 3, **después** de validar: un
    rechazo de §5.2 no depende de que la base esté disponible.

    Levanta :class:`~app.servicios.copiloto.PeticionInvalida` cuando la petición
    no cumple §5.2 (con ``campo`` y ``motivo``, nunca la pregunta) y deja la
    base documental tal como estaba. No abre el almacén, no escribe y no lee el
    reloj.
    """
    if not callable(base_documental):
        raise ErrorOrquestacion(
            "base_documental: se esperaba la fuente de la base documental (§6.2)."
        )

    # Paso 1 · validación de §5.2, antes de tocar cualquier otra cosa.
    texto = validar_peticion_publica(pregunta, corte_utc=corte_utc)
    if not isinstance(equipaje_id, str) or PATRON_EQUIPAJE.fullmatch(equipaje_id) is None:
        raise PeticionInvalida("equipaje_id", MOTIVO_FORMATO)
    codigos = codigos_equipaje(texto)
    if codigos and codigos[0] != equipaje_id:
        raise PeticionInvalida("pregunta", MOTIVO_EQUIPAJE_DISTINTO)
    pasos: list[Paso] = [Paso(PASO_VALIDACION, EJECUTADO, MOTIVO_VALIDACION)]

    # La base local aprobada (§6.2) alimenta los pasos 3, 4 y 5.
    base = base_documental()

    # Paso 2 · guardas de canal: la negativa segura gana y salta el resto.
    guarda = evaluar_canal(texto)
    if guarda is not None:
        pasos.append(
            Paso(PASO_CANAL, NEGADO, f"{MOTIVO_GUARDA}: {guarda.guarda}")
        )
        for nombre in (PASO_CLASIFICADOR, PASO_RECUPERACION):
            pasos.append(Paso(nombre, OMITIDO, MOTIVO_SALTADO_POR_GUARDA))
        return ConsultaOrquestada(
            texto=texto,
            equipaje_id=equipaje_id,
            modo=MODO_ESTRUCTURADO,
            guarda=guarda,
            recuperacion=None,
            base=base,
            pasos=tuple(pasos),
            traza_id=traza_id,
            entorno=entorno,
        )
    pasos.append(Paso(PASO_CANAL, EJECUTADO, MOTIVO_SIN_GUARDA))

    # Paso 3 · proveedor externo opcional, solo si la configuración lo permite.
    modo, paso_clasificador = _clasificar(texto, base, transporte, entorno)
    pasos.append(paso_clasificador)

    # Paso 4 · cita documental con el umbral y el margen del contrato.
    recuperacion = recuperar(base, texto)
    pasos.append(
        Paso(
            PASO_RECUPERACION,
            EJECUTADO if recuperacion is not None else NEGADO,
            MOTIVO_CITA if recuperacion is not None else MOTIVO_SIN_CITA,
        )
    )
    return ConsultaOrquestada(
        texto=texto,
        equipaje_id=equipaje_id,
        modo=modo,
        guarda=None,
        recuperacion=recuperacion,
        base=base,
        pasos=tuple(pasos),
        traza_id=traza_id,
        entorno=entorno,
    )


# ---------------------------------------------------------------------------
# Paso 5: composición con el estado ya autorizado, y registro de la traza
# ---------------------------------------------------------------------------


def _datos_de_la_negativa(
    guarda: Guarda, estado: EstadoEquipaje, modo: str
) -> dict[str, Any]:
    """``datos`` de §5.2 con la negativa que la guarda ya trae redactada.

    La guarda es la autoridad del texto y de la intención (§6.2); aquí solo se
    le da la forma de la respuesta, con el corte del estado autorizado.
    """
    return {
        "intencion": guarda.intencion,
        "corte_utc": estado.corte_utc,
        "requiere_humano": guarda.requiere_humano,
        "segmentos": [guarda.segmento()],
        "modo": modo,
    }


def componer_respuesta(
    consulta: ConsultaOrquestada, estado: EstadoEquipaje
) -> RespuestaOrquestada:
    """Paso 5: compone ``datos`` de §5.2 y devuelve la traza completa.

    ``estado`` es la proyección **ya autorizada y proyectada al corte** del
    equipaje de la consulta, tal como la entrega la capa de permisos. Sin guarda
    activa la composición es la de la capa pura ya commiteada
    (:func:`app.servicios.copiloto_estado.componer_respuesta_mixta`), así que el
    sobre de §4.1 y los campos de §5.2 no cambian; con una guarda activa la
    negativa viene redactada por ella y el paso queda ``omitido``.

    Registra la traza completa una sola vez, con ``traza_id``, al nivel del
    entorno, y devuelve los ``datos`` que la ruta entrega al almacén.
    """
    if consulta.guarda is not None:
        datos = _datos_de_la_negativa(consulta.guarda, estado, consulta.modo)
        paso = Paso(PASO_COMPOSICION, OMITIDO, MOTIVO_NEGATIVA_COMPUESTA)
    else:
        compuesta = componer_respuesta_mixta(
            consulta.base,
            consulta.texto,
            equipaje_id=consulta.equipaje_id,
            estado=estado,
            modo=consulta.modo,
        )
        datos = {
            "intencion": compuesta.intencion,
            "corte_utc": estado.corte_utc,
            "requiere_humano": compuesta.requiere_humano,
            "segmentos": [dict(segmento) for segmento in compuesta.segmentos],
            "modo": compuesta.modo,
        }
        paso = Paso(PASO_COMPOSICION, EJECUTADO, MOTIVO_COMPUESTO)

    traza = Traza(pasos=(*consulta.pasos, paso))
    registrar_traza(traza, traza_id=consulta.traza_id, entorno=consulta.entorno)
    return RespuestaOrquestada(datos=datos, traza=traza)


__all__ = [
    "ConsultaOrquestada",
    "EJECUTADO",
    "ENTORNO_PRODUCCION",
    "ErrorOrquestacion",
    "MOTIVO_CITA",
    "MOTIVO_COMPUESTO",
    "MOTIVO_EQUIPAJE_DISTINTO",
    "MOTIVO_FORMATO",
    "MOTIVO_GUARDA",
    "MOTIVO_NEGATIVA_COMPUESTA",
    "MOTIVO_PROVEEDOR_APAGADO",
    "MOTIVO_PROVEEDOR_EJECUTADO",
    "MOTIVO_PROVEEDOR_INVALIDO",
    "MOTIVO_PROVEEDOR_RESPALDO",
    "MOTIVO_SALTADO_POR_GUARDA",
    "MOTIVO_SIN_CITA",
    "MOTIVO_SIN_GUARDA",
    "MOTIVO_VALIDACION",
    "NEGADO",
    "NIVEL_FUERA_DE_PRODUCCION",
    "NIVEL_PRODUCCION",
    "OMITIDO",
    "PASOS",
    "PASO_CANAL",
    "PASO_CLASIFICADOR",
    "PASO_COMPOSICION",
    "PASO_RECUPERACION",
    "PASO_VALIDACION",
    "PATRON_EQUIPAJE",
    "Paso",
    "REGISTRO",
    "RESPALDO",
    "RESULTADOS",
    "RespuestaOrquestada",
    "SIN_TRAZA",
    "Traza",
    "VARIABLE_ENTORNO",
    "componer_respuesta",
    "nivel_de_registro",
    "orquestar_consulta",
    "registrar_traza",
]
