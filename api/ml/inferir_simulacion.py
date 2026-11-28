#!/usr/bin/env python3
"""Inferencia del puntaje SVM sobre la entrada observada (T2 · S2).

Unidad **reutilizable** de cálculo, sin base de datos, sin agenda, sin
persistencia y sin panel: la conexión con el generador de equipajes, la
elegibilidad, el guardado del puntaje y la exposición al operador son de la
unidad que la consume (T3). Lo que sí entrega es todo lo que esa unidad
necesita para persistir sin volver a decidir nada: el corte del modelo, el
margen, el umbral fijo de validación y la identidad del modelo.

Qué reutiliza, sin duplicarlo (``AGENT.md`` §6.1 y §7.3):

- ``api/ml/riesgo.py`` sigue siendo el dueño del contrato: predictoras
  (``NUMERICAS + CATEGORICAS``), preprocesamiento (mediana + ``StandardScaler``;
  moda + ``OneHotEncoder(handle_unknown="ignore")``), ``SVC(kernel="rbf",
  C=0.1, class_weight="balanced")``, umbral por F2 máxima **en validación** y
  margen por ``decision_function``. Aquí solo se llaman ``cargar``, ``validar``,
  ``entrenar``, ``evaluar`` y ``puntuacion``.
- ``api/ml/publicar.py`` sigue siendo el dueño de la identidad persistida:
  ``MODELO`` (``SVM-RBF-C0.1``) y ``version_modelo`` (``sk…-py…-c0.1``).

El contexto (pipeline ajustado + umbral) se construye **una sola vez por
proceso** a partir del CSV histórico fijado (``datasets/derivados/ml_features.csv``),
se guarda en memoria y **no** se serializa: no hay ``pickle``, ni ``joblib``, ni
artefacto en disco, y ninguna fila dispara un reajuste.

Proyección de características (corte del modelo):

- ``corte = salida_programada_utc - 20 min``, el corte con el que se generó y
  validó el lote, y el mismo ``corte_utc`` que guarda el puntaje.
- Entradas: manifiesto observado del equipaje y del vuelo, más los escaneos
  observados. Solo cuentan los ``resultado_lectura = CONFIRMADO`` con
  ``fecha_hora_utc <= corte``; los posteriores nunca se leen, así que tampoco
  puede colarse una fila futura.
- ``interno.verdad_simulacion`` e ``incidencia_final`` no son entradas: las
  claves extra del mapeo se ignoran y la etiqueta nunca se consulta.
- Fórmulas (paridad exacta con ``ml_features.csv``, 10 000 filas):

  | Característica | Origen |
  |---|---|
  | ``anticipacion_checkin_min`` | ``salida_programada_utc - fecha_checkin_utc`` |
  | ``peso_kg``, ``tipo_equipaje`` | manifiesto del equipaje |
  | ``cantidad_equipajes_vuelo`` | ``vuelo.cantidad_equipajes`` (no el conteo de filas vivas) |
  | ``hora_salida_programada_scl`` | hora de ``salida_programada_utc`` en ``America/Santiago`` |
  | ``dia_semana``, ``mes`` | ``vuelo.fecha_operacion`` (``weekday()``: lunes = 0) |
  | ``escaneos_confirmados`` | conteo de ``CONFIRMADO`` con ``fecha <= corte`` |
  | ``clasificacion_origen_confirmada`` | 1 si hay ``CLASIFICACION_ORIGEN`` confirmado al corte |
  | ``minutos_desde_ultimo_escaneo`` | ``corte - último CONFIRMADO``, redondeado a 2 decimales |

Estados (siempre distinguibles, nunca un puntaje inventado):

- ``PUNTAJE``: hay margen, umbral, modelo y ``supera_umbral``.
- ``RETENIDO``: el corte del modelo aún no se alcanza; no se proyectan
  características y el mismo insumo se puntuará cuando llegue el corte.
- ``NO_ELEGIBLE``: el corte ya pasó y no hay escaneo confirmado; el contrato de
  características del lote entrenado exige al menos uno, así que no se imputa.

Uso (entorno de ``api/ml/README.md``; el puntaje necesita ``scikit-learn``, que
la imagen del API no incluye)::

    import inferir_simulacion as inferencia

    resultado = inferencia.puntuar_equipaje(
        equipaje, vuelo, escaneos, ahora_utc=reloj_simulacion
    )

``riesgo`` y ``publicar`` se importan desde el directorio de este archivo, que
se agrega a ``sys.path`` si falta: así la unidad se importa igual desde las
pruebas del lote y desde un proceso que la cargue por ruta.
"""

from __future__ import annotations

