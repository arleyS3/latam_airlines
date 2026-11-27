#!/usr/bin/env python3
"""Puntaje de riesgo SVM del Centinela · primer corte local (T16 · S7-S8).

Norma: ``AGENT.md`` §6.1 (variante ``riesgo`` del detalle de alerta) y
``AGENT.md`` §7.3 (paridad histórica). Este lote **no sirve la ruta** todavía:
reproduce en local el modelo elegido en validación por el cuaderno predictivo
sin credenciales (``notebooks/LATAM_Equipaje_Modelo_Predictivo.ipynb``, celdas
de los pasos 2 a 5) sobre ``datasets/derivados/ml_features.csv``.

Qué reproduce, exactamente:

- **Predictoras** ``NUMERICAS + CATEGORICAS`` del cuaderno; ``incidencia_final``
  (la etiqueta) y los metadatos ``equipaje_id``, ``vuelo_id``,
  ``fecha_corte_utc`` y ``particion`` nunca entran como variables.
- **Preprocesamiento** ajustado una sola vez dentro del ``Pipeline`` y solo con
  la partición ``entrenamiento``: imputación por mediana + ``StandardScaler`` en
  numéricas, imputación por moda + ``OneHotEncoder(handle_unknown="ignore")`` en
  categóricas.
- **Modelo** ``SVC(kernel="rbf", C=0.1, class_weight="balanced")``, la
  configuración elegida por precisión promedio en validación.
- **Umbral** por F2 máxima **en validación**, con la regla de desempate del
  cuaderno: en empate se elige el umbral más alto (menos alertas).
- **Inferencia** de márgenes (``decision_function``) solo en la partición
  ``prueba`` de reserva; no se calculan puntajes de entrenamiento y los de
  validación solo se usan para fijar el umbral.

Salida: un informe JSON por ``stdout`` con agregados (particiones, umbral y
resumen de márgenes de prueba). No emite etiquetas, ni puntajes por fila, ni
volcados, ni blobs de modelo: no escribe ningún archivo.

Materialización y servicio quedan **diferidos en este módulo**: el informe no
escribe nada y su bloque ``servicio`` sigue declarando la materialización
"diferida". La publicación real del margen es de ``api/ml/publicar.py`` (lote
offline, dos transacciones), que reutiliza ``validar``, ``entrenar`` y
``evaluar``: ``evaluar`` devuelve los márgenes por fila **en memoria** y solo a
de ese publicador; ni ``ejecutar`` ni esta CLI los imprimen.

La variante ``disponible: true`` de ``AGENT.md`` §6.1 exige un puntaje
persistido con evidencia de publicación observada
(``007_publicacion_riesgo.sql``); este módulo no fabrica ese corte.

Uso local (entorno declarado en ``api/ml/README.md``)::

    api/ml/.venv/bin/python api/ml/riesgo.py
    api/ml/.venv/bin/python api/ml/riesgo.py --datos datasets/derivados/ml_features.csv

Códigos de salida: ``0`` informe emitido; ``2`` datos malformados (mensaje
explícito por ``stderr`` y **sin** salida parcial por ``stdout``).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.metrics import average_precision_score, precision_recall_curve
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.svm import SVC

OBJETIVO = "incidencia_final"
METADATOS = ("equipaje_id", "vuelo_id", "fecha_corte_utc", "particion")
NUMERICAS = (
    "anticipacion_checkin_min",
    "peso_kg",
    "cantidad_equipajes_vuelo",
    "escaneos_confirmados",
    "clasificacion_origen_confirmada",
    "minutos_desde_ultimo_escaneo",
)
CATEGORICAS = (
    "tipo_equipaje",
    "hora_salida_programada_scl",
    "dia_semana",
    "mes",
)
PREDICTORAS = NUMERICAS + CATEGORICAS
PARTICIONES = ("entrenamiento", "validacion", "prueba")

KERNEL = "rbf"
C = 0.1
PESO_CLASES = "balanced"
CACHE_SIZE = 256
TOLERANCIA_F2 = 1e-12

#: Corte que la variante ``disponible: true`` necesitará cuando exista evidencia.
DISPONIBLE_DESDE = "disponible_desde"


@dataclass(frozen=True)
class Evaluacion:
    """Resultado del protocolo: un umbral y los márgenes de la reserva.

    ``margenes_prueba`` viaja **en memoria** y solo lo consume el publicador
    offline (``api/ml/publicar.py``); ``ejecutar`` y la CLI nunca lo imprimen.
    """

    umbral: float
    f2: float
    ap: float
    margenes_prueba: np.ndarray


RAIZ_REPO = Path(__file__).resolve().parents[2]
RUTA_DATOS = RAIZ_REPO / "datasets" / "derivados" / "ml_features.csv"


class ErrorDatosRiesgo(ValueError):
    """Datos de entrada que no cumplen el contrato del lote: se detiene."""


def _columnas_faltantes(columnas) -> list[str]:
    requeridas = list(METADATOS) + list(PREDICTORAS) + [OBJETIVO]
    presentes = set(columnas)
    return [columna for columna in requeridas if columna not in presentes]


def validar(datos: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Valida el CSV y devuelve las tres particiones ya separadas.

    Reproduce los controles del cuaderno y los amplía donde el contrato del
    lote lo exige: columnas presentes, fechas ISO-8601, metadatos completos y
    únicos, etiqueta binaria, las tres particiones presentes, cada vuelo en una
    sola partición, ambas clases por partición y periodos cronológicos sin
    solapamiento. Un fallo detiene el lote con ``ErrorDatosRiesgo``.
    """
    faltantes = _columnas_faltantes(datos.columns)
    if faltantes:
        raise ErrorDatosRiesgo(
            "Faltan columnas en ml_features.csv: " + ", ".join(faltantes) + "."
        )
    if datos.empty:
        raise ErrorDatosRiesgo("ml_features.csv no tiene filas.")

    limpio = datos.copy()
    fechas = pd.to_datetime(
        limpio["fecha_corte_utc"], utc=True, format="mixed", errors="coerce"
    )
    invalidas = fechas.isna()
    if invalidas.any():
        posicion = int(np.flatnonzero(invalidas.to_numpy())[0]) + 1
        raise ErrorDatosRiesgo(
            "fecha_corte_utc no es una fecha ISO-8601 válida en la fila "
            f"{posicion} de ml_features.csv."
        )
    limpio["fecha_corte_utc"] = fechas

    if limpio[list(METADATOS)].isna().any().any() or not limpio["equipaje_id"].is_unique:
        raise ErrorDatosRiesgo(
            "Los metadatos deben estar completos y cada equipaje debe aparecer "
            "una sola vez."
        )

    etiquetas = pd.to_numeric(limpio[OBJETIVO], errors="coerce")
    if etiquetas.isna().any() or set(etiquetas.unique()) != {0, 1}:
        raise ErrorDatosRiesgo(
            "incidencia_final debe tener las dos clases binarias 0 y 1."
        )
    limpio[OBJETIVO] = etiquetas.astype(int)

    presentes = set(limpio["particion"].unique())
    if presentes != set(PARTICIONES):
        raise ErrorDatosRiesgo(
            "Se requieren las particiones entrenamiento, validacion y prueba; "
            "encontradas: " + ", ".join(sorted(str(valor) for valor in presentes)) + "."
        )

    if limpio.groupby("vuelo_id")["particion"].nunique().gt(1).any():
        raise ErrorDatosRiesgo("Hay vuelos repartidos entre varias particiones.")

    partes = {
        nombre: limpio.loc[limpio["particion"].eq(nombre)].copy()
        for nombre in PARTICIONES
    }
    if any(parte[OBJETIVO].nunique() != 2 for parte in partes.values()):
        raise ErrorDatosRiesgo("Cada partición debe contener ambas clases.")

    for anterior, siguiente in zip(PARTICIONES, PARTICIONES[1:]):
        if (
            partes[anterior]["fecha_corte_utc"].max()
            >= partes[siguiente]["fecha_corte_utc"].min()
        ):
            raise ErrorDatosRiesgo("Los periodos de las particiones se superponen.")

    return partes


