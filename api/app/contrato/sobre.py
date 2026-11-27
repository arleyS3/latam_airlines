"""Sobre único de respuesta (§4.1) y sus piezas: ``Meta``, ``Aviso`` y ``Lista``.

El sobre se define **una sola vez** aquí, como ``Sobre[T]`` genérico, y cada
ruta declara solo su ``datos`` (§4.4). Ningún router arma el diccionario a
mano: construye ``Sobre[T]`` y el orden de las cinco claves queda garantizado
por el modelo.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Generic, Literal, Optional, TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict, model_validator

from app.contrato import API
from app.contrato.modelos import ErrorApi

#: ``avisos[].nivel`` (§4.2).
Nivel = Literal["info", "atencion"]
#: ``meta.origen``: de dónde salieron los datos del sobre (§4.2, §9).
#:
#: ``postgres`` y ``semilla`` son orígenes de datos; ``servicio`` es el caso en
#: que la respuesta no lee el almacén (healthcheck y respuestas de error).
Origen = Literal["postgres", "semilla", "servicio"]

T = TypeVar("T")


def ahora_utc() -> str:
    """Instante UTC ISO-8601 con sufijo ``Z`` y precisión de segundos (§4.2)."""

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Aviso(BaseModel):
    """Elemento de ``avisos``: siempre presente, ``[]`` cuando no hay nada (§4.2)."""

    model_config = ConfigDict(extra="forbid")

    codigo: str
    nivel: Nivel
    mensaje: str


class Meta(BaseModel):
    """``meta`` con exactamente las siete claves y el orden de §4.1."""

    model_config = ConfigDict(extra="forbid")

    traza_id: str
    api: Literal["v1"]
    recurso: str
    generado_en: str
    corte_utc: Optional[str]
    origen: Origen
    version_datos: str


class Lista(BaseModel, Generic[T]):
    """Forma única de toda colección (§4.2): nunca un array en la raíz."""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    siguiente_cursor: Optional[str]


class Sobre(BaseModel, Generic[T]):
    """Sobre único de respuesta (§4.1): cinco claves, en este orden.

    ``ok`` es el discriminante y el modelo lo hace cumplir: con ``ok`` en
    ``true`` hay ``datos`` y ``error`` es ``null``; con ``ok`` en ``false`` hay
    ``error`` y ``datos`` es ``null``. Un sobre incoherente no se puede
    construir, así que tampoco se puede publicar.
    """

    model_config = ConfigDict(extra="forbid")

    ok: bool
    datos: Optional[T]
    error: Optional[ErrorApi]
    meta: Meta
    avisos: list[Aviso]

    @model_validator(mode="after")
    def _discriminante(self) -> "Sobre[T]":
        if self.ok and (self.datos is None or self.error is not None):
            raise ValueError(
                "ok=true exige datos no nulo y error nulo (AGENT.md §4.1)"
            )
        if not self.ok and (self.datos is not None or self.error is None):
            raise ValueError(
                "ok=false exige datos nulo y error no nulo (AGENT.md §4.1)"
            )
        return self


def traza_de_la_peticion(request: Request) -> str:
    """UUID v4 de la petición; el mismo en ``meta``, ``error`` y ``X-Traza-Id``.

    Se guarda en ``request.state`` para que la respuesta y un manejador de
    error de la misma petición informen el mismo identificador (§4.2).
    """

    traza_id = getattr(request.state, "traza_id", None)
    if traza_id is None:
        traza_id = str(uuid.uuid4())
        request.state.traza_id = traza_id
    return traza_id


def crear_meta(
    *,
    recurso: str,
    traza_id: str,
    origen: Origen,
    version_datos: str,
    corte_utc: Optional[str] = None,
) -> Meta:
    """Arma ``meta`` para una respuesta de esta petición."""

    return Meta(
        traza_id=traza_id,
        api=API,
        recurso=recurso,
        generado_en=ahora_utc(),
        corte_utc=corte_utc,
        origen=origen,
        version_datos=version_datos,
    )


def sobre_de_exito(
    *,
    datos: T,
    recurso: str,
    traza_id: str,
    origen: Origen,
    version_datos: str,
    corte_utc: Optional[str] = None,
    avisos: Optional[list[Aviso]] = None,
) -> "Sobre[T]":
    """Sobre de éxito: ``ok: true``, ``error`` nulo y los ``avisos`` del recurso."""

    return Sobre[T](
        ok=True,
        datos=datos,
        error=None,
        meta=crear_meta(
            recurso=recurso,
            traza_id=traza_id,
            origen=origen,
            version_datos=version_datos,
            corte_utc=corte_utc,
        ),
        avisos=list(avisos or []),
    )
