"""Detalle de alerta de rampa: composición pura del ``datos`` de §5.4 (T08 · S7).

Implementa ``GET /api/v1/rampa/alertas/{id}`` como **capa pura**: no habla SQL,
no usa HTTP, no autentica, no autoriza, no lee el reloj y no infiere nada. El
llamador entrega (a) un registro de alerta **ya autorizado** por la capa de
permisos y (b) un grafo A* **inyectado**; esta capa solo compone el ``datos``
con los nombres, el orden y los formatos del contrato (§4.1, §5.4, §9).

Reglas aplicadas, todas de ``AGENT.md``:

- **La ruta no se recalcula**: se pide a :mod:`app.servicios.centinela`
  (``A*`` sobre ``nodos.csv`` + ``conexiones.csv``, §6.1). Esta capa no
  reimplementa la búsqueda ni la heurística; reutiliza ``Ruta`` tal como la
  publica el Centinela, incluido su redondeo a 3 decimales.
- **``ruta`` puede ser ``null``** cuando el último nodo confirmado y el destino
  de verificación no comparten aeropuerto (o no hay camino activo): el contrato
  lo tipa ``| null`` y §6.1 lo acompaña del aviso ``SIN_RUTA_INTERNA``. Se usa
  el ``aviso`` que devolvió el Centinela, no una copia local.
- **``nodo_objetivo`` es destino de verificación, no ubicación de la maleta**
  (§2). Por eso el texto operativo de verificación de §5.4 se publica como
  aviso ``DESTINO_DE_VERIFICACION`` (``nivel: atencion``) **solo** cuando hay
  ruta: el mensaje habla del «último paso», y sin ruta ese paso no existe. En la
  variante ``ruta: null`` el aviso ``SIN_RUTA_INTERNA`` conserva ese mismo
  significado operativo (destino de verificación + confirmación a cargo del
  personal de rampa) sin afirmar pérdida, ubicación ni responsabilidad.
- **``confirmacion_requerida`` es ``true``** en ambas variantes (§5.4, §9): la
  revisión la ordena y la confirma el operador.
- **``motivo`` explica la alerta en lenguaje operativo** (T32 · S3): una sola
  frase construida con **datos** —las horas del hecho y de la alerta en UTC y,
  cuando la zona importa, ``nombre_zona``— más ``referencia_utc`` (el instante
  que mira la regla) y ``minutos`` transcurridos hasta la alerta. El texto
  **nunca** cita catálogos internos (``tipo_alerta``), identificadores
  (``alerta_id``, ``equipaje_id``, ``evento_id``, ``nodo_id``) ni conceptos SQL:
  un tipo desconocido —o la falta de la referencia que la frase necesita—
  degrada a una frase neutral que no inventa significado.
- **``antiguedad_min``** publica los minutos completos entre
  ``fecha_alerta_utc`` y el corte efectivo de la petición, nunca negativos: una
  alerta recién emitida vale ``0``. El corte lo aporta el repositorio con
  :class:`AlertaAutorizada` (``seguridad.corte_utc()`` en la misma transacción);
  esta capa no lee el reloj.
- **``riesgo`` publica solo la variante ``disponible: false``** con su
  ``motivo``: esta unidad no calcula ni infiere puntajes, y la variante
  ``disponible: true`` con SVM RBF queda para ``T16`` (§6.1). La forma del
  sobre no cambia entre variantes (§5.4).
- **El registro ya autorizado se valida** contra los catálogos y formatos de
  §2/§5.4 (``alerta_id``, ``equipaje_id``, ``vuelo_id``, ``aeropuerto``,
  ``tipo_alerta``, ``prioridad``, ``estado_alerta`` y fechas UTC con zona): un
  registro incoherente es un error explícito (:class:`ErrorDetalle`), nunca un
  detalle a medias. Un nodo que no existe en el grafo inyectado propaga
  ``centinela.NodoDesconocido``: es un defecto de datos, no de la petición.

Formato de salida: ISO-8601 UTC con sufijo ``Z`` y precisión de segundos
(§4.2) mediante :func:`app.servicios.estado.formatear_utc`, reutilizado para no
duplicar la regla.

Quedan fuera de esta unidad —son de la ruta, no de la composición— el listado
``GET /api/v1/rampa/alertas``, la autenticación/autorización por rol y
aeropuerto (§8), la consulta a Postgres, el sobre ``Sobre[T]`` con su ``meta``,
los códigos de error HTTP (``NO_ENCONTRADO``, ``SIN_PERMISO``), el ``ETag`` y el
puntaje de riesgo persistido de ``T16``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from app.servicios.centinela import (
    # El código de aviso ``SIN_RUTA_INTERNA`` se reexporta desde el Centinela:
    # el catálogo es uno solo y esta capa no lo copia.
    AVISO_SIN_RUTA_INTERNA,
    Grafo,
    Ruta,
    buscar_ruta,
)
from app.servicios.estado import formatear_utc

#: ``avisos[].nivel`` de §4.2: los avisos de esta ruta son informativos de riesgo
#: operativo, por eso usan ``atencion``.
NIVEL_ATENCION = "atencion"

#: Aviso de §5.4: el destino es de verificación, no una ubicación confirmada.
AVISO_DESTINO_DE_VERIFICACION = "DESTINO_DE_VERIFICACION"

#: Texto literal de §5.4 para el aviso de verificación operativa.
MENSAJE_DESTINO_DE_VERIFICACION = (
    "El último paso es un destino de verificación; la confirmación corresponde "
    "al personal de rampa."
)

#: Aviso de §6.1 cuando no hay ruta interna calculable (``ruta: null``).
#: (El código vive en ``app.servicios.centinela`` y se reexporta sin copiarlo.)

#: Texto del aviso sin ruta: mismo significado operativo que §5.4 (destino de
#: verificación + confirmación del personal de rampa) sin afirmar pérdida ni
#: ubicación (§2), porque sin ruta no hay «último paso» que describir.
MENSAJE_SIN_RUTA_INTERNA = (
    "No hay una ruta interna calculable entre el último nodo confirmado y el "
    "destino de verificación; la confirmación de la entrega corresponde al "
    "personal de rampa."
)

#: ``riesgo.motivo`` de la variante ``disponible: false`` del ejemplo de §5.4.
RIESGO_NO_DISPONIBLE_MOTIVO = "La predicción no estaba disponible al corte de la alerta."

#: §5.4/§9: ``confirmacion_requerida`` es literalmente ``true``.
CONFIRMACION_REQUERIDA = True

#: Catálogo cerrado de ``aeropuerto`` (§2).
AEROPUERTOS = ("SCL", "LIM")

#: Catálogo cerrado de ``tipo_alerta`` (§2).
TIPOS_ALERTA = ("CARGA_SIN_ESCANEO", "ENTREGA_NO_CONFIRMADA")

#: Catálogo cerrado de ``prioridad`` (§2).
PRIORIDADES = ("ALTA", "MEDIA")

#: Catálogo cerrado de ``estado_alerta`` (§2).
#:
#: ``PENDIENTE_REVISION`` es el valor inicial; ``EN_REVISION`` es el estado de
#: una alerta escalada y ``CONFIRMADA``/``RECHAZADA`` los terminales. El catálogo
#: es el mismo de ``app.contrato.rampa`` y de ``011_decision_alerta.sql``: una
#: alerta ya decidida sigue siendo un registro válido para el listado y el
#: detalle, que publican su valor actual.
ESTADOS_ALERTA = ("PENDIENTE_REVISION", "EN_REVISION", "CONFIRMADA", "RECHAZADA")

#: Nombres y orden de las claves del ``datos`` de §5.4.
CAMPOS_DETALLE: tuple[str, ...] = (
    "alerta_id",
    "aeropuerto",
    "tipo_alerta",
    "prioridad",
    "estado_alerta",
    "fecha_alerta_utc",
    "equipaje_id",
    "vuelo_id",
    "ultimo_nodo_confirmado",
    "nodo_objetivo",
    "ruta",
    "riesgo",
    "confirmacion_requerida",
    "motivo",
    "antiguedad_min",
)

#: Texto neutral del ``motivo``: se usa cuando el tipo no tiene regla conocida o
#: falta la referencia que la frase necesita. No nombra catálogos ni inventa
#: significado; solo informa el instante de la alerta y a quién corresponde.
PLANTILLA_MOTIVO_NEUTRAL = (
    "Alerta registrada a las {hora} UTC; la revisión corresponde al personal de "
    "rampa."
)

_PATRON_ALERTA = re.compile(r"^ALT-(?:\d{5}|9\d{12})$")
_PATRON_EQUIPAJE = re.compile(r"^BAG-(?:\d{6}|9\d{12})$")
_PATRON_VUELO = re.compile(r"^VUE-(?:\d{4}|9\d{10})$")


class ErrorDetalle(ValueError):
    """El registro de alerta no es un registro ya autorizado y válido (§2/§5.4)."""


def _verificar_identificador(valor: object, patron: re.Pattern[str], campo: str) -> str:
    if not isinstance(valor, str) or not patron.match(valor):
        raise ErrorDetalle(f"{campo}: {valor!r} no cumple {patron.pattern} (§4.2).")
    return valor


def _verificar_catalogo(valor: object, catalogo: tuple[str, ...], campo: str) -> str:
    if valor not in catalogo:
        raise ErrorDetalle(f"{campo}: {valor!r} no está en {catalogo!r} (§2).")
    return str(valor)


def _verificar_nodo(valor: object, campo: str) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorDetalle(f"{campo}: no puede estar vacío.")
    return valor


def _verificar_instante(valor: object, campo: str) -> datetime:
    if not isinstance(valor, datetime):
        raise ErrorDetalle(
            f"{campo}: se esperaba datetime, llegó {type(valor).__name__}."
        )
    if valor.tzinfo is None or valor.utcoffset() is None:
        raise ErrorDetalle(f"{campo}: falta la zona horaria; toda fecha viaja en UTC (§2).")
    return valor


@dataclass(frozen=True)
class AvisoOperativo:
    """Elemento de ``avisos`` con la forma exacta de §4.2."""

    codigo: str
    nivel: str
    mensaje: str

    def como_dict(self) -> dict[str, str]:
        return {"codigo": self.codigo, "nivel": self.nivel, "mensaje": self.mensaje}


@dataclass(frozen=True)
class RiesgoNoDisponible:
    """Variante ``disponible: false`` de ``riesgo`` (§5.4, §6.1).

    Esta unidad no calcula puntajes: no hay SVM, ni umbral, ni inferencia. La
    variante ``disponible: true`` la introducirá ``T16`` con la misma forma de
    sobre.
    """

    motivo: str = RIESGO_NO_DISPONIBLE_MOTIVO

    @property
    def disponible(self) -> bool:
        return False

    def como_dict(self) -> dict[str, object]:
        return {"disponible": self.disponible, "motivo": self.motivo}


#: Instancia única de la variante no disponible; es inmutable.
RIESGO_NO_DISPONIBLE = RiesgoNoDisponible()


def _hora_utc(momento: datetime) -> str:
    """Hora ``HH:MM`` en UTC: la forma en que un operador lee un instante."""

    return momento.astimezone(timezone.utc).strftime("%H:%M")


def minutos_enteros(desde: datetime, hasta: datetime) -> int:
    """Minutos completos entre dos instantes, nunca negativos.

    Un intervalo negativo (un corte anterior a la alerta) vale ``0``: la
    antigüedad y los minutos del motivo se informan como mínimo en cero, no se
    restan ni se publican en negativo.
    """

    segundos = (hasta - desde).total_seconds()
    if segundos <= 0:
        return 0
    return int(segundos // 60)


@dataclass(frozen=True)
class MotivoAlerta:
    """``motivo`` del detalle: la explicación operativa de la alerta (S3).

    ``texto`` es una sola frase construida con datos (horas UTC y, si la zona
    importa, ``nombre_zona``); ``referencia_utc`` es el instante que mira la
    regla y ``minutos`` lo transcurrido entre ese instante y la alerta. Nunca
    viaja un catálogo interno ni un identificador.
    """

    texto: str
    referencia_utc: datetime
    minutos: int

    def como_dict(self) -> dict[str, object]:
        return {
            "texto": self.texto,
            "referencia_utc": formatear_utc(self.referencia_utc),
            "minutos": self.minutos,
        }


def componer_motivo(
    tipo_alerta: str,
    fecha_alerta_utc: datetime,
    *,
    fecha_checkin_utc: datetime | None = None,
    ultima_lectura_utc: datetime | None = None,
    ultima_lectura_zona: str | None = None,
) -> MotivoAlerta:
    """Explica la alerta en lenguaje operativo a partir de sus datos (S3).

    Cada regla usa sus propios instantes y publica una sola frase:

    - ``CARGA_SIN_ESCANEO``: la facturación del equipaje como referencia
      (``Facturada a las HH:MM UTC y sin lectura de carga a las HH:MM UTC``).
    - ``ENTREGA_NO_CONFIRMADA``: la última lectura confirmada y su
      ``nombre_zona`` (``Última lectura confirmada en … a las HH:MM UTC y sin
      confirmación de entrega a las HH:MM UTC``).

    Un tipo desconocido —o la falta de la referencia que la frase necesita—
    degrada a :data:`PLANTILLA_MOTIVO_NEUTRAL`: se informa solo el instante de
    la alerta y a quién corresponde la revisión, sin inventar significado ni
    nombrar catálogos internos.
    """

    hora_alerta = _hora_utc(fecha_alerta_utc)
    if tipo_alerta == TIPOS_ALERTA[0] and fecha_checkin_utc is not None:
        return MotivoAlerta(
            texto=(
                f"Facturada a las {_hora_utc(fecha_checkin_utc)} UTC y sin "
                f"lectura de carga a las {hora_alerta} UTC."
            ),
            referencia_utc=fecha_checkin_utc,
            minutos=minutos_enteros(fecha_checkin_utc, fecha_alerta_utc),
        )
    if (
        tipo_alerta == TIPOS_ALERTA[1]
        and ultima_lectura_utc is not None
        and ultima_lectura_zona is not None
    ):
        return MotivoAlerta(
            texto=(
                f"Última lectura confirmada en {ultima_lectura_zona} a las "
                f"{_hora_utc(ultima_lectura_utc)} UTC y sin confirmación de "
                f"entrega a las {hora_alerta} UTC."
            ),
            referencia_utc=ultima_lectura_utc,
            minutos=minutos_enteros(ultima_lectura_utc, fecha_alerta_utc),
        )
    return MotivoAlerta(
        texto=PLANTILLA_MOTIVO_NEUTRAL.format(hora=hora_alerta),
        referencia_utc=fecha_alerta_utc,
        minutos=0,
    )


@dataclass(frozen=True)
class AlertaAutorizada:
    """Registro de alerta cuyo acceso ya resolvió la capa de permisos (§8).

    La composición no comprueba propiedad ni alcance: recibe este registro solo
    cuando la ruta ya autorizó la lectura, y de él publica los diez campos de
    ``AlertaResumen`` (§9). ``origen_alerta`` y ``caso_id`` se quedan fuera
    porque no son campos del contrato.

    Los cuatro campos finales son **insumos internos** del ``motivo`` y de
    ``antiguedad_min`` (T32 · S3): no se publican como claves propias y
    ``como_dict`` sigue devolviendo exactamente los diez campos del listado. Los
    aporta el repositorio en la **misma** transacción del detalle (checkin del
    equipaje, última lectura confirmada con su ``nombre_zona`` y el corte
    efectivo de la petición). Cuando faltan, la composición degrada: el motivo
    es neutral y la antigüedad vale ``0``.
    """

    alerta_id: str
    aeropuerto: str
    tipo_alerta: str
    prioridad: str
    estado_alerta: str
    fecha_alerta_utc: datetime
    equipaje_id: str
    vuelo_id: str
    ultimo_nodo_confirmado: str
    nodo_objetivo: str
    #: Facturación del equipaje: referencia del motivo de carga sin escaneo.
    fecha_checkin_utc: datetime | None = None
    #: Instante de la última lectura confirmada anterior a la alerta.
    ultima_lectura_utc: datetime | None = None
    #: ``nombre_zona`` del nodo de esa última lectura (nunca el ``nodo_id``).
    ultima_lectura_zona: str | None = None
    #: Corte efectivo de la petición (``seguridad.corte_utc()``), no el reloj
    #: del proceso web.
    corte_utc: datetime | None = None

    def __post_init__(self) -> None:
        _verificar_identificador(self.alerta_id, _PATRON_ALERTA, "alerta_id")
        _verificar_catalogo(self.aeropuerto, AEROPUERTOS, "aeropuerto")
        _verificar_catalogo(self.tipo_alerta, TIPOS_ALERTA, "tipo_alerta")
        _verificar_catalogo(self.prioridad, PRIORIDADES, "prioridad")
        _verificar_catalogo(self.estado_alerta, ESTADOS_ALERTA, "estado_alerta")
        _verificar_instante(self.fecha_alerta_utc, "fecha_alerta_utc")
        _verificar_identificador(self.equipaje_id, _PATRON_EQUIPAJE, "equipaje_id")
        _verificar_identificador(self.vuelo_id, _PATRON_VUELO, "vuelo_id")
        _verificar_nodo(self.ultimo_nodo_confirmado, "ultimo_nodo_confirmado")
        _verificar_nodo(self.nodo_objetivo, "nodo_objetivo")
        for campo in ("fecha_checkin_utc", "ultima_lectura_utc", "corte_utc"):
            if getattr(self, campo) is not None:
                _verificar_instante(getattr(self, campo), campo)
        if self.ultima_lectura_zona is not None and not str(
            self.ultima_lectura_zona
        ).strip():
            raise ErrorDetalle("ultima_lectura_zona: no puede estar vacío.")

    def como_dict(self) -> dict[str, object]:
        return {
            "alerta_id": self.alerta_id,
            "aeropuerto": self.aeropuerto,
            "tipo_alerta": self.tipo_alerta,
            "prioridad": self.prioridad,
            "estado_alerta": self.estado_alerta,
            "fecha_alerta_utc": formatear_utc(self.fecha_alerta_utc),
            "equipaje_id": self.equipaje_id,
            "vuelo_id": self.vuelo_id,
            "ultimo_nodo_confirmado": self.ultimo_nodo_confirmado,
            "nodo_objetivo": self.nodo_objetivo,
        }


@dataclass(frozen=True)
class DetalleAlerta:
    """``datos`` de ``GET /api/v1/rampa/alertas/{id}`` (§5.4, §9).

    ``motivo`` y ``antiguedad_min`` (``T32`` · S3) se **derivan** del registro
    ya autorizado —que trae el checkin, la última lectura confirmada con su
    ``nombre_zona`` y el corte efectivo de la petición—, no se guardan como
    estado: la forma de construir el detalle no cambia y las trece claves
    previas conservan su nombre, su orden y su valor.
    """

    alerta: AlertaAutorizada
    ruta: Ruta | None
    avisos: tuple[AvisoOperativo, ...]
    riesgo: RiesgoNoDisponible = RIESGO_NO_DISPONIBLE
    #: ``false`` cuando la alerta ya tiene una decisión registrada: la
    #: confirmación ya no está pendiente. El campo del contrato no cambia, solo
    #: su valor (§5.4).
    confirmacion_requerida: bool = CONFIRMACION_REQUERIDA

    @property
    def motivo(self) -> MotivoAlerta:
        """Explicación operativa de la alerta, construida con sus datos (S3)."""
        return componer_motivo(
            self.alerta.tipo_alerta,
            self.alerta.fecha_alerta_utc,
            fecha_checkin_utc=self.alerta.fecha_checkin_utc,
            ultima_lectura_utc=self.alerta.ultima_lectura_utc,
            ultima_lectura_zona=self.alerta.ultima_lectura_zona,
        )

    @property
    def antiguedad_min(self) -> int:
        """Minutos completos entre la alerta y el corte; nunca negativos (S3).

        Sin corte conocido la referencia es la propia alerta, así que una alerta
        recién emitida vale ``0``.
        """
        corte = (
            self.alerta.corte_utc
            if self.alerta.corte_utc is not None
            else self.alerta.fecha_alerta_utc
        )
        return minutos_enteros(self.alerta.fecha_alerta_utc, corte)

    def como_dict(self) -> dict[str, object]:
        datos = self.alerta.como_dict()
        datos["ruta"] = self.ruta.como_dict() if self.ruta is not None else None
        datos["riesgo"] = self.riesgo.como_dict()
        datos["confirmacion_requerida"] = self.confirmacion_requerida
        # T32 · S3: las dos claves nuevas se publican al final; las trece
        # anteriores conservan su nombre, su orden y su valor.
        datos["motivo"] = self.motivo.como_dict()
        datos["antiguedad_min"] = self.antiguedad_min
        return datos

    def como_avisos(self) -> list[dict[str, str]]:
        """``avisos`` del sobre, ya en la forma de §4.2."""
        return [aviso.como_dict() for aviso in self.avisos]


def componer_detalle(
    alerta: AlertaAutorizada,
    grafo: Grafo,
    *,
    decision_registrada: bool = False,
) -> DetalleAlerta:
    """Compone el detalle de la alerta autorizada con la ruta A* del grafo.

    El grafo llega inyectado: esta función no lo carga, no lo cachea y no lee
    ``datasets/``. La búsqueda la resuelve el Centinela (§6.1), así que la misma
    alerta produce siempre la misma ruta sin depender del orden de las filas del
    CSV.

    ``decision_registrada`` lo resuelve la capa de permisos (§8): con una
    decisión ya registrada, ``confirmacion_requerida`` es ``false`` porque la
    confirmación dejó de estar pendiente. No agrega claves al contrato: el
    campo existe desde §5.4 y solo cambia su valor.
    """
    busqueda = buscar_ruta(
        grafo, alerta.ultimo_nodo_confirmado, alerta.nodo_objetivo
    )
    if busqueda.ruta is None:
        # §6.1: sin ruta interna, ``ruta: null`` y aviso. El código lo aporta el
        # Centinela (``SIN_RUTA_INTERNA``) para no duplicar el catálogo.
        avisos = (
            AvisoOperativo(
                codigo=busqueda.aviso or AVISO_SIN_RUTA_INTERNA,
                nivel=NIVEL_ATENCION,
                mensaje=MENSAJE_SIN_RUTA_INTERNA,
            ),
        )
    else:
        avisos = (
            AvisoOperativo(
                codigo=AVISO_DESTINO_DE_VERIFICACION,
                nivel=NIVEL_ATENCION,
                mensaje=MENSAJE_DESTINO_DE_VERIFICACION,
            ),
        )
    return DetalleAlerta(
        alerta=alerta,
        ruta=busqueda.ruta,
        avisos=avisos,
        confirmacion_requerida=not decision_registrada,
    )


__all__ = [
    "AEROPUERTOS",
    "AVISO_DESTINO_DE_VERIFICACION",
    "AVISO_SIN_RUTA_INTERNA",
    "AlertaAutorizada",
    "AvisoOperativo",
    "CAMPOS_DETALLE",
    "CONFIRMACION_REQUERIDA",
    "DetalleAlerta",
    "ESTADOS_ALERTA",
    "ErrorDetalle",
    "MENSAJE_DESTINO_DE_VERIFICACION",
    "MENSAJE_SIN_RUTA_INTERNA",
    "NIVEL_ATENCION",
    "PLANTILLA_MOTIVO_NEUTRAL",
    "PRIORIDADES",
    "RIESGO_NO_DISPONIBLE",
    "RIESGO_NO_DISPONIBLE_MOTIVO",
    "RiesgoNoDisponible",
    "TIPOS_ALERTA",
    "MotivoAlerta",
    "componer_detalle",
    "componer_motivo",
    "minutos_enteros",
]