def cargar(ruta: Path | str = RUTA_DATOS) -> pd.DataFrame:
    """Lee ``ml_features.csv`` (BOM incluido) y lo valida completo."""
    ruta = Path(ruta)
    if not ruta.is_file():
        raise ErrorDatosRiesgo(f"No existe el archivo de datos: {ruta}.")
    try:
        datos = pd.read_csv(ruta, encoding="utf-8-sig")
    except pd.errors.EmptyDataError as error:
        raise ErrorDatosRiesgo("ml_features.csv no tiene filas.") from error
    validar(datos)
    return datos


def preprocesamiento() -> ColumnTransformer:
    """Preprocesamiento del cuaderno; se ajusta dentro del ``Pipeline``."""
    return ColumnTransformer(
        [
            (
                "num",
                Pipeline(
                    [
                        ("imputar", SimpleImputer(strategy="median")),
                        ("escalar", StandardScaler()),
                    ]
                ),
                list(NUMERICAS),
            ),
            (
                "cat",
                Pipeline(
                    [
                        ("imputar", SimpleImputer(strategy="most_frequent")),
                        (
                            "codificar",
                            OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                        ),
                    ]
                ),
                list(CATEGORICAS),
            ),
        ]
    )


def construir_modelo() -> Pipeline:
    """SVM RBF ``C=0.1`` con el preprocesamiento del cuaderno."""
    return Pipeline(
        [
            ("preparar", preprocesamiento()),
            (
                "modelo",
                SVC(kernel=KERNEL, C=C, class_weight=PESO_CLASES, cache_size=CACHE_SIZE),
            ),
        ]
    )


