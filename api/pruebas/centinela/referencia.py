"""Referencia independiente de optimalidad para las pruebas del Centinela (T06 · S7).

Implementa un Dijkstra ingenuo que **no** importa el módulo de producción:
lee ``nodos.csv`` y ``conexiones.csv`` con la biblioteca estándar y recorre el
grafo con una cola de prioridad sobre ``tiempo_min``. Sirve como contraste
diferencial de ``api/app/servicios/centinela.py`` (A*), tal como exige
``AGENT.md`` §6.1 ("Dijkstra se conserva como referencia de optimalidad en
pruebas, no se expone en el API").

Este archivo no es una prueba: ``unittest discover`` solo recolecta
``test*.py``.
"""

from __future__ import annotations

import csv
import heapq
import math
from itertools import count
from pathlib import Path


def _leer(ruta: Path) -> list[dict[str, str]]:
    """Lee un CSV con BOM opcional, sin dependencias externas."""
    with ruta.open(encoding="utf-8-sig", newline="") as archivo:
        return list(csv.DictReader(archivo))


def cargar_grafo(directorio: Path) -> dict[str, dict[str, float]]:
    """Devuelve ``{origen: {destino: tiempo_min}}`` con arcos disponibles."""
    nodos = _leer(directorio / "nodos.csv")
    conexiones = _leer(directorio / "conexiones.csv")
    aeropuertos = {n["nodo_id"]: n["aeropuerto"] for n in nodos}
    grafo: dict[str, dict[str, float]] = {nodo_id: {} for nodo_id in aeropuertos}
    for fila in conexiones:
        if str(fila["disponible"]).strip().lower() not in {"true", "1"}:
            continue
        origen, destino = fila["nodo_origen"], fila["nodo_destino"]
        assert aeropuertos[origen] == aeropuertos[destino]
        grafo[origen][destino] = float(fila["tiempo_min"])
    return grafo


def cargar_coordenadas(directorio: Path) -> dict[str, tuple[float, float]]:
    return {
        fila["nodo_id"]: (float(fila["x_m"]), float(fila["y_m"]))
        for fila in _leer(directorio / "nodos.csv")
    }


def dijkstra(
    grafo: dict[str, dict[str, float]], origen: str, destino: str
) -> tuple[list[str] | None, float, list[str]]:
    """Dijkstra de referencia: ``(ruta, costo, nodos_expandidos)``.

    Vecinos recorridos por identificador para que los empates sean
    reproducibles, igual que en el cuaderno de búsqueda.
    """
    contador = count()
    cola: list[tuple[float, int, str]] = [(0.0, next(contador), origen)]
    mejor: dict[str, float] = {origen: 0.0}
    previo: dict[str, str] = {}
    expandidos: list[str] = []
    while cola:
        costo, _, actual = heapq.heappop(cola)
        if costo > mejor.get(actual, math.inf):
            continue
        expandidos.append(actual)
        if actual == destino:
            ruta = [destino]
            while ruta[-1] != origen:
                ruta.append(previo[ruta[-1]])
            return ruta[::-1], costo, expandidos
        for vecino in sorted(grafo[actual]):
            nuevo = costo + grafo[actual][vecino]
            if nuevo < mejor.get(vecino, math.inf) - 1e-12:
                mejor[vecino] = nuevo
                previo[vecino] = actual
                heapq.heappush(cola, (nuevo, next(contador), vecino))
    return None, math.inf, expandidos
