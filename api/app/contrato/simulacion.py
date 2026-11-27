"""Tipos del avance de simulación (§5.5 · T13 · S8).

La ruta ``POST /api/v1/simulacion/avanzar`` declara **solo** su ``datos``
(:class:`AvanceSimulacion`) y su cuerpo (:class:`SolicitudAvance`); el sobre
``Sobre[T]`` se define una única vez en ``app.contrato.sobre`` (§4.4). Aquí se
fijan las dos formas del contrato y las dos validaciones que ``AGENT.md`` §5.5
exige antes de tocar el almacén:

- **``pasos``**: entero, por defecto ``1``, entre 1 y 100000. El rango es el de
  ``public.avanzar_simulacion`` (``004_simulacion.sql``) y el tipo es estricto:
  ``"1"``, ``1.5`` y ``true`` no son un entero del contrato, así que se
  rechazan con ``400 PETICION_INVALIDA`` en vez de convertirse en silencio.
- **``hasta_utc``**: opcional, ISO-8601 **con zona horaria**; se normaliza a
  UTC antes de llamar a la función. Una fecha sin zona o sin instante (fecha
  sola) se rechaza: el cliente sabría que su tope no se aplicó como pidió. El
  mismo instante escrito en otra zona produce la misma carga canónica en la
  función, así que repetir la clave con él no duplica nada.
- **``Idempotency-Key``**: UUID **v4** en forma canónica (§5.5). Se reutiliza
  ``app.contrato.idempotencia.clave_de_idempotencia`` para el ausente, la forma
  y la normalización a minúsculas, y aquí solo se añade la versión que el
  avance exige. No hay almacén de idempotencia en esta capa: la única autoridad
  es la función SQL (§7.4), que deduplica por alcance + clave.

Este módulo no importa FastAPI, no habla SQL, no lee el reloj y no decide
códigos HTTP: la ruta traduce sus rechazos al catálogo de §4.3.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contrato.idempotencia import (
    CABECERA,
    RechazoDeIdempotencia,
    clave_de_idempotencia,
)
from app.contrato.modelos import CodigoError

#: Motivo de rechazo propio de §5.5: la clave es un UUID, pero no v4.
MOTIVO_NO_V4 = "no_es_uuid_v4"
#: Rango de ``pasos`` de la función SQL (``004_simulacion.sql``).
PASOS_MINIMO = 1
PASOS_MAXIMO = 100000
#: ``pasos`` del contrato cuando el cuerpo lo omite (§5.5).
PASOS_POR_DEFECTO = 1


class SolicitudAvance(BaseModel):
    """Cuerpo de ``POST /api/v1/simulacion/avanzar`` (§5.5).

    ``extra="forbid"``: una clave de más —``origen``, por ejemplo— no puede
    colarse en el avance; el origen lo fija la ruta como ``MANUAL``.
    """

    model_config = ConfigDict(extra="forbid")

    pasos: int = Field(
        default=PASOS_POR_DEFECTO,
        strict=True,
        ge=PASOS_MINIMO,
        le=PASOS_MAXIMO,
        description=(
            "Intervalos de 5 minutos a avanzar: entero entre 1 y 100000 "
            "(1 por defecto)."
        ),
    )
    hasta_utc: Optional[datetime] = Field(
        default=None,
        description=(
            "Tope opcional ISO-8601 con zona horaria; solo recorta el avance, "
            "nunca retrocede el reloj."
        ),
    )

    @field_validator("hasta_utc")
    @classmethod
    def _en_utc(cls, valor: Optional[datetime]) -> Optional[datetime]:
        """Exige un instante con zona y lo normaliza a UTC (§4.2, §5.5)."""

        if valor is None:
            return None
        if valor.tzinfo is None or valor.utcoffset() is None:
            raise ValueError(
                "hasta_utc exige ISO-8601 con zona horaria (UTC, sufijo Z)"
            )
        return valor.astimezone(timezone.utc)

    def como_parametros(self) -> tuple[int, Optional[datetime]]:
        """``(pasos, hasta_utc)`` ya validados, listos para la función SQL."""

        return self.pasos, self.hasta_utc


class AvanceSimulacion(BaseModel):
    """``datos`` de ``POST /api/v1/simulacion/avanzar`` (§5.5).

    Los ocho campos del contrato, en su orden. ``eventos_generados`` y
    ``alertas_generadas`` son **conteos de visibilidad** del intervalo
    ``(reloj_anterior, reloj_nuevo]``, no filas creadas por el simulador: el
    histórico ya está cargado (`api/datos/SIMULACION.md`, §5). ``idempotente``
    lo fija la función SQL: ``false`` en la ejecución y ``true`` al repetir la
    clave o al llamar a una simulación ``TERMINAL``.
    """

    model_config = ConfigDict(extra="forbid")

    simulacion_id: str
    paso: int
    reloj_utc: str
    estado: Literal["EN_CURSO", "TERMINAL"]
    idempotente: bool
    eventos_generados: int
    alertas_generadas: int
    proximo_paso_utc: Optional[str]


def clave_v4(valor: Optional[str]) -> str:
    """``Idempotency-Key`` de §5.5: UUID v4 canónico en minúsculas.

    Delega en el módulo de idempotencia el ausente, la forma canónica y la
    normalización; agrega solo la versión. Levanta el rechazo de
    :class:`RechazoDeIdempotencia` —código y motivo, sin el valor recibido—,
    que la ruta publica con el error único de §4.3.
    """

    clave = clave_de_idempotencia(valor)
    if uuid.UUID(clave).version != 4:
        raise RechazoDeIdempotencia(CodigoError.PETICION_INVALIDA, MOTIVO_NO_V4)
    return clave


__all__ = [
    "AvanceSimulacion",
    "CABECERA",
    "MOTIVO_NO_V4",
    "PASOS_MAXIMO",
    "PASOS_MINIMO",
    "PASOS_POR_DEFECTO",
    "SolicitudAvance",
    "clave_v4",
]
