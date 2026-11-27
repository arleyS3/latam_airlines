"""Centinela de rampa: grafo dirigido y A* sobre los CSV de búsqueda (T06 · S7).

Implementa la regla de ``AGENT.md`` §6.1 sin dependencias externas y sin base de
datos:

- el grafo se construye **solo** con arcos ``disponible = true`` de
  ``conexiones.csv``; el costo de un tramo es ``tiempo_min`` como ``g(n)``;
- ``h(n) = minutos_por_metro_min * distancia_euclidiana(n, objetivo)`` con
  ``minutos_por_metro_min`` = mínimo de ``tiempo_min / distancia_m`` entre los
  arcos activos con ``distancia_m > 0`` (consistente por desigualdad
  triangular);
- el desempate del montículo es ``(f, contador de inserción, nodo_id)``, así
  que la misma consulta devuelve siempre la misma ruta sin depender del orden de
  las filas del CSV;
- origen y destino deben compartir aeropuerto; si no, no hay ruta y se informa
  el aviso ``SIN_RUTA_INTERNA``;
- los CSV son de solo lectura y se validan al arrancar: extremos existentes y
  del mismo aeropuerto, ``tiempo_min > 0``, sin autolazos, sin pares ni
  identificadores duplicados. Una fila inválida falla con error explícito, nunca
  se ignora en silencio;
- la salida ``{algoritmo, minutos, pasos[]}`` redondea ``minutos`` a 3
  decimales.

Dijkstra no se implementa aquí: ``AGENT.md`` §6.1 lo reserva como referencia de
optimalidad en las pruebas, no se expone en el API.
"""

from __future__ import annotations

import csv
import heapq
import math
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence

ALGORITMO = "A*"
AVISO_SIN_RUTA_INTERNA = "SIN_RUTA_INTERNA"
MOTIVO_AEROPUERTOS_DISTINTOS = "AEROPUERTOS_DISTINTOS"
MOTIVO_SIN_CAMINO = "SIN_CAMINO"

COLUMNAS_NODOS = ("nodo_id", "aeropuerto", "nombre_zona", "x_m", "y_m")
COLUMNAS_CONEXIONES = (
    "conexion_id",
    "nodo_origen",
    "nodo_destino",
    "distancia_m",
    "tiempo_min",
    "disponible",
)

_INFINITO = math.inf


class ErrorDatosGrafo(ValueError):
    """Los CSV del grafo no cumplen las reglas de ``AGENT.md`` §6.1/§7.1."""


class NodoDesconocido(ValueError):
    """Se pidió una ruta con un ``nodo_id`` que no existe en el grafo."""


@dataclass(frozen=True)
class Nodo:
    nodo_id: str
    aeropuerto: str
    nombre_zona: str
    x_m: float
    y_m: float


@dataclass(frozen=True)
class Arco:
    nodo_destino: str
    tiempo_min: float
    distancia_m: float


@dataclass(frozen=True)
class Paso:
    nodo_id: str
    nombre_zona: str


@dataclass(frozen=True)
class Ruta:
    """Ruta óptima lista para el sobre de respuesta (``AGENT.md`` §5.4)."""

    algoritmo: str
    minutos: float
    pasos: tuple[Paso, ...]

    @property
    def nodos(self) -> tuple[str, ...]:
        return tuple(paso.nodo_id for paso in self.pasos)

    def como_dict(self) -> dict[str, object]:
        return {
            "algoritmo": self.algoritmo,
            "minutos": self.minutos,
            "pasos": [
                {"nodo_id": paso.nodo_id, "nombre_zona": paso.nombre_zona}
                for paso in self.pasos
            ],
        }


@dataclass(frozen=True)
class Busqueda:
    """Resultado de la búsqueda; ``motivo``/``expandidos`` son de diagnóstico."""

    ruta: Ruta | None
    aviso: str | None
    motivo: str | None
    expandidos: tuple[str, ...]


