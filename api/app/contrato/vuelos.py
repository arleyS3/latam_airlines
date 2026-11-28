"""Tipos de ``datos`` del perfil retrospectivo por vuelo (T26 · S7).

Cada ruta declara **solo** su ``datos`` (§4.4) y el sobre ``Sobre[T]`` se define
una única vez en ``app/contrato/sobre.py``. Aquí vive el modelo de la respuesta
de ``GET /api/v1/vuelos/{vuelo_id}/perfil``, con los nombres y los límites de
``AGENT.md`` §6.1/§7.1 y de la migración ``013_perfil_vuelo.sql``:

- :class:`PerfilVuelo` publica **una** fila de ``interno.perfil_vuelo``: el
  grupo asignado al vuelo, la etiqueta corta de su centroide, la silueta del
  ``k`` elegido, el protocolo del lote, la identidad de la carga y el instante
  del servidor.
- El modelo **no admite** claves de más: ``extra="forbid"`` impide publicar por
  accidente un ``cluster`` interno, un centroide, un puntaje de riesgo o
  cualquier marca del almacén.
- **Esto no es un riesgo.** El perfil es análisis **retrospectivo** por vuelo
  (§6.1: «K-Means queda separado»): describe una operación ya terminada, no
  predice nada y no alimenta la variante ``riesgo`` del detalle de alerta. Por
  eso el vocabulario del modelo no incluye ``puntaje``, ``riesgo``,
  ``procedencia`` ni ``supera_umbral``: si alguna vez se agrega un puntaje, será
  otro modelo y otra ruta.

Este módulo no importa FastAPI, no habla SQL y no lee el reloj.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contrato.modelo import PATRON_INSTANTE

#: Formato del path y del campo ``vuelo_id`` (§4.2).
PATRON_VUELO = r"^VUE-(?:\d{4}|9\d{10})$"
#: Formato del protocolo del lote: ``kmeans++/semilla42/n_init50/sklearn1.9.1``
#: (el mismo ``CHECK`` de ``013_perfil_vuelo.sql``; el ``+`` es del nombre del
#: algoritmo).
PATRON_PROTOCOLO = r"^[0-9A-Za-z][0-9A-Za-z._+/-]{0,63}$"
#: Formato del identificador de carga: ``kmeans-`` más el hash del contenido.
PATRON_LOTE = r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$"
#: Longitud máxima de la etiqueta; el ``CHECK`` de ``013`` usa el mismo tope.
LARGO_MAXIMO_ETIQUETA = 160


class PerfilVuelo(BaseModel):
    """``datos`` de ``GET /api/v1/vuelos/{vuelo_id}/perfil`` (``T26``).

    Perfil **retrospectivo** de un vuelo: el grupo del lote K-Means, su etiqueta
    y la silueta del ``k`` elegido, con la procedencia del lote. No es una
    probabilidad, no es un puntaje de riesgo y no se recalcula por petición.
    """

    model_config = ConfigDict(extra="forbid")

    vuelo_id: str = Field(pattern=PATRON_VUELO)
    perfil: int = Field(
        ge=1,
        description="Número de grupo del lote K-Means (1…k); no es una categoría de riesgo.",
    )
    etiqueta: str = Field(
        min_length=1,
        max_length=LARGO_MAXIMO_ETIQUETA,
        description=(
            "Frase corta derivada de los dos rasgos dominantes del centroide; "
            "describe el dato, no un significado de negocio."
        ),
    )
    silueta: float = Field(
        description=(
            "Silueta del `k` elegido en el lote, en [-1, 1]: una medida de "
            "cohesión retrospectiva, no una probabilidad ni un riesgo."
        )
    )
    version_modelo: str = Field(
        pattern=PATRON_PROTOCOLO,
        description="Protocolo reproducible del lote (k-means++, semilla, n_init, versión de scikit-learn).",
    )
    lote: str = Field(
        pattern=PATRON_LOTE,
        description="Identificador estable del archivo cargado; dos cargas del mismo contenido comparten lote.",
    )
    calculado_en: str = Field(
        pattern=PATRON_INSTANTE,
        description="Instante del servidor, ISO-8601 UTC con `Z` y segundos.",
    )

    @field_validator("perfil", mode="before")
    @classmethod
    def _entero(cls, valor: object) -> int:
        """El perfil es un entero; un booleano o un decimal no lo son."""

        if isinstance(valor, bool) or not isinstance(valor, int):
            raise ValueError("se esperaba un entero")
        return valor

    @field_validator("silueta", mode="before")
    @classmethod
    def _numero_finito(cls, valor: object) -> float:
        """La silueta es un número finito: ni booleano, ni ``NaN``, ni infinito."""

        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("se esperaba un número finito")
        if not math.isfinite(float(valor)):
            raise ValueError("se esperaba un número finito")
        return float(valor)

    @field_validator("silueta")
    @classmethod
    def _acotado(cls, valor: float) -> float:
        """La silueta está acotada en ``[-1, 1]``."""

        if valor < -1 or valor > 1:
            raise ValueError("se esperaba una silueta en [-1, 1]")
        return valor


__all__ = [
    "LARGO_MAXIMO_ETIQUETA",
    "PATRON_LOTE",
    "PATRON_PROTOCOLO",
    "PATRON_VUELO",
    "PerfilVuelo",
]
