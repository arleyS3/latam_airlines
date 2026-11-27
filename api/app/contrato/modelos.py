"""Modelos del contrato: códigos de error, cuerpo de ``error`` y tipos de ``datos``.

``ErrorApi`` y ``CodigoError`` son la mitad de error del contrato (§4.3); los
demás modelos son el tipo concreto que cada ruta declara en ``datos``
(``AGENT.md`` §4.4: «cada ruta declara solo su ``datos``»).

Este módulo no importa nada de FastAPI ni del resto del contrato: es la base
desde la que ``sobre`` y ``errores`` se tipan, y así se evita un ciclo entre el
sobre y su rama de error.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict


class CodigoError(str, Enum):
    """Catálogo cerrado de ``error.codigo`` (§4.3).

    Un código fuera de esta lista no se publica: el sobre de error solo admite
    estos ocho valores.
    """

    PETICION_INVALIDA = "PETICION_INVALIDA"
    NO_AUTENTICADO = "NO_AUTENTICADO"
    SIN_PERMISO = "SIN_PERMISO"
    NO_ENCONTRADO = "NO_ENCONTRADO"
    CONFLICTO_IDEMPOTENCIA = "CONFLICTO_IDEMPOTENCIA"
    LIMITE_EXCEDIDO = "LIMITE_EXCEDIDO"
    DEPENDENCIA_NO_DISPONIBLE = "DEPENDENCIA_NO_DISPONIBLE"
    ERROR_INTERNO = "ERROR_INTERNO"


class ErrorApi(BaseModel):
    """Cuerpo de ``error`` cuando ``ok`` es ``false`` (§4.3).

    ``detalle`` solo lleva datos del contrato (campo y valor rechazados, lista
    de campos inválidos). Nunca trazas de Python, SQL ni nombres de tabla.
    """

    model_config = ConfigDict(extra="forbid")

    codigo: CodigoError
    mensaje: str
    detalle: dict[str, Any]
    traza_id: str


class EstadoSalud(BaseModel):
    """``datos`` de ``GET /api/v1/salud``.

    El healthcheck no lee el almacén: informa que el proceso responde y la
    versión publicada del servicio. ``meta.origen`` es ``servicio`` y
    ``meta.version_datos`` es ``no_aplica`` porque no hay datos que versionar.
    """

    model_config = ConfigDict(extra="forbid")

    estado: Literal["ok"]
    version: str


class EscaneoEstado(BaseModel):
    """Un escaneo del contrato: ``ultimo_escaneo`` y cada elemento de ``historial``.

    Los seis campos son los de §4.1/§9 en el orden del contrato. ``resultado_lectura``
    no se publica: la ruta solo informa lecturas ``CONFIRMADO`` (§5.1).
    """

    model_config = ConfigDict(extra="forbid")

    evento_id: str
    tipo_evento: Literal[
        "CHECKIN",
        "CLASIFICACION_ORIGEN",
        "CARGA_CONFIRMADA",
        "DESCARGA_CONFIRMADA",
        "CLASIFICACION_DESTINO",
        "INGRESO_FAJA",
    ]
    nodo_id: str
    aeropuerto: Literal["SCL", "LIM"]
    fecha_hora_utc: str
    tecnologia: Literal["QR", "BLE"]


class IncidenciaEstado(BaseModel):
    """``incidencia`` del contrato, derivada al corte (§5.1, §9).

    No lleva ``fecha_resolucion_utc`` ni ``ultimo_nodo_confirmado``: el estado
    se publica ya derivado por ``public.incidencia_visible`` y la fecha privada
    de resolución no forma parte del contrato.
    """

    model_config = ConfigDict(extra="forbid")

    incidencia_id: str
    tipo_incidencia: Literal["NO_ENTREGADO_EN_PLAZO"]
    estado_incidencia: Literal["EN_INVESTIGACION", "RESUELTA"]
    fecha_reporte_utc: str


class EstadoEquipaje(BaseModel):
    """``datos`` de ``GET /api/v1/equipajes/{codigo}/estado`` (§4.1, §5.1, §9).

    Es el tipo que la ruta declara en el sobre (``Sobre[EstadoEquipaje]``,
    §4.4): ``ultimo_escaneo`` es el mismo evento que el último del ``historial``
    y la ausencia de escaneo al corte no se publica como pérdida.
    """

    model_config = ConfigDict(extra="forbid")

    equipaje_id: str
    vuelo_id: str
    corte_utc: str
    ultimo_escaneo: Optional[EscaneoEstado]
    historial: list[EscaneoEstado]
    incidencia: Optional[IncidenciaEstado]