def _leer_filas(
    ruta: Path, columnas: Sequence[str]
) -> list[tuple[int, dict[str, str]]]:
    """Lee un CSV UTF-8 (con o sin BOM) validando encabezado y número de campos."""
    nombre = ruta.name
    try:
        with ruta.open(encoding="utf-8-sig", newline="") as archivo:
            lector = csv.reader(archivo, strict=True)
            try:
                encabezado = next(lector)
            except StopIteration:
                raise ErrorDatosGrafo(f"{nombre}: el archivo está vacío.") from None
            if tuple(encabezado) != tuple(columnas):
                raise ErrorDatosGrafo(
                    f"{nombre}: encabezado inesperado {tuple(encabezado)!r}; "
                    f"se esperaba {tuple(columnas)!r}."
                )
            filas: list[tuple[int, dict[str, str]]] = []
            for numero, campos in enumerate(lector, start=2):
                if not campos:
                    continue
                if len(campos) != len(columnas):
                    raise ErrorDatosGrafo(
                        f"{nombre}: fila {numero} tiene {len(campos)} campos; "
                        f"se esperaban {len(columnas)}."
                    )
                filas.append(
                    (numero, dict(zip(columnas, (campo.strip() for campo in campos))))
                )
            return filas
    except FileNotFoundError:
        raise ErrorDatosGrafo(
            f"{nombre}: no existe el archivo requerido ({ruta})."
        ) from None
    except UnicodeDecodeError as error:
        raise ErrorDatosGrafo(f"{nombre}: no es UTF-8 válido ({error.reason}).") from None
    except csv.Error as error:
        raise ErrorDatosGrafo(f"{nombre}: CSV mal formado ({error}).") from None


def _texto(valor: str, nombre: str, fila: int, campo: str) -> str:
    if not valor:
        raise ErrorDatosGrafo(f"{nombre}: fila {fila}, campo {campo}: está vacío.")
    return valor


def _flotante(valor: str, nombre: str, fila: int, campo: str) -> float:
    try:
        numero = float(valor)
    except ValueError:
        raise ErrorDatosGrafo(
            f"{nombre}: fila {fila}, campo {campo}: valor no numérico {valor!r}."
        ) from None
    if not math.isfinite(numero):
        raise ErrorDatosGrafo(
            f"{nombre}: fila {fila}, campo {campo}: valor no finito {valor!r}."
        )
    return numero


def _booleano(valor: str, nombre: str, fila: int, campo: str) -> bool:
    normalizado = valor.strip().lower()
    if normalizado in {"true", "1"}:
        return True
    if normalizado in {"false", "0"}:
        return False
    raise ErrorDatosGrafo(
        f"{nombre}: fila {fila}, campo {campo}: booleano inválido {valor!r}."
    )


def _cargar_nodos(ruta: Path) -> dict[str, Nodo]:
    nombre = ruta.name
    nodos: dict[str, Nodo] = {}
    for fila, campos in _leer_filas(ruta, COLUMNAS_NODOS):
        nodo_id = _texto(campos["nodo_id"], nombre, fila, "nodo_id")
        if nodo_id in nodos:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila}, nodo duplicado {nodo_id!r}."
            )
        nodos[nodo_id] = Nodo(
            nodo_id=nodo_id,
            aeropuerto=_texto(campos["aeropuerto"], nombre, fila, "aeropuerto"),
            nombre_zona=_texto(campos["nombre_zona"], nombre, fila, "nombre_zona"),
            x_m=_flotante(campos["x_m"], nombre, fila, "x_m"),
            y_m=_flotante(campos["y_m"], nombre, fila, "y_m"),
        )
    if not nodos:
        raise ErrorDatosGrafo(f"{nombre}: no contiene nodos.")
    return nodos


