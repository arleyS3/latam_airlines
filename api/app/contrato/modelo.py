"""Tipos de ``datos`` de las métricas publicadas del modelo (T25 · S7·S8).

Cada ruta declara **solo** su ``datos`` (§4.4) y el sobre ``Sobre[T]`` se define
una única vez en ``app/contrato/sobre.py``. Aquí vive el modelo de la respuesta
de ``GET /api/v1/modelo/metricas``, con los nombres, el orden y los catálogos de
``AGENT.md`` §6.1 y de la migración ``012_metricas_modelo.sql``:

- :class:`MetricasModelo` publica **una fila de auditoría por lote publicado**:
  modelo, versión, umbral fijado por F2 en validación, partición, tamaño de las
  tres particiones, F2 y AP de validación, puntajes publicados, evidencias
  registradas, ``calculado_en`` del servidor y la bandera
  ``puntajes_legibles``.
- El modelo **no admite** datos por fila: ``extra="forbid"`` impide publicar por
  accidente el ``equipaje_id``/``vuelo_id`` de una maleta, su puntaje, su
  umbral individual o las marcas internas del almacén (``txid_insercion``,
  ``observado_en``, ``disponible_desde``).
- Los catálogos son los de §6.1 (modelo ``SVM-RBF-C0.1``) y los de
  ``012_metricas_modelo.sql`` (partición ``prueba``, la única que se publica).
  Un valor fuera del catálogo es una violación de contrato, no una variante.

Este módulo no importa FastAPI, no habla SQL y no lee el reloj.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: Modelo de procedencia del lote; catálogo cerrado de §6.1/``005``.
Modelo = Literal["SVM-RBF-C0.1"]
#: Partición publicada; solo la reservada (held-out) es comparable al umbral.
Particion = Literal["prueba"]
#: Formato de ``calculado_en``: ISO-8601 UTC con ``Z`` y segundos (§4.2).
PATRON_INSTANTE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
#: Formato de la versión del artefacto (el mismo de ``005``/``012``).
PATRON_VERSION = r"^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$"


class MetricasModelo(BaseModel):
    """``datos`` de ``GET /api/v1/modelo/metricas`` (``T25``).

    Es la auditoría del **último lote publicado**, no una vista recalculada: el
    servicio no entrena ni infiere. ``f2_validacion`` y ``ap_validacion`` son
    las métricas medidas en validación por el cuaderno predictivo;
    ``puntajes_legibles`` informa si hoy existe algún puntaje legible por la
    ruta del detalle, sin publicar ningún puntaje.
    """

    model_config = ConfigDict(extra="forbid")

    modelo: Modelo
    version_modelo: str = Field(pattern=PATRON_VERSION)
    umbral: float
    particion: Particion
    filas_entrenamiento: int = Field(ge=1)
    filas_validacion: int = Field(ge=1)
    filas_prueba: int = Field(ge=1)
    f2_validacion: float
    ap_validacion: float
    puntajes_publicados: int = Field(ge=0)
    evidencias_registradas: int = Field(ge=0)
    calculado_en: str = Field(
        pattern=PATRON_INSTANTE,
        description="Instante del servidor, ISO-8601 UTC con `Z` y segundos.",
    )
    puntajes_legibles: bool

    @field_validator("umbral", "f2_validacion", "ap_validacion", mode="before")
    @classmethod
    def _numero_finito(cls, valor: object) -> float:
        """Un umbral o una métrica es un número finito: ni booleano ni ``NaN``."""

        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("se esperaba un número finito")
        if not math.isfinite(float(valor)):
            raise ValueError("se esperaba un número finito")
        return float(valor)

    @field_validator("f2_validacion", "ap_validacion")
    @classmethod
    def _acotado(cls, valor: float) -> float:
        """F2 y AP son métricas acotadas en ``[0, 1]``."""

        if valor < 0 or valor > 1:
            raise ValueError("se esperaba una métrica en [0, 1]")
        return valor

    @field_validator("puntajes_legibles", mode="before")
    @classmethod
    def _booleano(cls, valor: object) -> bool:
        """La bandera es un booleano, no un entero que se disfrace de tal."""

        if not isinstance(valor, bool):
            raise ValueError("se esperaba un booleano")
        return valor


__all__ = [
    "MetricasModelo",
    "Modelo",
    "PATRON_INSTANTE",
    "PATRON_VERSION",
    "Particion",
]