import functools
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from sklearn.pipeline import Pipeline

_DIRECTORIO = Path(__file__).resolve().parent
if str(_DIRECTORIO) not in sys.path:
    sys.path.insert(0, str(_DIRECTORIO))

import publicar  # noqa: E402  (identidad persistida: MODELO y version_modelo)
import riesgo  # noqa: E402  (contrato: predictoras, pipeline, umbral, margen)

#: Corte del modelo: la salida programada menos estos minutos.
CORTE_MINUTOS_ANTES_DE_SALIDA = 20
#: Zona de la categoría ``hora_salida_programada_scl`` del lote histórico.
ZONA_SALIDA = ZoneInfo("America/Santiago")
#: Identidad persistida del modelo; la deriva ``publicar.py``, no esta unidad.
MODELO = publicar.MODELO

ESTADO_PUNTAJE = "PUNTAJE"
ESTADO_RETENIDO = "RETENIDO"
ESTADO_NO_ELEGIBLE = "NO_ELEGIBLE"

#: Motivos cerrados: el panel de T3 los muestra al operador tal cual.
MOTIVO_ANTES_DEL_CORTE = (
    "el corte del modelo (salida programada - 20 min) aún no se alcanza: no se "
    "leen escaneos futuros"
)
MOTIVO_SIN_ESCANEO = (
    "sin escaneo confirmado al corte del modelo (salida programada - 20 min): el "
    "contrato de características no es elegible"
)


class ErrorProyeccion(ValueError):
    """Entrada observada que no cumple el contrato de la proyección."""


@dataclass(frozen=True)
class Proyeccion:
    """Características del corte, o el motivo por el que todavía no existen."""

    estado: str
    corte_utc: datetime
    caracteristicas: dict[str, object] | None
    motivo: str | None


@dataclass(frozen=True)
class ContextoPuntaje:
    """Pipeline y umbral fijados una sola vez por proceso.

    ``estimador`` viaja en memoria: es el ``Pipeline`` ajustado con la partición
    de entrenamiento del CSV histórico fijado y se reutiliza en cada fila.
    """

    modelo: str
    version_modelo: str
    umbral: float
    estimador: Pipeline
    ruta_datos: Path
    filas_entrenamiento: int
    particion_umbral: str = "validacion"


@dataclass(frozen=True)
class PuntajeSimulacion:
    """Resultado listo para que T3 decida persistencia y panel (nunca aquí)."""

    estado: str
    corte_utc: datetime
    modelo: str
    version_modelo: str
    umbral: float
    caracteristicas: dict[str, object] | None = None
    puntaje: float | None = None
    supera_umbral: bool | None = None
    motivo: str | None = None

    def como_dict(self) -> dict[str, object]:
        """Campos persistibles y diagnosticables, con el corte en ISO-8601 UTC."""
        return {
            "estado": self.estado,
            "motivo": self.motivo,
            "corte_utc": _iso_utc(self.corte_utc),
            "modelo": self.modelo,
            "version_modelo": self.version_modelo,
            "umbral": self.umbral,
            "puntaje": self.puntaje,
            "supera_umbral": self.supera_umbral,
        }


# ---------------------------------------------------------------------------
# Conversión estricta de la entrada observada
# ---------------------------------------------------------------------------
def _vacio(valor: object) -> bool:
    """``None``/``NaN``/``pd.NA`` sin confundir listas ni mapeos."""
    try:
        return bool(pd.isna(valor))
    except (TypeError, ValueError):
        return False


def _texto(fila: object, campo: str, clase: str) -> object:
    if not isinstance(fila, Mapping):
        raise ErrorProyeccion(f"{clase} debe ser un mapeo con sus campos observados")
    if campo not in fila:
        raise ErrorProyeccion(f"falta {clase}.{campo} en la entrada observada")
    valor = fila[campo]
    if _vacio(valor):
        raise ErrorProyeccion(f"{clase}.{campo} está vacío en la entrada observada")
    return valor


def _numero(fila: object, campo: str, clase: str) -> float:
    valor = _texto(fila, campo, clase)
    try:
        return float(valor)
    except (TypeError, ValueError):
        raise ErrorProyeccion(
            f"{clase}.{campo} no es numérico en la entrada observada: {valor!r}"
        ) from None


def _entero(fila: object, campo: str, clase: str) -> int:
    numero = _numero(fila, campo, clase)
    if not numero.is_integer():
        raise ErrorProyeccion(
            f"{clase}.{campo} debe ser entero en la entrada observada: {numero!r}"
        )
    return int(numero)


