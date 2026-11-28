"""Paginación keyset del listado de alertas de rampa (T07 · S7).

Capa **pura** de ``GET /api/v1/rampa/alertas`` (``AGENT.md`` §4.2, §5.3): no
habla SQL, no usa HTTP, no autentica, no autoriza, no lee el reloj ni toca
``datasets/``. Recibe los registros **ya filtrados y autorizados** por la ruta y
devuelve la página ordenada con su ``siguiente_cursor``.

Orden estable de §5.3: ``prioridad`` con ``ALTA`` primero,
``fecha_alerta_utc`` descendente y ``alerta_id`` ascendente como desempate. El
rango de prioridad se deriva del catálogo de ``app.servicios.rampa`` (``ALTA``
antes que ``MEDIA``), no de una tabla paralela.

Contrato de paginación (§4.2): ``limite`` 1–200 con 50 por defecto y ``cursor``
opaco. Este módulo fija:

- :data:`VERSION_CURSOR`: versión del formato; un cursor de otra versión se
  rechaza, nunca se interpreta «lo mejor posible».
- ``MAX_CURSOR_LONGITUD``: cota de entrada para no decodificar cargas enormes.
- :class:`ErrorPaginacion`: error **estructurado y seguro** con
  ``codigo = PETICION_INVALIDA`` / HTTP 400 (§4.3). Su ``detalle`` solo lleva
  ``campo`` y ``motivo``; no refleja el cursor ni el valor recibido, ni expone
  SQL, tablas ni trazas. La ruta traduce esta excepción a
  ``respuesta_de_error(request, CodigoError.PETICION_INVALIDA, ...)``.

El cursor transporta únicamente la **posición keyset** (prioridad, instante
exacto en microsegundos y ``alerta_id``) y la **huella del alcance efectivo**
(aeropuerto y filtros ``estado``/``prioridad``). Atarlo al alcance evita que un
cursor emitido para un filtro se reutilice con otro y produzca saltos o
duplicados; **no es un mecanismo de autorización** y no sustituye a RLS (§8):
la ruta sigue resolviendo rol, aeropuerto y visibilidad en la base.

Handoff para la capa SQL (esta unidad no ejecuta SQL): el ``ORDER BY`` debe
reproducir exactamente :data:`ORDEN_SQL`, que es la forma del índice
``alerta_rampa_listado_idx`` de ``003_alerta.sql``. La continuación keyset se
traduce a ``(prioridad = 'ALTA') < :rank_actual`` **o** ``(prioridad = 'ALTA') =
:rank_actual AND (fecha_alerta_utc, alerta_id) < (:fecha, :alerta_id)`` (fecha
descendente, id ascendente), ambos valores tomados de la posición del cursor y
enlazados como parámetros.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

from app.servicios.rampa import (
    # Catálogos y tipo de fila ya publicados por §2/§9: se reutilizan, no se
    # copian, para que catálogo y contrato sigan teniendo una sola fuente.
    AEROPUERTOS,
    ESTADOS_ALERTA,
    PRIORIDADES,
    AlertaAutorizada,
)

#: Código del catálogo único de errores (§4.3) para una paginación inválida.
CODIGO_ERROR = "PETICION_INVALIDA"
#: Estado HTTP del código anterior (§4.3).
ESTADO_HTTP_ERROR = 400

#: Límites de ``limite`` (§4.2).
LIMITE_MINIMO = 1
LIMITE_MAXIMO = 200
LIMITE_POR_DEFECTO = 50

#: Versión del formato de cursor. Cambiarla invalida los cursores emitidos.
VERSION_CURSOR = 1

#: Cota de longitud del token recibido, antes de decodificar nada.
MAX_CURSOR_LONGITUD = 512

#: Campos de la clave de continuación, en el orden del ``ORDER BY`` de §5.3.
CAMPOS_KEYSET: tuple[str, ...] = ("prioridad", "fecha_alerta_utc", "alerta_id")

#: ``ORDER BY`` exacto que la capa SQL debe usar (misma forma que el índice
#: ``alerta_rampa_listado_idx`` de ``003_alerta.sql``). Es documentación de
#: handoff: esta unidad no ejecuta SQL.
ORDEN_SQL = "((prioridad = 'ALTA')) DESC, fecha_alerta_utc DESC, alerta_id ASC"

#: Motivos estables y seguros de ``ErrorPaginacion.detalle.motivo``.
MOTIVO_LIMITE_NO_ENTERO = "LIMITE_NO_ENTERO"
MOTIVO_LIMITE_FUERA_DE_RANGO = "LIMITE_FUERA_DE_RANGO"
MOTIVO_FILTRO_FUERA_DE_CATALOGO = "FILTRO_FUERA_DE_CATALOGO"
MOTIVO_CURSOR_MALFORMADO = "CURSOR_MALFORMADO"
MOTIVO_CURSOR_DEMASIADO_LARGO = "CURSOR_DEMASIADO_LARGO"
MOTIVO_CURSOR_VERSION_NO_SOPORTADA = "CURSOR_VERSION_NO_SOPORTADA"
MOTIVO_CURSOR_FUERA_DE_ALCANCE = "CURSOR_FUERA_DE_ALCANCE"

_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSEGUNDO = timedelta(microseconds=1)
_PATRON_ENTERO = re.compile(r"[+-]?[0-9]+")
#: Formato de identificador de §4.2. Se repite aquí porque el cursor puede
#: nombrar una alerta que ya no esté en la página, antes de cualquier consulta.
_PATRON_ALERTA = re.compile(r"^ALT-(?:[0-9]{5}|9[0-9]{12})$")
#: Rango de prioridad derivado del catálogo: ``ALTA`` (índice 0) primero.
_RANGO_PRIORIDAD = {prioridad: rango for rango, prioridad in enumerate(PRIORIDADES)}


class ErrorPaginacion(ValueError):
    """Entrada de paginación inválida, con forma segura para ``error.detalle``.

    ``detalle`` nunca incluye el cursor, el límite ni el filtro recibidos: solo
    ``campo`` y ``motivo`` (§4.3). La ruta decide el sobre y el estado con
    :attr:`codigo`/:attr:`estado_http`, que ya son los del catálogo único.
    """

    codigo = CODIGO_ERROR
    estado_http = ESTADO_HTTP_ERROR

    def __init__(self, campo: str, motivo: str) -> None:
        self.campo = campo
        self.motivo = motivo
        super().__init__(f"{campo}: no cumple el contrato de paginación (§4.2).")

    def como_detalle(self) -> dict[str, str]:
        """``error.detalle`` mínimo: campo y motivo, sin valores del cliente."""

        return {"campo": self.campo, "motivo": self.motivo}


@dataclass(frozen=True)
class PosicionCursor:
    """Posición keyset de continuación, sin datos de autorización ni filtros."""

    prioridad: str
    fecha_alerta_utc: datetime
    alerta_id: str

    def __post_init__(self) -> None:
        if self.prioridad not in PRIORIDADES:
            raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
        if (
            not isinstance(self.fecha_alerta_utc, datetime)
            or self.fecha_alerta_utc.tzinfo is None
            or self.fecha_alerta_utc.utcoffset() is None
        ):
            raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
        if not isinstance(self.alerta_id, str) or not _PATRON_ALERTA.match(
            self.alerta_id
        ):
            raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)


@dataclass(frozen=True)
class PaginaAlertas:
    """``datos`` de la colección (§4.2): ``items`` + ``siguiente_cursor``."""

    items: tuple[AlertaAutorizada, ...]
    siguiente_cursor: str | None

    def como_dict(self) -> dict[str, object]:
        """Página serializada; cada item usa ``AlertaAutorizada.como_dict``."""

        return {
            "items": [item.como_dict() for item in self.items],
            "siguiente_cursor": self.siguiente_cursor,
        }


def _microsegundos(fecha: datetime) -> int:
    """Instante UTC exacto en microsegundos desde la época (sin flotantes)."""

    return (fecha.astimezone(timezone.utc) - _EPOCA) // _MICROSEGUNDO


def clave_de_orden(registro: AlertaAutorizada | PosicionCursor) -> tuple[int, int, str]:
    """Clave total y determinista de §5.3, ordenada de forma ascendente.

    ``ALTA`` (rango 0) antes que ``MEDIA``; el instante se negativiza para que
    lo más reciente quede primero; ``alerta_id`` desempata ascendente.
    """

    return (
        _RANGO_PRIORIDAD[registro.prioridad],
        -_microsegundos(registro.fecha_alerta_utc),
        registro.alerta_id,
    )


def normalizar_limite(limite: object = None) -> int:
    """Valida ``limite`` (1–200, 50 por defecto) sin aceptar texto libre."""

    if limite is None:
        return LIMITE_POR_DEFECTO
    if isinstance(limite, bool):
        raise ErrorPaginacion("limite", MOTIVO_LIMITE_NO_ENTERO)
    if isinstance(limite, int):
        valor = limite
    elif isinstance(limite, str):
        if not _PATRON_ENTERO.fullmatch(limite):
            raise ErrorPaginacion("limite", MOTIVO_LIMITE_NO_ENTERO)
        # Una entrada desproporcionada se rechaza por rango sin convertirla.
        if len(limite.lstrip("+-").lstrip("0")) > 9:
            raise ErrorPaginacion("limite", MOTIVO_LIMITE_FUERA_DE_RANGO)
        valor = int(limite)
    else:
        raise ErrorPaginacion("limite", MOTIVO_LIMITE_NO_ENTERO)
    if not LIMITE_MINIMO <= valor <= LIMITE_MAXIMO:
        raise ErrorPaginacion("limite", MOTIVO_LIMITE_FUERA_DE_RANGO)
    return valor


def _verificar_filtro(
    valor: object, catalogo: tuple[str, ...], campo: str
) -> str | None:
    if valor is None:
        return None
    if valor not in catalogo:
        raise ErrorPaginacion(campo, MOTIVO_FILTRO_FUERA_DE_CATALOGO)
    return str(valor)


def alcance_efectivo(
    *,
    aeropuerto: object = None,
    estado: object = None,
    prioridad: object = None,
) -> tuple[str | None, str | None, str | None]:
    """Alcance normalizado de aeropuerto y filtros al que se ata el cursor.

    ``None`` significa «sin filtro explícito» (p. ej. alcance del rol); el
    módulo no resuelve roles ni visibilidad, solo fija la forma canónica.
    """

    return (
        _verificar_filtro(aeropuerto, AEROPUERTOS, "airport"),
        _verificar_filtro(estado, ESTADOS_ALERTA, "estado"),
        _verificar_filtro(prioridad, PRIORIDADES, "prioridad"),
    )


def _huella_alcance(alcance: tuple[str | None, str | None, str | None]) -> str:
    """Huella estable del alcance; el cursor no publica el filtro en claro."""

    material = json.dumps(
        {"airport": alcance[0], "estado": alcance[1], "prioridad": alcance[2]},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def _codificar(
    posicion: PosicionCursor,
    alcance: tuple[str | None, str | None, str | None],
) -> str:
    payload = {
        "a": _huella_alcance(alcance),
        "k": [
            posicion.prioridad,
            _microsegundos(posicion.fecha_alerta_utc),
            posicion.alerta_id,
        ],
        "v": VERSION_CURSOR,
    }
    datos = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


def _decodificar(
    cursor: object,
    alcance: tuple[str | None, str | None, str | None],
) -> PosicionCursor:
    if not isinstance(cursor, str):
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
    if len(cursor) > MAX_CURSOR_LONGITUD:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_DEMASIADO_LARGO)
    if not cursor:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
    try:
        crudo = cursor.encode("ascii")
    except UnicodeEncodeError:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO) from None
    try:
        relleno = b"=" * (-len(crudo) % 4)
        datos = base64.b64decode(crudo + relleno, altchars=b"-_", validate=True)
        payload = json.loads(datos.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO) from None
    if not isinstance(payload, dict) or set(payload) != {"a", "k", "v"}:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
    version = payload["v"]
    if type(version) is not int or version != VERSION_CURSOR:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_VERSION_NO_SOPORTADA)
    clave = payload["k"]
    if not isinstance(clave, list) or len(clave) != 3:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
    prioridad, micros, alerta_id = clave
    if type(micros) is not int:
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO)
    try:
        fecha = _EPOCA + timedelta(microseconds=micros)
    except (OverflowError, ValueError):
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_MALFORMADO) from None
    posicion = PosicionCursor(
        prioridad=prioridad, fecha_alerta_utc=fecha, alerta_id=alerta_id
    )
    if payload["a"] != _huella_alcance(alcance):
        raise ErrorPaginacion("cursor", MOTIVO_CURSOR_FUERA_DE_ALCANCE)
    return posicion


def codificar_cursor(
    posicion: PosicionCursor,
    *,
    aeropuerto: object = None,
    estado: object = None,
    prioridad: object = None,
) -> str:
    """Emite el cursor opaco de ``posicion`` atado al alcance indicado."""

    return _codificar(
        posicion,
        alcance_efectivo(
            aeropuerto=aeropuerto, estado=estado, prioridad=prioridad
        ),
    )


def decodificar_cursor(
    cursor: object,
    *,
    aeropuerto: object = None,
    estado: object = None,
    prioridad: object = None,
) -> PosicionCursor:
    """Valida y decodifica un cursor contra el alcance efectivo vigente."""

    return _decodificar(
        cursor,
        alcance_efectivo(
            aeropuerto=aeropuerto, estado=estado, prioridad=prioridad
        ),
    )


def paginar_alertas(
    alertas: Sequence[AlertaAutorizada],
    *,
    limite: object = None,
    cursor: object = None,
    aeropuerto: object = None,
    estado: object = None,
    prioridad: object = None,
) -> PaginaAlertas:
    """Ordena y pagina registros ya filtrados y autorizados.

    No filtra por aeropuerto ni por estado: eso lo resuelve SQL bajo RLS (§8).
    El alcance solo ata el cursor, de modo que un cursor de otro filtro no se
    reutilice en silencio. La lista devuelta es determinista para la misma
    entrada y el mismo cursor, incluso con empates de prioridad y de fecha.
    """

    limite_normalizado = normalizar_limite(limite)
    alcance = alcance_efectivo(
        aeropuerto=aeropuerto, estado=estado, prioridad=prioridad
    )
    posicion = _decodificar(cursor, alcance) if cursor is not None else None
    ordenadas = sorted(alertas, key=clave_de_orden)
    if posicion is not None:
        referencia = clave_de_orden(posicion)
        ordenadas = [fila for fila in ordenadas if clave_de_orden(fila) > referencia]
    pagina = ordenadas[:limite_normalizado]
    siguiente = None
    if len(ordenadas) > limite_normalizado:
        ultima = pagina[-1]
        siguiente = _codificar(
            PosicionCursor(
                prioridad=ultima.prioridad,
                fecha_alerta_utc=ultima.fecha_alerta_utc,
                alerta_id=ultima.alerta_id,
            ),
            alcance,
        )
    return PaginaAlertas(items=tuple(pagina), siguiente_cursor=siguiente)


__all__ = [
    "AEROPUERTOS",
    "CAMPOS_KEYSET",
    "CODIGO_ERROR",
    "ESTADO_HTTP_ERROR",
    "ESTADOS_ALERTA",
    "ErrorPaginacion",
    "LIMITE_MAXIMO",
    "LIMITE_MINIMO",
    "LIMITE_POR_DEFECTO",
    "MAX_CURSOR_LONGITUD",
    "MOTIVO_CURSOR_DEMASIADO_LARGO",
    "MOTIVO_CURSOR_FUERA_DE_ALCANCE",
    "MOTIVO_CURSOR_MALFORMADO",
    "MOTIVO_CURSOR_VERSION_NO_SOPORTADA",
    "MOTIVO_FILTRO_FUERA_DE_CATALOGO",
    "MOTIVO_LIMITE_FUERA_DE_RANGO",
    "MOTIVO_LIMITE_NO_ENTERO",
    "ORDEN_SQL",
    "PRIORIDADES",
    "PaginaAlertas",
    "PosicionCursor",
    "VERSION_CURSOR",
    "alcance_efectivo",
    "clave_de_orden",
    "codificar_cursor",
    "decodificar_cursor",
    "normalizar_limite",
    "paginar_alertas",
]
