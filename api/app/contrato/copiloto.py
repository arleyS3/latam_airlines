"""Formas de ``POST /api/v1/copiloto/consultas`` (§5.2 · T12 · S8).

La ruta declara **solo** su ``datos`` (``Sobre[ConsultaCopiloto]``, §4.4) y su
cuerpo (``SolicitudConsulta``); el sobre ``Sobre[T]`` se define una única vez en
``app.contrato.sobre``. Aquí viven los nombres, el orden y los catálogos
cerrados de ``AGENT.md`` §5.2:

- ``SolicitudConsulta``: ``pregunta``, ``equipaje_id``, ``corte_utc`` y
  ``canal``. El canal es el catálogo ``APP``/``WEB`` de §2. El corte es
  opcional (sin él decide el servidor) pero, si llega, tiene que ser ISO-8601
  **con zona horaria**; se normaliza a UTC antes de calcular la huella
  canónica, así el mismo instante escrito en dos zonas es la misma carga
  (§4.2).
- ``ConsultaCopiloto``: la respuesta mixta de §5.2 —``consulta_id``,
  ``intencion``, ``corte_utc``, ``requiere_humano``, ``segmentos``, ``modo`` e
  ``idempotente``—. ``segmentos[].fuente`` es opcional porque las respuestas
  sin lectura al corte (``ACLARACION``, «Actualización pendiente») viajan
  **sin cita** (§6.2); cuando existe, es un objeto con las cuatro claves de
  §5.2 y ``url`` es su única clave opcional.

``consulta_id`` es **obligatorio** (§5.2 y §4.4 lo publican siempre): toda
respuesta ``200`` de la ruta queda registrada por ``public.registrar_consulta``,
incluidas las que §6.2 manda sin cita —las guardas de canal y «Actualización
pendiente»—, que ``009_consulta_fuente_opcional.sql`` ya admite en el almacén.
Por eso ``segmentos[].fuente`` sí sigue siendo opcional (esas respuestas viajan
sin cita) mientras ``consulta_id`` no admite nulo.

Este módulo no importa FastAPI, no habla SQL, no lee el reloj y no decide
códigos HTTP: la ruta traduce los rechazos al catálogo de §4.3.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, field_validator

#: ``canal`` de la consulta: catálogo de ``AGENT.md`` §2 (``consultas.csv``).
Canal = Literal["APP", "WEB"]
#: ``datos.intencion`` de §5.2.
Intencion = Literal[
    "ESTADO", "PROCEDIMIENTO", "MIXTA", "ACLARACION", "FUERA_DE_ALCANCE"
]
#: ``segmentos[].tipo`` de §5.2.
TipoSegmento = Literal[
    "ESTADO", "PROCEDIMIENTO", "ACLARACION", "ATENCION_HUMANA"
]
#: ``segmentos[].fuente.tipo`` de §5.2.
TipoFuente = Literal["ESCANEO", "DOCUMENTO"]
#: ``datos.modo`` de §5.2. Esta unidad solo produce ``ESTRUCTURADO``: no hay
#: clasificador externo (el catálogo se conserva completo para el contrato).
Modo = Literal["ESTRUCTURADO", "RESPALDO_ESTRUCTURADO", "CLASIFICADOR_EXTERNO"]

#: Formato del código de equipaje (§4.2).
PATRON_EQUIPAJE = re.compile(r"^BAG-(?:\d{6}|9\d{12})$")


class SolicitudConsulta(BaseModel):
    """Cuerpo de ``POST /api/v1/copiloto/consultas`` (§5.2).

    ``extra="forbid"``: una clave de más no puede colarse en la consulta. La
    longitud de ``pregunta`` y la ambigüedad de códigos ``BAG-`` las valida la
    capa pura ya commiteada (``app.servicios.copiloto_estado``), que conserva
    los motivos exactos de §5.2; aquí solo se fija la forma del cuerpo.
    """

    model_config = ConfigDict(extra="forbid")

    pregunta: str
    equipaje_id: str
    corte_utc: Optional[datetime] = None
    canal: Canal

    @field_validator("corte_utc")
    @classmethod
    def _en_utc(cls, valor: Optional[datetime]) -> Optional[datetime]:
        """Exige un instante con zona y lo normaliza a UTC (§2, §4.2)."""

        if valor is None:
            return None
        if valor.tzinfo is None or valor.utcoffset() is None:
            raise ValueError("corte_utc exige ISO-8601 con zona horaria (UTC, sufijo Z)")
        return valor.astimezone(timezone.utc)


class FuenteConsulta(BaseModel):
    """``segmentos[].fuente`` de §5.2: escaneo o documento, nunca ambos."""

    model_config = ConfigDict(extra="forbid")

    tipo: TipoFuente
    id: str
    referencia: str
    url: Optional[str]


class SegmentoConsulta(BaseModel):
    """Un segmento de la respuesta mixta (§5.2, §6.2).

    ``fuente`` es ``None`` en las respuestas que §6.2 manda sin cita (guardas de
    canal y «Actualización pendiente»); cuando existe, cita un escaneo
    confirmado del equipaje autorizado o un documento del JSON local.
    """

    model_config = ConfigDict(extra="forbid")

    tipo: TipoSegmento
    titulo: str
    mensaje: str
    fuente: Optional[FuenteConsulta]


class ConsultaCopiloto(BaseModel):
    """``datos`` de ``POST /api/v1/copiloto/consultas`` (§5.2).

    Los siete campos en el orden del contrato. ``consulta_id`` es obligatorio y
    ``idempotente`` lo fija el almacén (``false`` en la ejecución y ``true`` al
    repetir la clave, §4.2).
    """

    model_config = ConfigDict(extra="forbid")

    consulta_id: str
    intencion: Intencion
    corte_utc: str
    requiere_humano: bool
    segmentos: list[SegmentoConsulta]
    modo: Modo
    idempotente: bool


__all__ = [
    "Canal",
    "ConsultaCopiloto",
    "FuenteConsulta",
    "Intencion",
    "Modo",
    "PATRON_EQUIPAJE",
    "SegmentoConsulta",
    "SolicitudConsulta",
    "TipoFuente",
    "TipoSegmento",
]