def _fecha(valor: object, campo: str) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, str):
        try:
            return date.fromisoformat(valor.strip())
        except ValueError:
            pass
    raise ErrorProyeccion(
        f"{campo} no es una fecha ISO-8601 válida: {valor!r}"
    )


def _instante(valor: object, campo: str) -> datetime:
    """Instante UTC con zona declarada; una fecha sin zona se rechaza."""
    if _vacio(valor):
        raise ErrorProyeccion(f"{campo} está vacío: se exige un instante UTC")
    if isinstance(valor, str):
        try:
            marca = datetime.fromisoformat(valor.strip())
        except ValueError:
            raise ErrorProyeccion(
                f"{campo} no es un instante ISO-8601 válido: {valor!r}"
            ) from None
    elif isinstance(valor, datetime):
        marca = valor
    else:
        raise ErrorProyeccion(
            f"{campo} debe ser un instante ISO-8601 o datetime: {valor!r}"
        )
    if marca.tzinfo is None or marca.utcoffset() is None:
        raise ErrorProyeccion(
            f"{campo} no declara zona horaria: se exige UTC (ISO-8601 con Z)"
        )
    return marca.astimezone(timezone.utc)


def _iso_utc(marca: datetime) -> str:
    return marca.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Contexto: pipeline y umbral, una sola vez por proceso
# ---------------------------------------------------------------------------
def preparar_contexto(ruta_datos: Path | str = riesgo.RUTA_DATOS) -> ContextoPuntaje:
    """Ajusta el protocolo de ``riesgo.py`` sobre el CSV histórico fijado.

    Es el único lugar que entrena: ``validar`` separa las particiones,
    ``entrenar`` ajusta preprocesamiento y modelo solo con ``entrenamiento`` y
    ``evaluar`` fija el umbral **solo** con ``validacion``. Los márgenes de
    prueba no se usan aquí.
    """
    ruta = Path(ruta_datos)
    partes = riesgo.validar(riesgo.cargar(ruta))
    estimador = riesgo.entrenar(partes)
    evaluacion = riesgo.evaluar(estimador, partes)
    return ContextoPuntaje(
        modelo=MODELO,
        version_modelo=publicar.version_modelo(riesgo.C),
        umbral=float(evaluacion.umbral),
        estimador=estimador,
        ruta_datos=ruta,
        filas_entrenamiento=len(partes["entrenamiento"]),
    )


@functools.lru_cache(maxsize=2)
def _contexto(ruta: str) -> ContextoPuntaje:
    return preparar_contexto(Path(ruta))


def contexto_actual(ruta_datos: Path | str | None = None) -> ContextoPuntaje:
    """Contexto del proceso: se ajusta en la primera llamada y se reutiliza.

    Es la caché por worker/modelo: cambiar de CSV es cambiar de clave, no
    reajustar. Las pruebas pueden vaciarla con ``_contexto.cache_clear()``.
    """
    ruta = riesgo.RUTA_DATOS if ruta_datos is None else Path(ruta_datos)
    return _contexto(str(Path(ruta).expanduser()))


# ---------------------------------------------------------------------------
# Proyección del corte y puntaje
# ---------------------------------------------------------------------------
def _confirmados_al_corte(
    escaneos: Iterable[Mapping[str, object]] | None, corte: datetime
) -> list[tuple[str, datetime]]:
    """Escaneos ``CONFIRMADO`` con ``fecha <= corte``; el resto no se usa."""
    if escaneos is None:
        return []
    visibles: list[tuple[str, datetime]] = []
    for escaneo in escaneos:
        tipo = str(_texto(escaneo, "tipo_evento", "escaneo"))
        resultado = str(_texto(escaneo, "resultado_lectura", "escaneo"))
        marca = _instante(
            _texto(escaneo, "fecha_hora_utc", "escaneo"), "escaneo.fecha_hora_utc"
        )
        if resultado == "CONFIRMADO" and marca <= corte:
            visibles.append((tipo, marca))
    return visibles