def entrenar(partes: dict[str, pd.DataFrame]) -> Pipeline:
    """Ajusta preprocesamiento y modelo usando **solo** ``entrenamiento``."""
    entrenamiento = partes["entrenamiento"]
    modelo = construir_modelo()
    modelo.fit(
        entrenamiento[list(PREDICTORAS)],
        entrenamiento[OBJETIVO].to_numpy(),
    )
    return modelo


def puntuacion(modelo: Pipeline, datos: pd.DataFrame) -> np.ndarray:
    """Margen del SVM (``decision_function``), no una probabilidad."""
    return modelo.decision_function(datos[list(PREDICTORAS)])


def umbral_f2(etiquetas, puntajes) -> tuple[float, float]:
    """Umbral de F2 máxima y su F2, con la regla de empate del cuaderno.

    Idéntico a la celda del paso 4: la F2 se calcula sobre
    ``precision_recall_curve`` y, si varias F2 empatan dentro de ``1e-12``, se
    elige el **último** umbral (el más alto), que emite menos alertas.
    """
    precision, sensibilidad, umbrales = precision_recall_curve(etiquetas, puntajes)
    precision, sensibilidad = precision[:-1], sensibilidad[:-1]
    denominador = 4 * precision + sensibilidad
    f2 = np.divide(
        5 * precision * sensibilidad,
        denominador,
        out=np.zeros_like(denominador),
        where=denominador != 0,
    )
    empates = np.flatnonzero(np.isclose(f2, f2.max(), rtol=0, atol=TOLERANCIA_F2))
    return float(umbrales[empates[-1]]), float(f2[empates[-1]])


def _redondear(valor: float, decimales: int = 6) -> float:
    return round(float(valor), decimales)


