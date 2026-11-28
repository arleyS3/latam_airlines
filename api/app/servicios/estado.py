"""Proyección pura del estado de un equipaje al corte (T11 · S3 · §5.1/§9).

Implementa la regla de ``AGENT.md`` §5.1 sin autenticar, sin base de datos y
sin HTTP.

Capa **pura**: no autentica, no autoriza, no consulta la base de datos, no usa
caché y no conoce HTTP. Recibe registros **ya autorizados** y devuelve el
``datos`` de ``GET /api/v1/equipajes/{codigo}/estado`` con los nombres de campo,
el orden y el formato del contrato (§4.1, §9, §2).

Reglas aplicadas, todas de ``AGENT.md``:

- **Solo lecturas confirmadas** (§2, §5.1): un evento con
  ``resultado_lectura != CONFIRMADO`` no es visible al pasajero y se descarta;
  el panel operativo puede ver más, pero esa ampliación no vive aquí.
- **Corte efectivo e inclusivo** (§2, §5.1): solo cuentan eventos con
  ``fecha_hora_utc <= corte``. El corte que llega **ya es** el efectivo
  (``min(corte_solicitado, now())``): esta capa no lee el reloj, así que el
  resultado es reproducible. Un ``datetime`` sin zona se rechaza: toda fecha se
  transporta en UTC (§2).
- **``ultimo_escaneo`` es el mismo evento que el último de ``historial``**
  (§5.1): se ordena de forma ascendente y se conservan los **20 confirmados más
  recientes** hasta el corte. El recorte quita los más antiguos, nunca los
  recientes, y no altera el último evento elegido.
- **Desempate determinista al mismo instante**: la clave cronológica es
  ``(fecha_hora_utc, evento_id)``. Como ``evento_id`` es único y estable, dos
  lecturas en el mismo segundo producen siempre el mismo orden y el mismo
  ``ultimo_escaneo``, sin depender del orden en que lleguen las filas.
- **Ausencia de escaneo no es pérdida** (§2): sin lecturas al corte,
  ``ultimo_escaneo`` es ``null``, ``historial`` es ``[]`` y no se emite ninguna
  clave ni texto que afirme pérdida.
- **Incidencia al corte** (§5.1): se informa solo con
  ``fecha_reporte_utc <= corte``. El ``estado_incidencia`` que se publica es el
  **ya derivado** por ``public.incidencia_visible``
  (``api/migraciones/002_rls.sql``): ``EN_INVESTIGACION`` mientras la resolución
  sea posterior al corte y ``RESUELTA`` desde ese instante. Por eso
  :class:`IncidenciaVisible` **no tiene** ``fecha_resolucion_utc``: esta capa ni
  la pide ni la publica ni vuelve a derivar el estado, y así el corte de
  resolución se respeta una sola vez, en la vista.
- **Registros ya autorizados** (§8): el llamador entrega el equipaje y las filas
  que ya resolvieron el alcance del rol. Un evento o una incidencia de **otro**
  equipaje es un error explícito (:class:`ErrorProyeccion`), nunca un estado
  parcial silencioso.

Formato de salida: ISO-8601 UTC con sufijo ``Z`` y precisión de segundos
(§4.2), vía :func:`formatear_utc`.

Quedan fuera de esta unidad —son de la ruta, no de la proyección— la
autenticación y autorización por rol, el corte ``min(corte_solicitado, now())``,
la consulta a Postgres, el sobre ``Sobre[T]``, los avisos y el ``ETag``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

#: Tope de ``historial`` (§5.1: «acotado a 20 eventos»).
LIMITE_HISTORIAL = 20

#: Única lectura visible al pasajero (§2, §5.1).
RESULTADO_CONFIRMADO = "CONFIRMADO"

#: Catálogo cerrado de ``tipo_evento`` (§2).
TIPOS_EVENTO: tuple[str, ...] = (
    "CHECKIN",
    "CLASIFICACION_ORIGEN",
    "CARGA_CONFIRMADA",
    "DESCARGA_CONFIRMADA",
    "CLASIFICACION_DESTINO",
    "INGRESO_FAJA",
)

#: Catálogo cerrado de ``tecnologia`` (§2).
TECNOLOGIAS: tuple[str, ...] = ("QR", "BLE")

#: Catálogo cerrado de ``aeropuerto`` (§2).
AEROPUERTOS: tuple[str, ...] = ("SCL", "LIM")

#: Catálogo cerrado de ``tipo_incidencia`` (§2).
TIPOS_INCIDENCIA: tuple[str, ...] = ("NO_ENTREGADO_EN_PLAZO",)

#: Catálogo cerrado de ``estado_incidencia`` derivado por la vista (§2).
ESTADOS_INCIDENCIA: tuple[str, ...] = ("EN_INVESTIGACION", "RESUELTA")

_PATRON_EQUIPAJE = re.compile(r"^BAG-(?:\d{6}|9\d{12})$")
_PATRON_VUELO = re.compile(r"^VUE-(?:\d{4}|9\d{10})$")
_PATRON_EVENTO = re.compile(r"^EVT-(?:\d{7}|9\d{13})$")
_PATRON_INCIDENCIA = re.compile(r"^INC-(?:\d{5}|9\d{12})$")


class ErrorProyeccion(ValueError):
    """La entrada no es un registro ya autorizado y válido para el corte."""


def formatear_utc(momento: datetime) -> str:
    """Devuelve la fecha en UTC ISO-8601 con ``Z`` y precisión de segundos (§4.2)."""
    _verificar_instante(momento, "fecha")
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _verificar_instante(valor: object, campo: str) -> datetime:
    if not isinstance(valor, datetime):
        raise ErrorProyeccion(
            f"{campo}: se esperaba datetime, llegó {type(valor).__name__}."
        )
    if valor.tzinfo is None or valor.utcoffset() is None:
        raise ErrorProyeccion(
            f"{campo}: falta la zona horaria; toda fecha viaja en UTC (§2)."
        )
    return valor


def _verificar_formato(valor: object, patron: re.Pattern[str], campo: str) -> str:
    if not isinstance(valor, str) or not patron.match(valor):
        raise ErrorProyeccion(
            f"{campo}: {valor!r} no cumple {patron.pattern} (§4.2)."
        )
    return valor


def _verificar_catalogo(valor: object, catalogo: tuple[str, ...], campo: str) -> str:
    if valor not in catalogo:
        raise ErrorProyeccion(f"{campo}: {valor!r} no está en {catalogo!r} (§2).")
    return str(valor)


@dataclass(frozen=True)
class EquipajeAutorizado:
    """Equipaje cuyo acceso ya resolvió la capa de permisos (§8).

    La proyección no comprueba propiedad ni alcance: recibe este registro
    únicamente cuando la ruta ya autorizó la lectura, y de él toma la identidad
    publicada (``equipaje_id`` y ``vuelo_id``).
    """

    equipaje_id: str
    vuelo_id: str

    def __post_init__(self) -> None:
        _verificar_formato(self.equipaje_id, _PATRON_EQUIPAJE, "equipaje_id")
        _verificar_formato(self.vuelo_id, _PATRON_VUELO, "vuelo_id")


@dataclass(frozen=True)
class EventoEscaneo:
    """Fila de ``public.evento_escaneo`` ya autorizada para el equipaje.

    ``resultado_lectura`` se conserva para aplicar la regla de §5.1 en esta
    capa; no se publica en el contrato (§9).
    """

    evento_id: str
    equipaje_id: str
    vuelo_id: str
    nodo_id: str
    aeropuerto: str
    tipo_evento: str
    fecha_hora_utc: datetime
    tecnologia: str
    resultado_lectura: str

    def __post_init__(self) -> None:
        _verificar_formato(self.evento_id, _PATRON_EVENTO, "evento_id")
        _verificar_formato(self.equipaje_id, _PATRON_EQUIPAJE, "equipaje_id")
        _verificar_formato(self.vuelo_id, _PATRON_VUELO, "vuelo_id")
        if not isinstance(self.nodo_id, str) or not self.nodo_id:
            raise ErrorProyeccion("nodo_id: no puede estar vacío.")
        _verificar_catalogo(self.aeropuerto, AEROPUERTOS, "aeropuerto")
        _verificar_catalogo(self.tipo_evento, TIPOS_EVENTO, "tipo_evento")
        _verificar_instante(self.fecha_hora_utc, "fecha_hora_utc")
        _verificar_catalogo(self.tecnologia, TECNOLOGIAS, "tecnologia")
        if not isinstance(self.resultado_lectura, str) or not self.resultado_lectura:
            raise ErrorProyeccion("resultado_lectura: no puede estar vacío.")


@dataclass(frozen=True)
class IncidenciaVisible:
    """Fila de ``public.incidencia_visible`` al corte (``002_rls.sql``).

    Llega con el ``estado_incidencia`` **ya derivado** por la vista y, a
    propósito, sin ``fecha_resolucion_utc`` ni ``ultimo_nodo_confirmado``: no
    son campos del contrato (§9) y esta capa no debe volver a derivar el estado
    ni exigir la fecha privada de resolución.
    """

    incidencia_id: str
    equipaje_id: str
    vuelo_id: str
    fecha_reporte_utc: datetime
    tipo_incidencia: str
    estado_incidencia: str

    def __post_init__(self) -> None:
        _verificar_formato(self.incidencia_id, _PATRON_INCIDENCIA, "incidencia_id")
        _verificar_formato(self.equipaje_id, _PATRON_EQUIPAJE, "equipaje_id")
        _verificar_formato(self.vuelo_id, _PATRON_VUELO, "vuelo_id")
        _verificar_instante(self.fecha_reporte_utc, "fecha_reporte_utc")
        _verificar_catalogo(self.tipo_incidencia, TIPOS_INCIDENCIA, "tipo_incidencia")
        _verificar_catalogo(
            self.estado_incidencia, ESTADOS_INCIDENCIA, "estado_incidencia"
        )


@dataclass(frozen=True)
class Escaneo:
    """``ultimo_escaneo`` y elemento de ``historial`` (§9), ya en el sobre."""

    evento_id: str
    tipo_evento: str
    nodo_id: str
    aeropuerto: str
    fecha_hora_utc: str
    tecnologia: str

    def como_dict(self) -> dict[str, object]:
        return {
            "evento_id": self.evento_id,
            "tipo_evento": self.tipo_evento,
            "nodo_id": self.nodo_id,
            "aeropuerto": self.aeropuerto,
            "fecha_hora_utc": self.fecha_hora_utc,
            "tecnologia": self.tecnologia,
        }


@dataclass(frozen=True)
class Incidencia:
    """``incidencia`` del contrato (§9): sin fecha de resolución ni último nodo."""

    incidencia_id: str
    tipo_incidencia: str
    estado_incidencia: str
    fecha_reporte_utc: str

    def como_dict(self) -> dict[str, object]:
        return {
            "incidencia_id": self.incidencia_id,
            "tipo_incidencia": self.tipo_incidencia,
            "estado_incidencia": self.estado_incidencia,
            "fecha_reporte_utc": self.fecha_reporte_utc,
        }


@dataclass(frozen=True)
class EstadoEquipaje:
    """``datos`` de ``GET /api/v1/equipajes/{codigo}/estado`` (§4.1, §9)."""

    equipaje_id: str
    vuelo_id: str
    corte_utc: str
    ultimo_escaneo: Escaneo | None
    historial: tuple[Escaneo, ...]
    incidencia: Incidencia | None

    def como_dict(self) -> dict[str, object]:
        return {
            "equipaje_id": self.equipaje_id,
            "vuelo_id": self.vuelo_id,
            "corte_utc": self.corte_utc,
            "ultimo_escaneo": (
                self.ultimo_escaneo.como_dict() if self.ultimo_escaneo else None
            ),
            "historial": [escaneo.como_dict() for escaneo in self.historial],
            "incidencia": self.incidencia.como_dict() if self.incidencia else None,
        }


def _verificar_pertenencia(
    equipaje: EquipajeAutorizado, equipaje_id: str, vuelo_id: str, que: str
) -> None:
    if equipaje_id != equipaje.equipaje_id or vuelo_id != equipaje.vuelo_id:
        raise ErrorProyeccion(
            f"{que} de {equipaje_id}/{vuelo_id} no pertenece al equipaje "
            f"autorizado {equipaje.equipaje_id}/{equipaje.vuelo_id}."
        )


def _hasta_el_corte(momento: datetime, corte: datetime) -> bool:
    """Corte inclusivo sobre instantes normalizados a UTC."""
    return momento.astimezone(timezone.utc) <= corte


def _proyectar_historial(
    equipaje: EquipajeAutorizado,
    corte: datetime,
    eventos: Iterable[EventoEscaneo],
) -> tuple[Escaneo, ...]:
    """20 confirmados más recientes hasta el corte, en orden ascendente."""
    visibles: list[tuple[datetime, str, EventoEscaneo]] = []
    for evento in eventos:
        _verificar_pertenencia(
            equipaje, evento.equipaje_id, evento.vuelo_id, "evento_escaneo"
        )
        if evento.resultado_lectura != RESULTADO_CONFIRMADO:
            continue
        if not _hasta_el_corte(evento.fecha_hora_utc, corte):
            continue
        visibles.append(
            (evento.fecha_hora_utc.astimezone(timezone.utc), evento.evento_id, evento)
        )
    # Desempate determinista al mismo instante: (fecha_hora_utc, evento_id).
    visibles.sort(key=lambda fila: (fila[0], fila[1]))
    return tuple(
        Escaneo(
            evento_id=evento.evento_id,
            tipo_evento=evento.tipo_evento,
            nodo_id=evento.nodo_id,
            aeropuerto=evento.aeropuerto,
            fecha_hora_utc=formatear_utc(evento.fecha_hora_utc),
            tecnologia=evento.tecnologia,
        )
        for _, _, evento in visibles[-LIMITE_HISTORIAL:]
    )


def _proyectar_incidencia(
    equipaje: EquipajeAutorizado,
    corte: datetime,
    incidencias: Iterable[IncidenciaVisible],
) -> Incidencia | None:
    """Incidencia visible al corte; el estado es el ya derivado por la vista."""
    visibles: list[tuple[datetime, str, IncidenciaVisible]] = []
    for incidencia in incidencias:
        _verificar_pertenencia(
            equipaje, incidencia.equipaje_id, incidencia.vuelo_id, "incidencia"
        )
        if not _hasta_el_corte(incidencia.fecha_reporte_utc, corte):
            continue
        visibles.append(
            (
                incidencia.fecha_reporte_utc.astimezone(timezone.utc),
                incidencia.incidencia_id,
                incidencia,
            )
        )
    if not visibles:
        return None
    # Si hubiera más de una, se informa la reportada más recientemente, con
    # desempate por incidencia_id: el contrato publica una sola (§9).
    visibles.sort(key=lambda fila: (fila[0], fila[1]))
    _, _, elegida = visibles[-1]
    return Incidencia(
        incidencia_id=elegida.incidencia_id,
        tipo_incidencia=elegida.tipo_incidencia,
        estado_incidencia=elegida.estado_incidencia,
        fecha_reporte_utc=formatear_utc(elegida.fecha_reporte_utc),
    )


def proyectar_estado(
    equipaje: EquipajeAutorizado,
    corte_utc: datetime,
    eventos: Iterable[EventoEscaneo],
    incidencias: Iterable[IncidenciaVisible] = (),
) -> EstadoEquipaje:
    """Proyecta el estado del equipaje al corte efectivo ``corte_utc``.

    ``corte_utc`` es el corte **efectivo** (``min(corte_solicitado, now())``)
    que resolvió la ruta: esta capa no consulta el reloj. ``eventos`` e
    ``incidencias`` son filas ya autorizadas del equipaje; la incidencia debe
    venir de ``public.incidencia_visible`` con el estado derivado al mismo
    corte.
    """
    corte = _verificar_instante(corte_utc, "corte_utc").astimezone(timezone.utc)
    historial = _proyectar_historial(equipaje, corte, eventos)
    return EstadoEquipaje(
        equipaje_id=equipaje.equipaje_id,
        vuelo_id=equipaje.vuelo_id,
        corte_utc=formatear_utc(corte),
        # §5.1: el último escaneo es exactamente el último del historial, el
        # mismo evento, no una segunda consulta que pudiera desempatar distinto.
        ultimo_escaneo=historial[-1] if historial else None,
        historial=historial,
        incidencia=_proyectar_incidencia(equipaje, corte, incidencias),
    )