def proyectar_caracteristicas(
    equipaje: Mapping[str, object],
    vuelo: Mapping[str, object],
    escaneos: Iterable[Mapping[str, object]] | None,
    *,
    ahora_utc: object,
) -> Proyeccion:
    """Proyecta las predictoras del lote en ``salida programada - 20 min``.

    ``ahora_utc`` es el instante observado por quien llama (reloj de la
    simulación o ``now()`` de la base). Si todavía no alcanza el corte, no hay
    características: leerlas exigiría escaneos futuros.
    """
    vuelo_id = str(_texto(vuelo, "vuelo_id", "vuelo"))
    equipaje_vuelo_id = str(_texto(equipaje, "vuelo_id", "equipaje"))
    if vuelo_id != equipaje_vuelo_id:
        raise ErrorProyeccion(
            "equipaje.vuelo_id y vuelo.vuelo_id no coinciden: "
            f"{equipaje_vuelo_id!r} != {vuelo_id!r}"
        )
    salida = _instante(
        _texto(vuelo, "salida_programada_utc", "vuelo"), "vuelo.salida_programada_utc"
    )
    operacion = _fecha(_texto(vuelo, "fecha_operacion", "vuelo"), "vuelo.fecha_operacion")
    ahora = _instante(ahora_utc, "ahora_utc")
    corte = salida - timedelta(minutes=CORTE_MINUTOS_ANTES_DE_SALIDA)

    if ahora < corte:
        return Proyeccion(
            estado=ESTADO_RETENIDO,
            corte_utc=corte,
            caracteristicas=None,
            motivo=MOTIVO_ANTES_DEL_CORTE,
        )

    checkin = _instante(
        _texto(equipaje, "fecha_checkin_utc", "equipaje"), "equipaje.fecha_checkin_utc"
    )
    peso = _numero(equipaje, "peso_kg", "equipaje")
    tipo_equipaje = str(_texto(equipaje, "tipo_equipaje", "equipaje"))
    cantidad = _entero(vuelo, "cantidad_equipajes", "vuelo")

    confirmados = _confirmados_al_corte(escaneos, corte)
    if not confirmados:
        return Proyeccion(
            estado=ESTADO_NO_ELEGIBLE,
            corte_utc=corte,
            caracteristicas=None,
            motivo=MOTIVO_SIN_ESCANEO,
        )

    ultimo = max(marca for _, marca in confirmados)
    caracteristicas: dict[str, object] = {
        "anticipacion_checkin_min": int(round((salida - checkin).total_seconds() / 60)),
        "peso_kg": peso,
        "cantidad_equipajes_vuelo": cantidad,
        "escaneos_confirmados": len(confirmados),
        "clasificacion_origen_confirmada": int(
            any(tipo == "CLASIFICACION_ORIGEN" for tipo, _ in confirmados)
        ),
        "minutos_desde_ultimo_escaneo": round(
            (corte - ultimo).total_seconds() / 60, 2
        ),
        "tipo_equipaje": tipo_equipaje,
        "hora_salida_programada_scl": salida.astimezone(ZONA_SALIDA).hour,
        "dia_semana": operacion.weekday(),
        "mes": operacion.month,
    }
    # Orden del contrato, para que el marco de una fila sea el del cuaderno.
    return Proyeccion(
        estado=ESTADO_PUNTAJE,
        corte_utc=corte,
        caracteristicas={
            columna: caracteristicas[columna] for columna in riesgo.PREDICTORAS
        },
        motivo=None,
    )


def _marco(caracteristicas: Mapping[str, object]) -> pd.DataFrame:
    """Marco de una fila con las predictoras en el orden del lote."""
    return pd.DataFrame([dict(caracteristicas)], columns=list(riesgo.PREDICTORAS))


def puntuar_equipaje(
    equipaje: Mapping[str, object],
    vuelo: Mapping[str, object],
    escaneos: Iterable[Mapping[str, object]] | None,
    *,
    ahora_utc: object,
    contexto: ContextoPuntaje | None = None,
) -> PuntajeSimulacion:
    """Margen del SVM para un equipaje, con su corte y su umbral fijo.

    Frontera que consume T3: el resultado trae ``estado``, ``corte_utc``,
    ``modelo``, ``version_modelo``, ``umbral`` y —solo en ``PUNTAJE``— ``puntaje``
    y ``supera_umbral`` (inclusivo, ``>=``, como el lector de la base). Esta
    unidad no escribe, no agenda y no decide disponibilidad.
    """
    ctx = contexto_actual() if contexto is None else contexto
    proyeccion = proyectar_caracteristicas(equipaje, vuelo, escaneos, ahora_utc=ahora_utc)
    identidad = {
        "modelo": ctx.modelo,
        "version_modelo": ctx.version_modelo,
        "umbral": ctx.umbral,
        "corte_utc": proyeccion.corte_utc,
    }
    if proyeccion.estado != ESTADO_PUNTAJE:
        return PuntajeSimulacion(
            estado=proyeccion.estado, motivo=proyeccion.motivo, **identidad
        )
    margen = float(riesgo.puntuacion(ctx.estimador, _marco(proyeccion.caracteristicas))[0])
    return PuntajeSimulacion(
        estado=ESTADO_PUNTAJE,
        caracteristicas=dict(proyeccion.caracteristicas),
        puntaje=margen,
        supera_umbral=margen >= ctx.umbral,
        **identidad,
    )
