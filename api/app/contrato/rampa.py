"""Tipos de ``datos`` de las alertas de rampa (§5.3, §5.4, §9 · T07/T08/T16).

Cada ruta declara **solo** su ``datos`` (§4.4) y el sobre ``Sobre[T]`` se define
una única vez en ``app/contrato/sobre.py``; aquí viven los modelos tipados de
las dos rutas de rampa, con los nombres, el orden y los catálogos de
``AGENT.md``:

- :class:`AlertaResumen`: el item del listado ``GET /rampa/alertas`` (§5.3), con
  las diez claves del contrato y **sin** ``ruta`` ni ``riesgo``.
- :class:`AlertaDetalle`: el ``datos`` del detalle ``GET /rampa/alertas/{id}``
  (§5.4): las diez claves más ``ruta``, ``riesgo`` y ``confirmacion_requerida``.
  ``riesgo`` es opcional **solo** porque la matriz de §8 entrega a
  ``presentador`` el detalle sin esa clave: la ruta lo omite con
  ``response_model_exclude_unset`` y el ``operador`` siempre lo recibe.
- :class:`EvaluacionRuta`: el ``datos`` del what-if ``GET /rampa/ruta`` (§6.1):
  la ruta vigente, la ruta con el cierre, su delta, el aviso, una explicación
  segura y los cierres efectivos (:class:`AristaCerrada` y ``cerrar_nodo``).
  Reutiliza la forma ya commiteada de ``RutaAlerta``/``PasoRuta``.

El listado y el detalle son deliberadamente **independientes**: no comparten
forma ni esquema, de modo que un campo nuevo en uno no se filtra al otro.
``extra="forbid"`` cierra el contrato por ambos lados: un ``datos`` con una
clave de más no se puede construir ni publicar.

``riesgo`` es una **unión discriminada por ``disponible``** (§5.4, §6.1): el
catálogo de valores posibles se publica tipado en el OpenAPI, de modo que el
cliente TypeScript derivado (§9) distingue las dos variantes sin mirar dentro
del objeto.

- :class:`RiesgoNoDisponibleAlerta` (``disponible: false``): solo ``motivo``;
  no admite ``puntaje``, ``umbral``, ``supera_umbral`` ni ``modelo``.
- :class:`RiesgoDisponibleAlerta` (``disponible: true``, SVM RBF ``C=0.1``):
  las seis claves de §5.4. El modelo **no** admite claves internas (``causa``,
  ``observado_en``, ``disponible_desde``, ``txid_insercion``) y exige números
  finitos —un booleano no es un margen—, ``supera_umbral`` booleano y
  ``corte_utc`` en UTC con ``Z`` y segundos.

Los catálogos cerrados son los del vocabulario de §2 y ``riesgo``/``ruta`` los
de §5.4/§6.1. Este módulo no importa FastAPI, no habla SQL y no lee el reloj.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: Catálogo cerrado de ``aeropuerto`` (§2).
Aeropuerto = Literal["SCL", "LIM"]
#: Catálogo cerrado de ``tipo_alerta`` (§2).
TipoAlerta = Literal["CARGA_SIN_ESCANEO", "ENTREGA_NO_CONFIRMADA"]
#: Catálogo cerrado de ``prioridad`` (§2); ``ALTA`` primero en el orden de §5.3.
PrioridadAlerta = Literal["ALTA", "MEDIA"]
#: Catálogo cerrado de ``estado_alerta`` (§2): flujo documentado de la decisión.
#:
#: ``PENDIENTE_REVISION`` sigue siendo el valor inicial; ``EN_REVISION`` es el
#: estado de una alerta escalada y ``CONFIRMADA``/``RECHAZADA`` los terminales
#: (``011_decision_alerta.sql``). El catálogo es uno solo para el listado, el
#: detalle y la decisión: la misma alerta publica siempre el valor almacenado.
EstadoAlerta = Literal[
    "PENDIENTE_REVISION", "EN_REVISION", "CONFIRMADA", "RECHAZADA"
]
#: Catálogo cerrado de la decisión humana de una alerta (``011``).
DecisionAlerta = Literal["CONFIRMADA", "RECHAZADA", "ESCALADA"]
#: Tope del motivo libre de la decisión: opcional y acotado.
MOTIVO_MAXIMO = 500
#: Forma canónica de un UUID (decisiones y claves de idempotencia).
PATRON_UUID = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


class AlertaResumen(BaseModel):
    """Item de ``GET /api/v1/rampa/alertas`` (§5.3, §9).

    Las diez claves del listado, en el orden del contrato. ``nodo_objetivo`` es
    destino de verificación, no ubicación de la maleta (§2).
    """

    model_config = ConfigDict(extra="forbid")

    alerta_id: str
    aeropuerto: Aeropuerto
    tipo_alerta: TipoAlerta
    prioridad: PrioridadAlerta
    estado_alerta: EstadoAlerta
    fecha_alerta_utc: str
    equipaje_id: str
    vuelo_id: str
    ultimo_nodo_confirmado: str
    nodo_objetivo: str


class PasoRuta(BaseModel):
    """Un paso de la ruta A*: nodo y zona del grafo de rampa (§6.1)."""

    model_config = ConfigDict(extra="forbid")

    nodo_id: str
    nombre_zona: str


class RutaAlerta(BaseModel):
    """``ruta`` de §5.4: la salida del Centinela, redondeada a 3 decimales.

    ``None`` en ``datos.ruta`` significa que el último nodo confirmado y el
    destino de verificación no comparten camino activo (``SIN_RUTA_INTERNA``).
    """

    model_config = ConfigDict(extra="forbid")

    algoritmo: Literal["A*"]
    minutos: float
    pasos: list[PasoRuta]


#: Patrón de ``riesgo.corte_utc``: ISO-8601 UTC con ``Z`` y segundos (§4.2).
PATRON_CORTE_UTC = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"


class RiesgoNoDisponibleAlerta(BaseModel):
    """``riesgo`` cuando no hay predicción evidenciada al corte (§5.4).

    Es la variante estable y genérica: no publica puntaje, umbral, modelo ni
    ningún instante interno, y su ``motivo`` es el texto único del contrato.
    """

    model_config = ConfigDict(extra="forbid")

    disponible: Literal[False]
    motivo: str


class RiesgoDisponibleAlerta(BaseModel):
    """``riesgo`` con el puntaje persistido y evidenciado (§5.4, §6.1).

    Solo las seis claves públicas de §5.4, en su orden. ``extra="forbid"``
    impide publicar por accidente la causa interna o las marcas del almacén
    (``observado_en``, ``disponible_desde``, ``txid_insercion``).
    ``supera_umbral`` informa, no decide: la revisión la ordena el operador.
    """

    model_config = ConfigDict(extra="forbid")

    disponible: Literal[True]
    puntaje: float
    umbral: float
    supera_umbral: bool
    modelo: str
    corte_utc: str = Field(
        pattern=PATRON_CORTE_UTC,
        description="Corte de las predictivas, ISO-8601 UTC con `Z` y segundos.",
    )

    @field_validator("puntaje", "umbral", mode="before")
    @classmethod
    def _margen_finito(cls, valor: object) -> float:
        """Un margen es un número finito: ni booleano, ni texto, ni ``NaN``."""

        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("se esperaba un número finito")
        if not math.isfinite(float(valor)):
            raise ValueError("se esperaba un número finito")
        return float(valor)


#: ``riesgo`` de §5.4: unión discriminada por ``disponible`` (§9).
RiesgoAlerta = Annotated[
    Union[RiesgoNoDisponibleAlerta, RiesgoDisponibleAlerta],
    Field(discriminator="disponible"),
]


class AristaCerrada(BaseModel):
    """Un arco dirigido suprimido por el what-if de cierre (§6.1).

    ``aristas_cerradas`` publica el cierre **efectivo**: los arcos nombrados en
    la petición más los incidentes de cada ``cerrar_nodo``, ordenados y sin
    duplicados. El what-if no persiste nada (``app.servicios.cierre``).
    """

    model_config = ConfigDict(extra="forbid")

    nodo_origen: str
    nodo_destino: str


class EvaluacionRuta(BaseModel):
    """``datos`` de ``GET /api/v1/rampa/ruta`` (what-if de cierre, §6.1).

    El resultado de ``app.servicios.cierre.evaluar_cierre`` sin su diagnóstico
    interno: la ruta vigente, la ruta con el cierre aplicado, el delta en
    minutos, el aviso de §6.1 (``SIN_RUTA_INTERNA`` cuando no queda ruta), una
    explicación segura y los cierres efectivos. ``ruta_antes``/``ruta_despues``
    usan la forma ya commiteada de ``RutaAlerta`` y sus ``pasos``; ``aviso`` y
    ``explicacion`` nunca afirman pérdida ni un cierre real.
    """

    model_config = ConfigDict(extra="forbid")

    origen: str
    destino: str
    ruta_antes: Optional[RutaAlerta]
    ruta_despues: Optional[RutaAlerta]
    delta_minutos: Optional[float]
    aviso: Optional[str]
    explicacion: str
    aristas_cerradas: list[AristaCerrada]
    nodos_cerrados: list[str]

    @field_validator("delta_minutos", mode="before")
    @classmethod
    def _delta_finito(cls, valor: object) -> object:
        """El delta es un número finito o ``null``: ni booleano ni ``NaN``."""

        if valor is None:
            return None
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("se esperaba un número finito")
        if not math.isfinite(float(valor)):
            raise ValueError("se esperaba un número finito")
        return float(valor)


class MotivoAlerta(BaseModel):
    """``motivo`` del detalle: la alerta explicada en lenguaje operativo (S3).

    Tres claves, en este orden. ``texto`` es una sola frase que el operador de
    rampa entiende, construida en el servidor con los datos de la alerta (horas
    en UTC y, cuando la zona importa, ``nombre_zona``); nunca contiene nombres
    del catálogo interno, identificadores ni conceptos SQL. ``referencia_utc``
    es el instante que mira la regla y ``minutos`` lo transcurrido entre ese
    instante y ``fecha_alerta_utc``, como entero no negativo.
    """

    model_config = ConfigDict(extra="forbid")

    texto: str
    referencia_utc: str = Field(
        pattern=PATRON_CORTE_UTC,
        description=(
            "Instante que mira la regla de la alerta, ISO-8601 UTC con `Z` y "
            "segundos."
        ),
    )
    minutos: int = Field(
        ge=0,
        description=(
            "Minutos completos entre `referencia_utc` y `fecha_alerta_utc`; "
            "nunca negativos."
        ),
    )


class AlertaDetalle(BaseModel):
    """``datos`` de ``GET /api/v1/rampa/alertas/{id}`` (§5.4, §9, S3).

    Las diez claves de ``AlertaResumen`` más ``ruta``, ``riesgo``,
    ``confirmacion_requerida``, ``motivo`` y ``antiguedad_min``, en ese orden:
    las trece claves previas conservan nombre, orden y valor, y las dos nuevas
    se publican al final (``motivo`` explica la alerta en lenguaje operativo y
    ``antiguedad_min`` informa su antigüedad al corte de la petición).
    ``riesgo`` es interno y orientativo:
    ``supera_umbral`` informa, no decide; la revisión la ordena el operador
    (§6.1). ``riesgo`` se declara opcional porque §8 le entrega a
    ``presentador`` el detalle **sin** esa clave; el ``operador`` la recibe
    siempre y la ruta la publica omitiéndola o no mediante
    ``response_model_exclude_unset``. La unión discriminada por ``disponible``
    cierra la forma en el OpenAPI publicado.
    """

    model_config = ConfigDict(extra="forbid")

    alerta_id: str
    aeropuerto: Aeropuerto
    tipo_alerta: TipoAlerta
    prioridad: PrioridadAlerta
    estado_alerta: EstadoAlerta
    fecha_alerta_utc: str
    equipaje_id: str
    vuelo_id: str
    ultimo_nodo_confirmado: str
    nodo_objetivo: str
    ruta: Optional[RutaAlerta]
    riesgo: Optional[RiesgoAlerta] = None
    confirmacion_requerida: bool
    motivo: MotivoAlerta
    antiguedad_min: int = Field(
        ge=0,
        description=(
            "Minutos completos entre `fecha_alerta_utc` y el corte efectivo de "
            "la petición; nunca negativos (una alerta recién emitida vale 0)."
        ),
    )


class SolicitudDecision(BaseModel):
    """Cuerpo de ``POST /api/v1/rampa/alertas/{id}/decision`` (``011``).

    Solo ``decision`` (catálogo cerrado) y un ``motivo`` opcional y acotado. El
    cuerpo no lleva la identidad, el aeropuerto, el instante ni la ruta: eso lo
    aporta la ruta ya autenticada y el servidor. ``extra="forbid"`` cierra el
    contrato: una clave de más es ``PETICION_INVALIDA`` (400).
    """

    model_config = ConfigDict(extra="forbid")

    decision: DecisionAlerta
    motivo: Optional[str] = Field(default=None, max_length=MOTIVO_MAXIMO)

    @field_validator("motivo", mode="before")
    @classmethod
    def _motivo_acotado(cls, valor: object) -> Optional[str]:
        """Motivo opcional: texto no vacío, recortado y de 500 como máximo."""

        if valor is None:
            return None
        if not isinstance(valor, str):
            raise ValueError("se esperaba texto")
        limpio = valor.strip()
        if not limpio:
            raise ValueError("el motivo no puede estar vacío")
        return limpio


class DecisionRegistrada(BaseModel):
    """``datos`` de ``GET /api/v1/rampa/alertas/{id}/decision`` (``011``).

    Los nombres son los de la tabla de auditoría (§4.2): el registro guarda lo
    que el operador **vio** al decidir, no una vista recalculada. ``ruta_pasos``
    es el snapshot de la ruta A* (§6.1) y ``riesgo_puntaje`` solo viaja cuando
    ``riesgo_mostrado`` es cierto (§5.4).
    """

    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(pattern=PATRON_UUID)
    alerta_id: str
    decision: DecisionAlerta
    aeropuerto: Aeropuerto
    decidido_en: str = Field(
        pattern=PATRON_CORTE_UTC,
        description="Instante del servidor, ISO-8601 UTC con `Z` y segundos.",
    )
    motivo: Optional[str]
    ruta_minutos: Optional[float]
    ruta_pasos: list[PasoRuta]
    riesgo_mostrado: bool
    riesgo_puntaje: Optional[float]

    @field_validator("ruta_minutos", "riesgo_puntaje", mode="before")
    @classmethod
    def _numero_finito(cls, valor: object) -> object:
        """Minutos y puntaje son números finitos: ni booleanos ni ``NaN``."""

        if valor is None:
            return None
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("se esperaba un número finito")
        if not math.isfinite(float(valor)):
            raise ValueError("se esperaba un número finito")
        return float(valor)


class DecisionEjecutada(DecisionRegistrada):
    """``datos`` del ``POST``: el registro más el indicador de §4.2.

    ``idempotente`` es ``false`` la primera vez y ``true`` cuando la petición
    repitió su ``Idempotency-Key`` con el mismo cuerpo y no volvió a escribir.
    """

    idempotente: bool



__all__ = [
    "Aeropuerto",
    "AlertaDetalle",
    "AlertaResumen",
    "AristaCerrada",
    "DecisionAlerta",
    "DecisionEjecutada",
    "DecisionRegistrada",
    "EstadoAlerta",
    "EvaluacionRuta",
    "MOTIVO_MAXIMO",
    "MotivoAlerta",
    "PATRON_CORTE_UTC",
    "PATRON_UUID",
    "PasoRuta",
    "PrioridadAlerta",
    "RiesgoAlerta",
    "RiesgoDisponibleAlerta",
    "RiesgoNoDisponibleAlerta",
    "RutaAlerta",
    "SolicitudDecision",
    "TipoAlerta",
]
