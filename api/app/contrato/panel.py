"""Tipos de ``datos`` del agregado de decisiones del panel (T3 · S1).

Cada ruta declara **solo** su ``datos`` (§4.4) y el sobre ``Sobre[T]`` se define
una única vez en ``app/contrato/sobre.py``. Aquí vive el modelo de la respuesta
de ``GET /api/v1/panel/decisiones``, con los nombres, el orden y los catálogos
que produce ``app.servicios.panel.ResumenDecisiones.como_dict``:

- :class:`PanelDecisiones` publica **agregados**: cuántas alertas se
  confirmaron, rechazaron o escalaron, cuántas por regla, la tasa de
  confirmación, los minutos hasta la decisión y cuántas siguen pendientes.
- ``extra="forbid"`` y el cierre por los dos lados impiden publicar por
  accidente una fila: ni ``alerta_id``, ni ``equipaje_id``, ni ``vuelo_id``, ni
  el ``motivo`` libre del operador, ni el puntaje de un caso.
- ``por_regla`` se cierra al catálogo de ``public.alerta.tipo_alerta``
  (``CARGA_SIN_ESCANEO``, ``ENTREGA_NO_CONFIRMADA``), la única columna de regla
  que el esquema restringe a un vocabulario controlado. Nunca agrega
  ``alerta.origen_alerta``, que ``003_alerta.sql`` documenta como texto libre
  del CSV: un valor fuera del catálogo es una violación de contrato, no una
  categoría nueva.
- Las tres claves de ``por_decision`` existen **siempre**, en el orden del
  catálogo de §5.6, aunque su conteo sea cero: un panel sin decisiones no
  desaparece, se publica en cero.

Este módulo no importa FastAPI, no habla SQL y no lee el reloj.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: Decisiones humanas del catálogo de §5.6, en su orden.
Decision = Literal["CONFIRMADA", "RECHAZADA", "ESCALADA"]
#: Reglas de la alerta: el catálogo cerrado de ``public.alerta.tipo_alerta``.
Regla = Literal["CARGA_SIN_ESCANEO", "ENTREGA_NO_CONFIRMADA"]
#: Aeropuertos del vocabulario de §2.
Aeropuerto = Literal["SCL", "LIM"]
#: Formato de ``desde_utc``: ISO-8601 UTC con ``Z`` y segundos (§4.2).
PATRON_INSTANTE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"

#: Las tres claves de ``por_decision``, en el orden en que se publican.
DECISIONES: tuple[str, ...] = ("CONFIRMADA", "RECHAZADA", "ESCALADA")
#: Decisiones que cuentan como pendientes de resolución (§5.6).
DECISION_PENDIENTE = "ESCALADA"


def _conteo(valor: object, campo: str) -> int:
    """Conteo del agregado: entero no negativo y nunca un booleano."""

    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        raise ValueError(f"{campo}: se esperaba un entero no negativo")
    return valor


def _numero(valor: object, campo: str) -> float:
    """Estadístico del agregado: número finito y no negativo."""

    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ValueError(f"{campo}: se esperaba un número finito")
    numero = float(valor)
    if not math.isfinite(numero) or numero < 0:
        raise ValueError(f"{campo}: se esperaba un número finito no negativo")
    return numero


class PanelDecisiones(BaseModel):
    """``datos`` de ``GET /api/v1/panel/decisiones`` (``T3``).

    Es el agregado de las decisiones humanas de alerta visibles para la
    identidad, no una vista por fila: el panel cuenta y resume, y no publica
    ningún identificador ni el texto que escribió el operador.
    """

    model_config = ConfigDict(extra="forbid")

    total: int = Field(ge=0)
    por_decision: dict[Decision, int]
    por_regla: dict[Regla, int]
    tasa_confirmacion: float | None = Field(
        default=None,
        description=(
            "CONFIRMADA / (CONFIRMADA + RECHAZADA); `null` sin decisiones "
            "cerradas. `ESCALADA` queda fuera del denominador."
        ),
    )
    minutos_promedio: float | None = Field(
        default=None, description="Tiempo medio hasta la decisión; `null` sin filas."
    )
    minutos_p90: float | None = Field(
        default=None,
        description="Percentil 90 por rango más cercano; `null` sin filas.",
    )
    pendientes: int = Field(ge=0)
    aeropuerto: Aeropuerto | None = Field(
        default=None,
        description=(
            "Alcance aplicado: el aeropuerto del operador, o `null` cuando la "
            "identidad no está acotada a uno (presentador)."
        ),
    )
    desde_utc: str | None = Field(
        default=None,
        pattern=PATRON_INSTANTE,
        description="Filtro temporal aplicado; `null` cuando no se filtró.",
    )

    @field_validator("total", "pendientes", mode="before")
    @classmethod
    def _entero(cls, valor: object) -> int:
        return _conteo(valor, "conteo")

    @field_validator("por_decision", "por_regla", mode="before")
    @classmethod
    def _conteos(cls, valor: object) -> object:
        """Los conteos por clave son enteros no negativos, nunca booleanos."""

        if not isinstance(valor, dict):
            raise ValueError("se esperaba un objeto de conteos")
        for clave, conteo in valor.items():
            if not isinstance(clave, str) or not clave:
                raise ValueError("se esperaba una clave de texto no vacío")
            _conteo(conteo, "conteo")
        return valor

    @field_validator("por_decision")
    @classmethod
    def _decisiones_cerradas(cls, valor: dict[str, int]) -> dict[str, int]:
        """Las tres decisiones del catálogo, presentes y en su orden."""

        if list(valor) != list(DECISIONES):
            raise ValueError(
                "por_decision: se esperaban las tres claves del catálogo (§5.6) "
                "en su orden"
            )
        return valor

    @field_validator("por_regla")
    @classmethod
    def _reglas_ordenadas(cls, valor: dict[str, int]) -> dict[str, int]:
        """Las reglas observadas, en orden alfabético: la publicación es estable."""

        if list(valor) != sorted(valor):
            raise ValueError("por_regla: se esperaban las claves en orden alfabético")
        return valor

    @field_validator("tasa_confirmacion", "minutos_promedio", "minutos_p90", mode="before")
    @classmethod
    def _estadistico(cls, valor: object) -> float | None:
        """Un estadístico es ``null`` o un número finito no negativo."""

        if valor is None:
            return None
        return _numero(valor, "estadístico")

    @field_validator("tasa_confirmacion")
    @classmethod
    def _tasa_acotada(cls, valor: float | None) -> float | None:
        """La tasa de confirmación es una proporción en ``[0, 1]``."""

        if valor is not None and valor > 1:
            raise ValueError("tasa_confirmacion: se esperaba una tasa en [0, 1]")
        return valor

    @model_validator(mode="after")
    def _coherente(self) -> "PanelDecisiones":
        """Coherencia interna del agregado, no solo la forma de cada campo."""

        if self.total != sum(self.por_decision.values()):
            raise ValueError("total: no coincide con la suma de por_decision")
        if self.pendientes != self.por_decision[DECISION_PENDIENTE]:
            raise ValueError("pendientes: no coincide con las alertas escaladas")
        conteos_regla = sum(self.por_regla.values())
        if conteos_regla and conteos_regla != self.total:
            raise ValueError("por_regla: los conteos no suman el total")
        return self


__all__ = [
    "Aeropuerto",
    "DECISIONES",
    "DECISION_PENDIENTE",
    "Decision",
    "PATRON_INSTANTE",
    "PanelDecisiones",
    "Regla",
]