def _cargar_arcos(
    ruta: Path, nodos: Mapping[str, Nodo]
) -> list[tuple[str, Arco]]:
    """Devuelve los arcos activos validados como ``(origen, Arco)``."""
    nombre = ruta.name
    vistos: set[tuple[str, str]] = set()
    identificadores: set[str] = set()
    activos: list[tuple[str, Arco]] = []
    for fila, campos in _leer_filas(ruta, COLUMNAS_CONEXIONES):
        conexion_id = _texto(campos["conexion_id"], nombre, fila, "conexion_id")
        if conexion_id in identificadores:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila}, conexion_id duplicado {conexion_id!r}."
            )
        identificadores.add(conexion_id)
        origen = _texto(campos["nodo_origen"], nombre, fila, "nodo_origen")
        destino = _texto(campos["nodo_destino"], nombre, fila, "nodo_destino")
        if origen == destino:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila} ({conexion_id}), autolazo {origen!r}."
            )
        if (origen, destino) in vistos:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila} ({conexion_id}), par duplicado "
                f"{origen!r} -> {destino!r}."
            )
        vistos.add((origen, destino))
        for nodo_id in (origen, destino):
            if nodo_id not in nodos:
                raise ErrorDatosGrafo(
                    f"{nombre}: fila {fila} ({conexion_id}), nodo inexistente "
                    f"{nodo_id!r}."
                )
        if nodos[origen].aeropuerto != nodos[destino].aeropuerto:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila} ({conexion_id}), extremos en aeropuertos "
                f"distintos ({origen} {nodos[origen].aeropuerto!r} -> "
                f"{destino} {nodos[destino].aeropuerto!r})."
            )
        tiempo_min = _flotante(campos["tiempo_min"], nombre, fila, "tiempo_min")
        if tiempo_min <= 0:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila} ({conexion_id}), tiempo_min debe ser "
                f"mayor que 0; se leyó {campos['tiempo_min']!r}."
            )
        distancia_m = _flotante(campos["distancia_m"], nombre, fila, "distancia_m")
        if distancia_m < 0:
            raise ErrorDatosGrafo(
                f"{nombre}: fila {fila} ({conexion_id}), distancia_m no puede ser "
                f"negativa; se leyó {campos['distancia_m']!r}."
            )
        if _booleano(campos["disponible"], nombre, fila, "disponible"):
            activos.append((origen, Arco(destino, tiempo_min, distancia_m)))
    return activos


@dataclass(frozen=True)
class Grafo:
    """Grafo dirigido de rampa: nodos, vecinos activos y cota de la heurística."""

    nodos: Mapping[str, Nodo]
    vecinos_por_nodo: Mapping[str, tuple[Arco, ...]]
    minutos_por_metro_min: float

    def vecinos(self, nodo_id: str) -> tuple[Arco, ...]:
        return self.vecinos_por_nodo[nodo_id]

    def aeropuerto(self, nodo_id: str) -> str:
        return self.nodos[nodo_id].aeropuerto


def cargar_grafo(directorio: str | Path) -> Grafo:
    """Carga ``nodos.csv`` + ``conexiones.csv`` de solo lectura y valida el grafo."""
    base = Path(directorio)
    nodos = _cargar_nodos(base / "nodos.csv")
    activos = _cargar_arcos(base / "conexiones.csv", nodos)

    agrupados: dict[str, list[Arco]] = {nodo_id: [] for nodo_id in nodos}
    for origen, arco in activos:
        agrupados[origen].append(arco)
    vecinos = {
        nodo_id: tuple(sorted(arcos, key=lambda arco: arco.nodo_destino))
        for nodo_id, arcos in agrupados.items()
    }

    # Mínima relación minutos por metro geométrico entre arcos activos con
    # distancia > 0 (AGENT.md §6.1). Sin arcos medibles, la heurística es 0.
    minutos_por_metro = min(
        (
            arco.tiempo_min / arco.distancia_m
            for arco in (a for arcos in vecinos.values() for a in arcos)
            if arco.distancia_m > 0
        ),
        default=0.0,
    )
    return Grafo(
        nodos=MappingProxyType(dict(nodos)),
        vecinos_por_nodo=MappingProxyType(vecinos),
        minutos_por_metro_min=minutos_por_metro,
    )


