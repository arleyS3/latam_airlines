#!/usr/bin/env python3
"""Perfiles retrospectivos por vuelo con K-Means · lote offline (T24 · S7).

Norma: ``AGENT.md`` §6.1 («K-Means queda separado: es análisis retrospectivo por
vuelo, no un insumo de esta ruta»). Este lote **no** sirve rutas, **no** escribe
la base y **no** aporta ningún puntaje: reproduce en local el protocolo del
cuaderno sin credenciales
``notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb`` sobre
``datasets/derivados/kmeans_features.csv`` (200 filas, una por vuelo).

Qué reproduce, exactamente:

- **Variables** las siete operacionales del cuaderno, en su orden; los
  metadatos ``vuelo_id``, ``fecha_operacion``, ``mes`` y ``franja_horaria`` se
  conservan para describir el resultado y **nunca** entran al modelo, así que la
  asignación no cambia si cambia el identificador del vuelo.
- **Escalado** ``StandardScaler`` ajustado sobre los mismos 200 vuelos (no hay
  partición de entrenamiento: es análisis retrospectivo, no un predictor).
- **Búsqueda de k** ``k_max = min(8, n - 1, filas distintas)``; para cada
  ``k = 1…k_max`` se ajusta
  ``KMeans(init="k-means++", n_init=50, random_state=42)`` y se mide la
  **silueta**; se elige la silueta máxima y, en empate, el **menor** ``k``
  (``idxmax`` sobre la tabla ordenada por ``k``).
- **Perfiles** el centroide de cada grupo en unidades originales, su tamaño y una
  etiqueta corta derivada de los **dos rasgos dominantes** del centroide
  estandarizado (mayor ``|z|``, empate por orden de variable). La etiqueta
  describe el dato («... por encima/debajo de la media»); no inventa significado
  de negocio. El orden de los perfiles y su ``descripcion_orden`` siguen al
  cuaderno: de menor a mayor retraso medio de llegada.

Salida: un informe JSON determinista por ``stdout`` con ``k`` elegido, su
silueta, la tabla de candidatos, el resumen por grupo y la **asignación por
vuelo**. Sin ``--exportar-destino`` el lote no escribe ningún archivo.

Exportación opcional (``--exportar-destino``): un CSV plano para un cargador
posterior (``interno.perfil_vuelo``, todavía sin migración; explícitamente
**fuera** de la base). Contrato de columnas en ``COLUMNAS_EXPORTACION`` y en
``api/ml/README.md``. El lote nunca escribe dentro de ``datasets/`` y se niega a
sobrescribir un archivo existente salvo ``--forzar``.

Uso local (entorno declarado en ``api/ml/README.md``)::

    api/ml/.venv/bin/python api/ml/kmeans.py
    api/ml/.venv/bin/python api/ml/kmeans.py --seco --exportar-destino /tmp/perfil_vuelo.csv
    api/ml/.venv/bin/python api/ml/kmeans.py --exportar-destino /tmp/perfil_vuelo.csv

Códigos de salida: ``0`` informe emitido; ``2`` datos malformados o uso
inválido (incluye destino dentro de ``datasets/``, destino existente sin
``--forzar`` y directorio de destino inexistente), con mensaje por ``stderr`` y
**sin** salida parcial por ``stdout``; ``3`` no se pudo escribir el CSV.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import sklearn
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score
from sklearn.preprocessing import StandardScaler

VARIABLES = (
    "cantidad_equipajes",
    "retraso_salida_min",
    "retraso_llegada_min",
    "tasa_sin_clasificacion_pct",
    "tasa_sin_carga_pct",
    "tasa_sin_faja_pct",
    "tiempo_medio_faja_min",
)
TASAS = tuple(variable for variable in VARIABLES if variable.endswith("_pct"))
METADATOS = ("vuelo_id", "fecha_operacion", "mes", "franja_horaria")

K_MAXIMO = 8
INIT = "k-means++"
N_INIT = 50
SEMILLA = 42

#: Columnas del CSV de exportación, en orden. Es el contrato para el cargador
#: posterior; se documenta en ``api/ml/README.md``.
COLUMNAS_EXPORTACION = (
    "vuelo_id",
    "perfil",
    "cluster",
    "etiqueta",
    "k",
    "silueta",
    "protocolo",
)

RAIZ_REPO = Path(__file__).resolve().parents[2]
DIRECTORIO_DATOS = RAIZ_REPO / "datasets"
RUTA_DATOS = DIRECTORIO_DATOS / "derivados" / "kmeans_features.csv"


class ErrorDatosKMeans(ValueError):
    """Datos de entrada que no cumplen el contrato del lote: se detiene."""


class ErrorDestino(ValueError):
    """Destino de exportación que la guarda del lote no permite escribir."""


def k_maximo(datos: pd.DataFrame) -> int:
    """``min(8, n - 1, filas distintas)``, la fórmula del cuaderno."""
    X = datos[list(VARIABLES)]
    return min(K_MAXIMO, len(X) - 1, len(X.drop_duplicates()))


def validar(datos: pd.DataFrame) -> pd.DataFrame:
    """Valida el CSV con los controles del cuaderno y devuelve una copia limpia.

    Columnas presentes, fechas ISO-8601, metadatos completos y ``vuelo_id``
    único, variables numéricas finitas, tasas entre 0 y 100 % y suficientes
    vuelos y perfiles distintos para buscar ``k``. Un fallo detiene el lote con
    ``ErrorDatosKMeans``; no se ignora ninguna fila.
    """
    presentes = set(datos.columns)
    faltantes = [
        columna for columna in (*METADATOS, *VARIABLES) if columna not in presentes
    ]
    if faltantes:
        raise ErrorDatosKMeans(
            "Faltan columnas en kmeans_features.csv: " + ", ".join(faltantes) + "."
        )
    if datos.empty:
        raise ErrorDatosKMeans("kmeans_features.csv no tiene filas.")

    limpio = datos.copy()
    fechas = pd.to_datetime(
        limpio["fecha_operacion"], format="mixed", errors="coerce"
    )
    invalidas = fechas.isna()
    if invalidas.any():
        posicion = int(np.flatnonzero(invalidas.to_numpy())[0]) + 1
        raise ErrorDatosKMeans(
            "fecha_operacion no es una fecha ISO-8601 válida en la fila "
            f"{posicion} de kmeans_features.csv."
        )
    limpio["fecha_operacion"] = fechas

    if limpio[list(METADATOS)].isna().any().any() or not limpio["vuelo_id"].is_unique:
        raise ErrorDatosKMeans(
            "Cada fila debe ser un vuelo: vuelo_id debe ser único y los "
            "metadatos deben estar completos."
        )

    numericas = limpio[list(VARIABLES)].apply(pd.to_numeric, errors="coerce")
    if numericas.isna().any().any() or not np.isfinite(numericas.to_numpy()).all():
        raise ErrorDatosKMeans(
            "Las variables del modelo deben tener valores numéricos finitos."
        )
    limpio[list(VARIABLES)] = numericas.astype(float)

    dentro_de_rango = limpio[list(TASAS)].apply(lambda serie: serie.between(0, 100))
    if not dentro_de_rango.all().all():
        raise ErrorDatosKMeans(
            "Las tasas de eventos deben estar entre 0 y 100 %."
        )

    if k_maximo(limpio) < 2:
        raise ErrorDatosKMeans(
            "Se necesitan al menos tres vuelos y dos perfiles distintos."
        )
    return limpio


def cargar(ruta: Path | str = RUTA_DATOS) -> pd.DataFrame:
    """Lee ``kmeans_features.csv`` (con BOM) y lo valida completo."""
    ruta = Path(ruta)
    if not ruta.is_file():
        raise ErrorDatosKMeans(f"No existe el archivo de datos: {ruta}.")
    try:
        datos = pd.read_csv(ruta, encoding="utf-8-sig")
    except pd.errors.EmptyDataError as error:
        raise ErrorDatosKMeans("kmeans_features.csv no tiene filas.") from error
    return validar(datos)


def estandarizar(datos: pd.DataFrame) -> tuple[StandardScaler, np.ndarray]:
    """``StandardScaler`` ajustado sobre los mismos vuelos que se agrupan."""
    escalador = StandardScaler()
    return escalador, escalador.fit_transform(datos[list(VARIABLES)])


@dataclass(frozen=True)
class Candidato:
    """Un valor de ``k`` con su inercia y su silueta (``None`` si ``k = 1``)."""

    k: int
    inercia: float
    silueta: float | None


@dataclass(frozen=True)
class Seleccion:
    """Resultado de la búsqueda de ``k`` y el modelo del ``k`` elegido."""

    k_max: int
    candidatos: tuple[Candidato, ...]
    k: int
    silueta: float
    modelo: KMeans


def elegir_k(candidatos: list[Candidato] | tuple[Candidato, ...]) -> int:
    """``k`` de silueta máxima; en empate, el **menor** ``k``.

    Es el ``idxmax`` del cuaderno sobre la tabla ordenada por ``k``: la silueta
    de ``k = 1`` no existe y nunca gana.
    """
    medidos = sorted(
        (candidato for candidato in candidatos if candidato.silueta is not None),
        key=lambda candidato: candidato.k,
    )
    if not medidos:
        raise ErrorDatosKMeans(
            "Se necesitan al menos tres vuelos y dos perfiles distintos."
        )
    ganador = medidos[0]
    for candidato in medidos[1:]:
        if candidato.silueta > ganador.silueta:
            ganador = candidato
    return ganador.k


def seleccionar(datos: pd.DataFrame, Z: np.ndarray) -> Seleccion:
    """Ajusta un ``KMeans`` por ``k`` y elige el de mayor silueta."""
    tope = k_maximo(datos)
    modelos: dict[int, KMeans] = {}
    candidatos: list[Candidato] = []
    for k in range(1, tope + 1):
        modelo = KMeans(
            n_clusters=k, init=INIT, n_init=N_INIT, random_state=SEMILLA
        ).fit(Z)
        modelos[k] = modelo
        grupos = np.unique(modelo.labels_)
        silueta = (
            float(silhouette_score(Z, modelo.labels_)) if len(grupos) > 1 else None
        )
        candidatos.append(
            Candidato(
                k=k,
                inercia=_redondear(float(modelo.inertia_)),
                silueta=None if silueta is None else _redondear(silueta),
            )
        )
    elegido = elegir_k(candidatos)
    ganador = next(candidato for candidato in candidatos if candidato.k == elegido)
    assert ganador.silueta is not None  # k >= 2 por construcción
    return Seleccion(
        k_max=tope,
        candidatos=tuple(candidatos),
        k=elegido,
        silueta=ganador.silueta,
        modelo=modelos[elegido],
    )


@dataclass(frozen=True)
class Perfil:
    """Un grupo: orden estable, tamaño y etiqueta derivada de sus rasgos."""

    perfil: int
    cluster: int
    vuelos: int
    proporcion: float
    etiqueta: str
    descripcion_orden: str
    centroide: dict[str, float]


def _redondear(valor: float, decimales: int = 6) -> float:
    return round(float(valor), decimales)


def _unir(nombres: list[str]) -> str:
    if len(nombres) == 1:
        return nombres[0]
    return " y ".join([", ".join(nombres[:-1]), nombres[-1]])


def etiqueta_del_centroide(centro_estandarizado) -> str:
    """Etiqueta corta a partir de los dos rasgos dominantes del centroide.

    «Dominante» es el mayor ``|z|`` del centroide estandarizado (empate: orden de
    ``VARIABLES``) y la frase solo declara la dirección respecto a la media de
    los vuelos agrupados. No se inventa significado de negocio ni se usan
    identificadores: la etiqueta describe el dato.
    """
    centro = np.asarray(centro_estandarizado, dtype=float)
    orden = sorted(range(len(VARIABLES)), key=lambda i: (-abs(centro[i]), i))
    dominantes = orden[:2]
    por_encima = [VARIABLES[i] for i in dominantes if centro[i] >= 0]
    por_debajo = [VARIABLES[i] for i in dominantes if centro[i] < 0]
    partes = []
    if por_encima:
        partes.append(f"{_unir(por_encima)} por encima de la media")
    if por_debajo:
        partes.append(f"{_unir(por_debajo)} por debajo de la media")
    return " · ".join(partes)


def perfilar(
    datos: pd.DataFrame, escalador: StandardScaler, seleccion: Seleccion
) -> list[Perfil]:
    """Traduce los grupos a unidades originales y los ordena como el cuaderno.

    El orden es de menor a mayor retraso medio de llegada, con el desempate
    estable del cuaderno (etiqueta de cluster ascendente); el primer y el último
    perfil reciben las descripciones ``Menor retraso medio`` y
    ``Mayor retraso medio``, y los intermedios ``Perfil intermedio``.
    """
    centros = seleccion.modelo.cluster_centers_
    originales = escalador.inverse_transform(centros)
    etiquetas = seleccion.modelo.labels_
    columna_llegada = VARIABLES.index("retraso_llegada_min")
    orden = sorted(
        range(len(centros)), key=lambda cluster: float(originales[cluster][columna_llegada])
    )

    perfiles: list[Perfil] = []
    for posicion, cluster in enumerate(orden, start=1):
        if posicion == len(orden):
            descripcion = "Mayor retraso medio"
        elif posicion == 1:
            descripcion = "Menor retraso medio"
        else:
            descripcion = "Perfil intermedio"
        vuelos = int(np.count_nonzero(etiquetas == cluster))
        perfiles.append(
            Perfil(
                perfil=posicion,
                cluster=int(cluster),
                vuelos=vuelos,
                proporcion=_redondear(vuelos / len(etiquetas)),
                etiqueta=etiqueta_del_centroide(centros[cluster]),
                descripcion_orden=descripcion,
                centroide={
                    variable: _redondear(originales[cluster][indice], 4)
                    for indice, variable in enumerate(VARIABLES)
                },
            )
        )
    return perfiles


def asignar(datos: pd.DataFrame, seleccion: Seleccion, perfiles: list[Perfil]) -> list[dict]:
    """Un perfil por vuelo, en el orden del CSV de entrada."""
    mapa = {perfil.cluster: perfil.perfil for perfil in perfiles}
    return [
        {
            "vuelo_id": str(vuelo_id),
            "perfil": mapa[int(cluster)],
            "cluster": int(cluster),
        }
        for vuelo_id, cluster in zip(datos["vuelo_id"], seleccion.modelo.labels_)
    ]


def protocolo() -> str:
    """Firma del protocolo reproducido, para el informe y el CSV exportado."""
    return f"kmeans++/semilla{SEMILLA}/n_init{N_INIT}/sklearn{sklearn.__version__}"


def ejecutar(datos: pd.DataFrame) -> dict:
    """Ejecuta el lote completo y devuelve el informe (sin escribir nada)."""
    limpio = validar(datos)
    escalador, Z = estandarizar(limpio)
    seleccion = seleccionar(limpio, Z)
    perfiles = perfilar(limpio, escalador, seleccion)
    asignacion = asignar(limpio, seleccion, perfiles)

    return {
        "modelo": {
            "algoritmo": "k-means",
            "init": INIT,
            "semilla": SEMILLA,
            "n_init": N_INIT,
            "escalado": (
                f"StandardScaler ajustado sobre los {len(limpio)} vuelos agrupados"
            ),
            "seleccion_k": (
                "silueta máxima entre k=1..k_max; en empate, el menor k"
            ),
            "variables": list(VARIABLES),
            "metadatos": list(METADATOS),
            "protocolo": protocolo(),
            "vuelos": len(limpio),
            "periodo": {
                "desde": limpio["fecha_operacion"].min().date().isoformat(),
                "hasta": limpio["fecha_operacion"].max().date().isoformat(),
            },
            "alcance": (
                "retrospectivo por vuelo: describe la operación ya terminada; "
                "no es un predictor ni un puntaje de riesgo"
            ),
        },
        "seleccion": {
            "k_max": seleccion.k_max,
            "k": seleccion.k,
            "silueta": seleccion.silueta,
            "candidatos": [
                {
                    "k": candidato.k,
                    "inercia": candidato.inercia,
                    "silueta": candidato.silueta,
                }
                for candidato in seleccion.candidatos
            ],
        },
        "perfiles": [
            {
                "perfil": perfil.perfil,
                "cluster": perfil.cluster,
                "vuelos": perfil.vuelos,
                "proporcion": perfil.proporcion,
                "etiqueta": perfil.etiqueta,
                "descripcion_orden": perfil.descripcion_orden,
                "centroide": perfil.centroide,
            }
            for perfil in perfiles
        ],
        "asignacion": asignacion,
        "exportacion": {
            "destino": None,
            "columnas": list(COLUMNAS_EXPORTACION),
            "filas": len(asignacion),
            "escrituras": 0,
            "motivo": "sin --exportar-destino: el lote no escribe archivos",
        },
        "salida": {
            "detalle": (
                "perfiles y asignación por vuelo; sin etiquetas de incidencia, "
                "sin puntajes y sin datos personales"
            ),
            "archivos_escritos": 0,
        },
    }


def validar_destino(
    destino: Path | str,
    *,
    forzar: bool = False,
    directorio_datos: Path | str = DIRECTORIO_DATOS,
) -> Path:
    """Devuelve la ruta resuelta o falla si la guarda del lote no la permite.

    Se niega a escribir dentro de ``datasets/`` (solo lectura, también a través
    de ``..``), sobre un directorio, sobre un archivo existente sin ``--forzar``
    y cuando el directorio padre no existe (el lote no crea directorios).
    """
    ruta = Path(destino).expanduser()
    if not ruta.is_absolute():
        ruta = Path.cwd() / ruta
    ruta = ruta.resolve()
    datos = Path(directorio_datos).expanduser().resolve()
    if ruta == datos or datos in ruta.parents:
        raise ErrorDestino(
            f"El destino {ruta} está dentro de datasets/ ({datos}), que es de "
            "solo lectura para este lote."
        )
    if ruta.is_dir():
        raise ErrorDestino(f"El destino {ruta} es un directorio, no un archivo.")
    if ruta.exists() and not forzar:
        raise ErrorDestino(
            f"El destino {ruta} ya existe; use --forzar para sobrescribirlo."
        )
    if not ruta.parent.is_dir():
        raise ErrorDestino(
            f"El directorio de destino no existe: {ruta.parent}. "
            "El lote no crea directorios."
        )
    return ruta


def exportar(informe: dict, destino: Path) -> int:
    """Escribe el CSV de asignación con el contrato de ``COLUMNAS_EXPORTACION``.

    Es un archivo plano para un cargador posterior, **fuera** de la base: este
    lote no abre conexiones ni escribe en Postgres. Devuelve el número de filas.
    """
    etiquetas = {perfil["perfil"]: perfil["etiqueta"] for perfil in informe["perfiles"]}
    k = informe["seleccion"]["k"]
    silueta = f"{informe['seleccion']['silueta']:.6f}"
    firma = informe["modelo"]["protocolo"]
    with destino.open("w", encoding="utf-8", newline="") as archivo:
        escritor = csv.writer(archivo, lineterminator="\n")
        escritor.writerow(COLUMNAS_EXPORTACION)
        for vuelo in informe["asignacion"]:
            escritor.writerow(
                [
                    vuelo["vuelo_id"],
                    vuelo["perfil"],
                    vuelo["cluster"],
                    etiquetas[vuelo["perfil"]],
                    k,
                    silueta,
                    firma,
                ]
            )
    return len(informe["asignacion"])


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(
        prog="kmeans.py",
        description=(
            "Perfiles retrospectivos por vuelo con K-Means (T24, S7) sobre "
            "datasets/derivados/kmeans_features.csv: StandardScaler, k por "
            "silueta y KMeans++ con la semilla del cuaderno. No sirve rutas, no "
            "escribe la base y no es un predictor."
        ),
        epilog=(
            "Salida: informe JSON determinista por stdout (k elegido, silueta, "
            "perfiles y asignación por vuelo). Sin --exportar-destino no escribe "
            "ningún archivo; --seco planea la exportación y tampoco escribe."
        ),
    )
    analizador.add_argument(
        "--datos",
        type=Path,
        default=RUTA_DATOS,
        help="CSV de entrada (por defecto datasets/derivados/kmeans_features.csv).",
    )
    analizador.add_argument(
        "--seco",
        action="store_true",
        help=(
            "Calcula el informe y no escribe archivos. Con --exportar-destino "
            "valida el destino y lo informa, sin crear el CSV."
        ),
    )
    analizador.add_argument(
        "--exportar-destino",
        type=Path,
        default=None,
        metavar="RUTA",
        help=(
            "Escribe el CSV de asignación para un cargador posterior, fuera de "
            "datasets/ y fuera de la base. Nunca sobrescribe sin --forzar."
        ),
    )
    analizador.add_argument(
        "--forzar",
        action="store_true",
        help="Permite sobrescribir un CSV de exportación existente.",
    )
    opciones = analizador.parse_args(argv)

    destino = None
    if opciones.exportar_destino is not None:
        try:
            destino = validar_destino(opciones.exportar_destino, forzar=opciones.forzar)
        except ErrorDestino as error:
            print(f"error: {error}", file=sys.stderr)
            return 2

    try:
        informe = ejecutar(cargar(opciones.datos))
    except ErrorDatosKMeans as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if destino is not None:
        informe["exportacion"]["destino"] = str(destino)
        if opciones.seco:
            informe["exportacion"]["motivo"] = (
                "--seco: el destino se planea y no se escribe ningún archivo"
            )
        else:
            try:
                exportar(informe, destino)
            except OSError as error:
                print(
                    "error: no se pudo escribir "
                    f"{destino}: {error.strerror or error}",
                    file=sys.stderr,
                )
                return 3
            informe["exportacion"]["escrituras"] = 1
            informe["exportacion"]["motivo"] = (
                "CSV de asignación para un cargador posterior "
                "(interno.perfil_vuelo, sin migración en este corte)"
            )
            informe["salida"]["archivos_escritos"] = 1

    print(json.dumps(informe, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
