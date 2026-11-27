"""Panel agregado de decisiones y vigilancia del modelo (T33 · S7/S3).

Dos funciones **puras** y deterministas de solo biblioteca estándar. No hablan
SQL, no usan HTTP, no autentican, no leen el reloj, no leen ``datasets/`` ni
escriben nada: el llamador entrega registros **ya autorizados** por la capa de
permisos (§8) y esta capa solo agrega y serializa. Son independientes del orden
de las filas, así que repetir el cálculo con las mismas filas barajadas produce
exactamente el mismo ``como_dict`` (mismas claves en el mismo orden).

``resumen_decisiones(registros, *, aeropuerto=None, desde_utc=None)``
--------------------------------------------------------------------
Agrega decisiones humanas de alerta (§5.6, ``decision_alerta``) sin publicar
ninguna fila:

- ``por_decision``: cuántas alertas terminaron en ``CONFIRMADA``, ``RECHAZADA``
  y ``ESCALADA``. Las tres claves existen siempre, con cero si no hay casos.
- ``por_regla``: cuántas decisiones corresponden a cada ``tipo_alerta``
  (la regla que disparó la alerta), con las claves observadas en orden
  alfabético. Una regla sin casos no se inventa.
- ``tasa_confirmacion``: ``CONFIRMADA / (CONFIRMADA + RECHAZADA)``. ``ESCALADA``
  se excluye del denominador porque todavía no es un cierre; con denominador
  cero la tasa es ``null``, nunca ``0`` ni ``1``.
- ``minutos_promedio`` y ``minutos_p90``: tiempo hasta la decisión de **todas**
  las filas incluidas (también las escaladas, que sí consumieron tiempo de
  operador). ``p90`` usa rango más cercano sobre los minutos ordenados; ambos
  son ``null`` sin filas.
- ``pendientes``: alertas que siguen esperando resolución, es decir las
  ``ESCALADA`` (la alerta queda en ``EN_REVISION``, §5.6).

Para un operador, esto responde «cuánto se cierra, cuánto se rechaza, cuánto
queda colgado y cuánto tarda la revisión» por aeropuerto o por ventana de
tiempo. Lo que **no** prueba: no mide acierto de la alerta (no hay verdad de
referencia en la decisión), no atribuye la demora a una persona ni a un turno,
no distingue alertas buenas de malas y no demuestra causalidad entre la regla y
el resultado. Una tasa alta de confirmación no significa que la alerta fuera
correcta: solo que el operador la confirmó.

``vigilancia_modelo(pares)``
----------------------------
Vigila un lote de predicciones ya puntuadas contra el desenlace observado:

- ``con_puntaje``: casos con puntaje **disponible** al corte (``disponible`` y
  ``puntaje`` no nulo). Un puntaje que existía pero no estaba disponible para el
  operador cuenta como ``sin_puntaje``: el panel vigila lo que se publicó.
- ``evaluados``: casos que entran a la matriz de confusión
  (``con_puntaje`` y con ``incidencia_final`` conocida).
- ``verdaderos_positivos`` / ``falsos_positivos`` / ``verdaderos_negativos`` /
  ``falsos_negativos``: matriz de confusión de ``supera_umbral`` (``puntaje >=
  umbral``, comparación inclusiva como en :mod:`app.servicios.riesgo`) contra
  ``incidencia_final``.
- ``excluidos``: ``sin_puntaje`` (no había puntaje disponible, tenga o no
  desenlace) y ``sin_desenlace`` (había puntaje, pero la incidencia final aún no
  se conoce). Un caso sin puntaje y sin desenlace se cuenta una sola vez, en
  ``sin_puntaje``; la suma cuadra: ``casos = con_puntaje + sin_puntaje`` y
  ``con_puntaje = evaluados + sin_desenlace``.
- ``precision`` y ``recall``: ``VP / (VP + FP)`` y ``VP / (VP + FN)``. Son
  ``null`` cuando el denominador es cero (sin positivos predichos o sin
  positivos reales): no se inventa una tasa.
- ``umbral``: el umbral **en vigor** del lote (``null`` sin pares). Si el lote
  mezcla umbrales distintos el panel se detiene con error tipado: no hay una
  política única que vigilar.
- ``modelo``: la etiqueta de procedencia (``SVM-RBF-C0.1``, §6.1), reutilizada
  de :mod:`app.servicios.riesgo`.

Para un operador, esto responde «cuántas veces la marca del modelo coincidió con
el desenlace y cuántas se adelantó o se quedó corta». Lo que **no** prueba: el
puntaje es un margen del SVM, no una probabilidad, así que ``precision`` y
``recall`` no son tasas calibradas ni se extrapolan a pasajeros reales; la
incidencia final puede tener retraso o sesgo de registro; el panel no ajusta el
umbral, no entrena, no decide la revisión y no demuestra que el modelo cause el
desenlace. Un lote pequeño o desbalanceado produce métricas inestables aunque no
sean ``null``.

Salida sin puntajes por fila: ninguna clave publicada es un identificador de
equipaje, alerta, vuelo o evento, y no se emite el puntaje de ningún caso. El
``umbral`` es el de la política del lote, no un puntaje individual.

Errores: :class:`ErrorPanel` y sus especializaciones :class:`ErrorDecisiones` y
:class:`ErrorVigilancia`. Se lanzan por minutos negativos o no finitos,
decisiones fuera del catálogo, filtros inválidos, entradas de vigilancia
incoherentes y lotes con más de un umbral; nunca por datos ausentes que solo
degradan a conteos en cero o tasas ``null``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping

from app.servicios.estado import formatear_utc
from app.servicios.rampa import AEROPUERTOS
from app.servicios.riesgo import MODELO_ESPERADO

#: Catálogo cerrado de decisiones humanas (§5.6): solo estas tres cierran o
#: escalan una alerta; cualquier otro valor es un error, no una categoría nueva.
DECISIONES: tuple[str, ...] = ("CONFIRMADA", "RECHAZADA", "ESCALADA")

#: Decisión que deja la alerta abierta en ``EN_REVISION`` (§5.6).
DECISION_PENDIENTE = "ESCALADA"

#: Motivos de exclusión de la vigilancia, en orden fijo.
MOTIVOS_EXCLUSION: tuple[str, ...] = ("sin_puntaje", "sin_desenlace")

#: Etiqueta del modelo de procedencia, reutilizada del catálogo de riesgo (§6.1).
MODELO = MODELO_ESPERADO


class ErrorPanel(ValueError):
    """La entrada del panel no es un agregado computable y coherente."""


class ErrorDecisiones(ErrorPanel):
    """Registro de decisión o filtro fuera del catálogo y los formatos."""


class ErrorVigilancia(ErrorPanel):
    """Par de vigilancia incoherente o lote con umbrales distintos."""


def _es_numero_finito(valor: object) -> bool:
    # ``bool`` es subclase de ``int``: ``True`` no es un minuto ni un puntaje.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False
    return math.isfinite(float(valor))


def _verificar_instante_utc(valor: object, campo: str) -> datetime:
    if not isinstance(valor, datetime):
        raise ErrorPanel(
            f"{campo}: se esperaba datetime, llegó {type(valor).__name__}."
        )
    if valor.tzinfo is None or valor.utcoffset() is None:
        raise ErrorPanel(
            f"{campo}: falta la zona horaria; toda fecha viaja en UTC (§2)."
        )
    return valor


def _verificar_texto(valor: object, campo: str) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorPanel(f"{campo}: se esperaba un texto no vacío, llegó {valor!r}.")
    return valor


@dataclass(frozen=True)
class RegistroDecision:
    """Una decisión humana **ya autorizada** de una alerta (§5.6).

    ``decision``, ``tipo_alerta``, ``aeropuerto`` y ``minutos_hasta_decision``
    son los cuatro campos que agrega :func:`resumen_decisiones`.
    ``decidido_en`` es opcional y solo hace falta para el filtro ``desde_utc``;
    si no se filtra por fecha, el registro puede omitirlo.
    """

    decision: str
    tipo_alerta: str
    aeropuerto: str
    minutos_hasta_decision: float
    decidido_en: datetime | None = None

    def __post_init__(self) -> None:
        if self.decision not in DECISIONES:
            raise ErrorDecisiones(
                f"decision: {self.decision!r} no está en {DECISIONES!r} (§5.6)."
            )
        _verificar_texto(self.tipo_alerta, "tipo_alerta")
        if self.aeropuerto not in AEROPUERTOS:
            raise ErrorDecisiones(
                f"aeropuerto: {self.aeropuerto!r} no está en {AEROPUERTOS!r} (§2)."
            )
        if not _es_numero_finito(self.minutos_hasta_decision):
            raise ErrorDecisiones(
                "minutos_hasta_decision: se esperaba un número finito de minutos."
            )
        minutos = float(self.minutos_hasta_decision)
        if minutos < 0:
            raise ErrorDecisiones(
                "minutos_hasta_decision: no puede ser negativo; el reloj de la "
                "alerta precede a la decisión."
            )
        object.__setattr__(self, "minutos_hasta_decision", minutos)
        if self.decidido_en is not None:
            _verificar_instante_utc(self.decidido_en, "decidido_en")


@dataclass(frozen=True)
class ResumenDecisiones:
    """Agregado de decisiones humanas; nunca una fila ni un identificador."""

    total: int
    por_decision: Mapping[str, int]
    por_regla: Mapping[str, int]
    tasa_confirmacion: float | None
    minutos_promedio: float | None
    minutos_p90: float | None
    pendientes: int
    aeropuerto: str | None = None
    desde_utc: datetime | None = None

    def como_dict(self) -> dict[str, object]:
        """Agregado JSON-nativo con claves fijas y ordenadas."""
        return {
            "total": self.total,
            "por_decision": dict(self.por_decision),
            "por_regla": dict(self.por_regla),
            "tasa_confirmacion": self.tasa_confirmacion,
            "minutos_promedio": self.minutos_promedio,
            "minutos_p90": self.minutos_p90,
            "pendientes": self.pendientes,
            "aeropuerto": self.aeropuerto,
            "desde_utc": (
                formatear_utc(self.desde_utc)
                if self.desde_utc is not None
                else None
            ),
        }


def _percentil_p90(ordenados: list[float]) -> float | None:
    """``p90`` por rango más cercano, con aritmética entera (sin deriva float).

    ``rango = ceil(0.9 * n)`` calculado como ``(9 * n + 9) // 10`` para no
    depender de la representación binaria de ``0.9``; el índice es 1-based.
    """
    if not ordenados:
        return None
    rango = (9 * len(ordenados) + 9) // 10
    return ordenados[rango - 1]


def resumen_decisiones(
    registros: Iterable[RegistroDecision],
    *,
    aeropuerto: str | None = None,
    desde_utc: datetime | None = None,
) -> ResumenDecisiones:
    """Agrega decisiones humanas ya autorizadas; ver el docstring del módulo.

    ``aeropuerto`` restringe a un valor del catálogo §2 e ``desde_utc`` filtra
    de forma **inclusiva** por ``decidido_en`` (una decisión en el instante
    exacto entra). Con ``desde_utc`` presente, todo registro debe traer
    ``decidido_en``: no se adivina la fecha de un registro sin evidencia.
    """
    if aeropuerto is not None and aeropuerto not in AEROPUERTOS:
        raise ErrorDecisiones(
            f"aeropuerto: {aeropuerto!r} no está en {AEROPUERTOS!r} (§2)."
        )
    if desde_utc is not None:
        _verificar_instante_utc(desde_utc, "desde_utc")

    conteo_decision = {decision: 0 for decision in DECISIONES}
    conteo_regla: dict[str, int] = {}
    minutos: list[float] = []
    total = 0

    for registro in registros:
        if not isinstance(registro, RegistroDecision):
            raise ErrorDecisiones(
                "registros: se esperaba RegistroDecision, llegó "
                f"{type(registro).__name__}."
            )
        if aeropuerto is not None and registro.aeropuerto != aeropuerto:
            continue
        if desde_utc is not None:
            if registro.decidido_en is None:
                raise ErrorDecisiones(
                    "decidido_en: falta el instante de la decisión y se pidió "
                    "filtrar por desde_utc."
                )
            if registro.decidido_en < desde_utc:
                continue
        total += 1
        conteo_decision[registro.decision] += 1
        conteo_regla[registro.tipo_alerta] = (
            conteo_regla.get(registro.tipo_alerta, 0) + 1
        )
        minutos.append(registro.minutos_hasta_decision)

    cerradas = conteo_decision["CONFIRMADA"] + conteo_decision["RECHAZADA"]
    tasa = (
        conteo_decision["CONFIRMADA"] / cerradas if cerradas > 0 else None
    )

    # La suma se hace sobre los minutos ordenados: el resultado no depende del
    # orden de entrada aunque la suma de flotantes no sea asociativa.
    ordenados = sorted(minutos)
    promedio = sum(ordenados) / len(ordenados) if ordenados else None

    return ResumenDecisiones(
        total=total,
        por_decision={decision: conteo_decision[decision] for decision in DECISIONES},
        por_regla=dict(sorted(conteo_regla.items())),
        tasa_confirmacion=tasa,
        minutos_promedio=promedio,
        minutos_p90=_percentil_p90(ordenados),
        pendientes=conteo_decision[DECISION_PENDIENTE],
        aeropuerto=aeropuerto,
        desde_utc=desde_utc,
    )


@dataclass(frozen=True)
class ParVigilancia:
    """Un caso puntuado del lote en vigilancia, sin identificadores.

    ``puntaje`` es el margen del modelo a vigilar (``None`` si no existe),
    ``umbral`` el de la política, ``incidencia_final`` el desenlace observado
    (``None`` si aún no se conoce) y ``disponible`` si el puntaje se publicó al
    corte de la alerta (§6.1).
    """

    puntaje: float | None
    umbral: float
    incidencia_final: bool | None
    disponible: bool

    def __post_init__(self) -> None:
        if not _es_numero_finito(self.umbral):
            raise ErrorVigilancia(
                "umbral: se esperaba un número finito; llegó "
                f"{self.umbral!r}."
            )
        object.__setattr__(self, "umbral", float(self.umbral))
        if self.puntaje is not None:
            if not _es_numero_finito(self.puntaje):
                raise ErrorVigilancia(
                    "puntaje: se esperaba ``None`` o un número finito; llegó "
                    f"{self.puntaje!r}."
                )
            object.__setattr__(self, "puntaje", float(self.puntaje))
        if self.incidencia_final is not None and not isinstance(
            self.incidencia_final, bool
        ):
            raise ErrorVigilancia(
                "incidencia_final: se esperaba ``None`` o ``bool``; llegó "
                f"{self.incidencia_final!r}."
            )
        if not isinstance(self.disponible, bool):
            raise ErrorVigilancia(
                f"disponible: se esperaba ``bool``; llegó {self.disponible!r}."
            )

    @property
    def supera_umbral(self) -> bool:
        """``puntaje >= umbral``, comparación inclusiva (§6.1)."""
        if self.puntaje is None:
            raise ErrorVigilancia("supera_umbral: el caso no tiene puntaje.")
        return self.puntaje >= self.umbral


@dataclass(frozen=True)
class VigilanciaModelo:
    """Matriz de confusión y métricas del lote; nunca un puntaje por fila."""

    casos: int
    con_puntaje: int
    evaluados: int
    verdaderos_positivos: int
    falsos_positivos: int
    verdaderos_negativos: int
    falsos_negativos: int
    excluidos: Mapping[str, int]
    precision: float | None
    recall: float | None
    umbral: float | None
    modelo: str = MODELO

    def como_dict(self) -> dict[str, object]:
        """Agregado JSON-nativo con claves fijas y ordenadas."""
        return {
            "casos": self.casos,
            "con_puntaje": self.con_puntaje,
            "evaluados": self.evaluados,
            "verdaderos_positivos": self.verdaderos_positivos,
            "falsos_positivos": self.falsos_positivos,
            "verdaderos_negativos": self.verdaderos_negativos,
            "falsos_negativos": self.falsos_negativos,
            "excluidos": dict(self.excluidos),
            "precision": self.precision,
            "recall": self.recall,
            "umbral": self.umbral,
            "modelo": self.modelo,
        }


def vigilancia_modelo(pares: Iterable[ParVigilancia]) -> VigilanciaModelo:
    """Vigila el lote puntuado contra el desenlace; ver el docstring del módulo.

    Un caso entra a la matriz solo si el puntaje estaba **disponible** y la
    ``incidencia_final`` se conoce. Los demás se cuentan en ``excluidos`` con un
    motivo y en ningún caso se publica su puntaje.
    """
    casos = list(pares)
    umbrales = {par.umbral for par in casos}
    if len(umbrales) > 1:
        raise ErrorVigilancia(
            "umbral: el lote mezcla umbrales distintos "
            f"{sorted(umbrales)!r}; no hay una política única que vigilar."
        )
    umbral = next(iter(umbrales)) if umbrales else None

    verdaderos_positivos = 0
    falsos_positivos = 0
    verdaderos_negativos = 0
    falsos_negativos = 0
    con_puntaje = 0
    evaluados = 0
    sin_puntaje = 0
    sin_desenlace = 0

    for par in casos:
        if not isinstance(par, ParVigilancia):
            raise ErrorVigilancia(
                "pares: se esperaba ParVigilancia, llegó "
                f"{type(par).__name__}."
            )
        if not par.disponible or par.puntaje is None:
            sin_puntaje += 1
            continue
        con_puntaje += 1
        if par.incidencia_final is None:
            sin_desenlace += 1
            continue
        evaluados += 1
        if par.supera_umbral:
            if par.incidencia_final:
                verdaderos_positivos += 1
            else:
                falsos_positivos += 1
        elif par.incidencia_final:
            falsos_negativos += 1
        else:
            verdaderos_negativos += 1

    positivos_predichos = verdaderos_positivos + falsos_positivos
    positivos_reales = verdaderos_positivos + falsos_negativos

    return VigilanciaModelo(
        casos=len(casos),
        con_puntaje=con_puntaje,
        evaluados=evaluados,
        verdaderos_positivos=verdaderos_positivos,
        falsos_positivos=falsos_positivos,
        verdaderos_negativos=verdaderos_negativos,
        falsos_negativos=falsos_negativos,
        excluidos={"sin_puntaje": sin_puntaje, "sin_desenlace": sin_desenlace},
        precision=(
            verdaderos_positivos / positivos_predichos
            if positivos_predichos > 0
            else None
        ),
        recall=(
            verdaderos_positivos / positivos_reales
            if positivos_reales > 0
            else None
        ),
        umbral=umbral,
    )


__all__ = [
    "DECISIONES",
    "DECISION_PENDIENTE",
    "ErrorDecisiones",
    "ErrorPanel",
    "ErrorVigilancia",
    "MODELO",
    "MOTIVOS_EXCLUSION",
    "ParVigilancia",
    "RegistroDecision",
    "ResumenDecisiones",
    "VigilanciaModelo",
    "resumen_decisiones",
    "vigilancia_modelo",
]