def heuristica(grafo: Grafo, objetivo: str) -> dict[str, float]:
    """``h(n) = minutos_por_metro_min * distancia_euclidiana(n, objetivo)``."""
    if objetivo not in grafo.nodos:
        raise NodoDesconocido(f"El nodo {objetivo!r} no existe en el grafo de búsqueda.")
    destino = grafo.nodos[objetivo]
    return {
        nodo_id: grafo.minutos_por_metro_min
        * math.dist((nodo.x_m, nodo.y_m), (destino.x_m, destino.y_m))
        for nodo_id, nodo in grafo.nodos.items()
    }


def _paso(grafo: Grafo, nodo_id: str) -> Paso:
    return Paso(nodo_id=nodo_id, nombre_zona=grafo.nodos[nodo_id].nombre_zona)


def buscar_ruta(grafo: Grafo, origen: str, destino: str) -> Busqueda:
    """A* determinista entre dos nodos del mismo aeropuerto (``AGENT.md`` §6.1)."""
    for nodo_id in (origen, destino):
        if nodo_id not in grafo.nodos:
            raise NodoDesconocido(
                f"El nodo {nodo_id!r} no existe en el grafo de búsqueda."
            )
    if origen == destino:
        return Busqueda(
            ruta=Ruta(ALGORITMO, 0.0, (_paso(grafo, origen),)),
            aviso=None,
            motivo=None,
            expandidos=(origen,),
        )
    if grafo.nodos[origen].aeropuerto != grafo.nodos[destino].aeropuerto:
        return Busqueda(
            ruta=None,
            aviso=AVISO_SIN_RUTA_INTERNA,
            motivo=MOTIVO_AEROPUERTOS_DISTINTOS,
            expandidos=(),
        )

    estimacion = heuristica(grafo, destino)
    desempates = count()
    cola: list[tuple[float, int, str, float]] = [
        (estimacion[origen], next(desempates), origen, 0.0)
    ]
    mejor: dict[str, float] = {origen: 0.0}
    previo: dict[str, str] = {}
    cerrados: set[str] = set()
    expandidos: list[str] = []

    while cola:
        _, _, actual, costo = heapq.heappop(cola)
        if actual in cerrados:
            continue
        cerrados.add(actual)
        expandidos.append(actual)
        if actual == destino:
            camino = [destino]
            while camino[-1] != origen:
                camino.append(previo[camino[-1]])
            camino.reverse()
            return Busqueda(
                ruta=Ruta(
                    ALGORITMO,
                    round(costo, 3),
                    tuple(_paso(grafo, nodo_id) for nodo_id in camino),
                ),
                aviso=None,
                motivo=None,
                expandidos=tuple(expandidos),
            )
        for arco in grafo.vecinos(actual):
            nuevo = costo + arco.tiempo_min
            if nuevo < mejor.get(arco.nodo_destino, _INFINITO):
                mejor[arco.nodo_destino] = nuevo
                previo[arco.nodo_destino] = actual
                heapq.heappush(
                    cola,
                    (
                        nuevo + estimacion[arco.nodo_destino],
                        next(desempates),
                        arco.nodo_destino,
                        nuevo,
                    ),
                )
    return Busqueda(
        ruta=None,
        aviso=AVISO_SIN_RUTA_INTERNA,
        motivo=MOTIVO_SIN_CAMINO,
        expandidos=tuple(expandidos),
    )


__all__ = [
    "ALGORITMO",
    "AVISO_SIN_RUTA_INTERNA",
    "Arco",
    "Busqueda",
    "ErrorDatosGrafo",
    "Grafo",
    "MOTIVO_AEROPUERTOS_DISTINTOS",
    "MOTIVO_SIN_CAMINO",
    "Nodo",
    "NodoDesconocido",
    "Paso",
    "Ruta",
    "buscar_ruta",
    "cargar_grafo",
    "heuristica",
]