def evaluar(modelo: Pipeline, partes: dict[str, pd.DataFrame]) -> Evaluacion:
    """Fija el umbral **solo** en validación e infiere **solo** en prueba.

    Es el único lugar donde se aplica el orden del protocolo del cuaderno:
    el umbral sale de los márgenes y etiquetas de ``validacion`` y los márgenes
    por fila se calculan únicamente sobre la partición ``prueba`` de reserva.
    ``ejecutar`` (el informe) y el publicador offline lo comparten, de modo que
    no existen dos versiones del mismo protocolo.
    """
    validacion = partes["validacion"]
    etiquetas = validacion[OBJETIVO].to_numpy()
    margenes_validacion = puntuacion(modelo, validacion)
    umbral, f2_version = umbral_f2(etiquetas, margenes_validacion)
    return Evaluacion(
        umbral=umbral,
        f2=f2_version,
        ap=average_precision_score(etiquetas, margenes_validacion),
        margenes_prueba=puntuacion(modelo, partes["prueba"]),
    )


def ejecutar(datos: pd.DataFrame) -> dict:
    """Entrena, fija el umbral en validación e infiere solo en prueba."""
    partes = validar(datos)
    modelo = entrenar(partes)
    evaluacion = evaluar(modelo, partes)

    return {
        "modelo": {
            "algoritmo": "svm",
            "kernel": KERNEL,
            "C": C,
            "class_weight": PESO_CLASES,
            "cache_size": CACHE_SIZE,
            "puntuacion": "margen (decision_function)",
            "predictoras": list(PREDICTORAS),
        },
        "particiones": [
            {
                "particion": nombre,
                "vuelos": int(partes[nombre]["vuelo_id"].nunique()),
                "maletas": int(len(partes[nombre])),
                "primer_corte": partes[nombre]["fecha_corte_utc"].min().isoformat(),
                "ultimo_corte": partes[nombre]["fecha_corte_utc"].max().isoformat(),
            }
            for nombre in PARTICIONES
        ],
        "validacion": {
            "regla_umbral": (
                "F2 máxima en validación; en empate se elige el umbral más alto"
            ),
            "umbral": _redondear(evaluacion.umbral),
            "f2": _redondear(evaluacion.f2),
            "ap": _redondear(evaluacion.ap),
        },
        "prueba": {
            "maletas": int(len(partes["prueba"])),
            "margen_min": _redondear(evaluacion.margenes_prueba.min()),
            "margen_max": _redondear(evaluacion.margenes_prueba.max()),
        },
        "servicio": {
            "materializacion": "diferida",
            DISPONIBLE_DESDE: "no evidenciado",
            "publicador": "api/ml/publicar.py (lote offline, dos transacciones)",
            "motivo": (
                "Este informe no escribe ni sirve el puntaje: la variante "
                "disponible: true exige un puntaje persistido con evidencia de "
                "publicación observada, que aporta el publicador offline."
            ),
        },
        "salida": {
            "detalle": "solo agregados; sin etiquetas ni puntajes por fila",
            "archivos_escritos": 0,
        },
    }


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(
        prog="riesgo.py",
        description=(
            "Reproduce en local el puntaje de riesgo SVM-RBF C=0.1 del Centinela "
            "(T16, S7-S8): ajuste solo con entrenamiento, umbral F2 en "
            "validación y márgenes solo en prueba. No escribe archivos."
        ),
        epilog=(
            "Salida: informe JSON por stdout con agregados. No emite etiquetas ni "
            "puntajes por fila, no persiste el modelo y no materializa la "
            "variante disponible: true (corte disponible_desde diferido)."
        ),
    )
    analizador.add_argument(
        "--datos",
        type=Path,
        default=RUTA_DATOS,
        help="CSV de entrada (por defecto datasets/derivados/ml_features.csv).",
    )
    opciones = analizador.parse_args(argv)

    try:
        informe = ejecutar(cargar(opciones.datos))
    except ErrorDatosRiesgo as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(json.dumps(informe, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
