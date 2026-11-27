"""Cierre temporal de tramos: what-if de rutas sobre el grafo del Centinela (T21 · S6.1).

Capa **pura** de simulación de cierre: recibe el grafo que ya cargó
:mod:`app.servicios.centinela` y un conjunto de arcos cerrados
``(nodo_origen, nodo_destino)`` o un nodo cerrado, y devuelve la comparación
explícita entre la ruta vigente y la ruta que queda con el cierre. No hay HTTP,
no hay SQL, no hay migraciones, no se lee disco ni reloj, no se toca
``centinela.py`` y no se persiste nada.

Reutilización, no reimplementación. La búsqueda es **la misma** del Centinela:
esta capa solo entrega un grafo con arcos suprimidos (:func:`dataclasses.replace`
sobre :class:`~app.servicios.centinela.Grafo`) y llama a
:func:`~app.servicios.centinela.buscar_ruta`, de modo que se conservan la
heurística ``minutos_por_metro_min * distancia_euclidiana(n, objetivo)``, el
desempate ``(f, contador de inserción, nodo_id)``, la validación de arranque y
los avisos ``SIN_RUTA_INTERNA`` / motivos ``AEROPUERTOS_DISTINTOS`` y
``SIN_CAMINO`` (``AGENT.md`` §6.1). La constante heurística del grafo commiteado
se conserva intacta: quitar arcos solo puede aumentar el costo real, así que la
cota sigue siendo admisible y consistente; recalcularla no cambiaría el costo
óptimo, solo el orden de expansión.

Los cierres son **dirigidos**, como ``conexiones.csv``. Para cerrar ida y vuelta
—lo que el cuaderno de búsqueda hace con ``LIM03 ↔ LIM04``— se nombran los dos
sentidos de forma explícita; una petición que solo aporta el par sin sentido (un
``set``/``frozenset``) se rechaza porque cerraría los dos sentidos sin decirlo.

Qué se rechaza, antes de buscar (nunca se adivina ni se ignora en silencio):

- un ``nodo_id`` desconocido (``NodoDesconocido`` del Centinela);
- un arco que no existe entre los arcos **activos** (``disponible = true``), o
  sea también uno con ``disponible = false`` (``AristaDesconocida``);
- un arco cuyos extremos están en aeropuertos distintos
  (``CierreEntreAeropuertos``), porque el grafo no tiene arcos entre
  aeropuertos y el what-if no los inventa;
- una petición ambigua de doble sentido (``CierreAmbiguo``) o mal formada
  (``CierreInvalido``).

Lectura operativa (lo que este módulo significa y lo que no).

- Es un **qué pasaría**: responde «si se cierra este tramo, ¿sigue habiendo
  ruta, cuánto tarda y cuánto cambia?» para que el operador compare antes de
  decidir.
- Nunca es una decisión almacenada: no escribe el cierre, no altera el grafo
  commiteado, no cambia la alerta, no cierra nada en campo y no sustituye la
  ruta vigente que sirve el Centinela. La misma consulta puede repetirse y
  devuelve siempre el mismo resultado; el efecto sobre el estado del sistema es
  ninguno.
- Cuando no queda ruta, el resultado es **seguro por negación**: se informa
  ``ruta_despues: None`` con ``SIN_RUTA_INTERNA`` y una explicación que dice qué
  se cortó y qué probó A*, sin afirmar que el equipaje se perdió ni que el
  tramo está cerrado de verdad.
- ``alternativas_probadas`` cuenta los arcos que la búsqueda con el cierre
  examinó (la salida de cada nodo expandido): es la medida comparable del
  esfuerzo del desvío, no una probabilidad.

Contrato de salida (:class:`EvaluacionCierre`): ``origen``, ``destino``,
``ruta_antes``, ``ruta_despues``, ``delta_minutos``, ``alternativas_probadas``,
``aristas_cerradas``, ``nodos_cerrados``, ``aviso``, ``motivo`` y
``explicacion``. ``delta_minutos`` es ``ruta_despues.minutos -
ruta_antes.minutos`` redondeado a 3 decimales, o ``None`` si alguna de las dos
rutas no existe. Las explicaciones se formatean con 3 decimales para que sean
comparables.

Experimento documentado del cuaderno de búsqueda (paso 6, «Simular el cierre de
un tramo en Lima»), reproducible con los CSV commiteados y fijado en las
pruebas:``LIM01 → LIM06`` cuesta ``8.62`` min por ``LIM01, LIM02, LIM03, LIM04,
LIM06``; al cerrar ``LIM03 ↔ LIM04`` la ruta pasa a ``8.769`` min por ``LIM01,
LIM02, LIM03, LIM05, LIM06`` (``+0.149``), y al cerrar los seis arcos incidentes
de ``LIM06`` no queda ruta (``SIN_RUTA_INTERNA``). Cerrar solo el sentido
``LIM03 → LIM04`` produce el mismo desvío, porque el sentido contrario no
participa de la ruta nueva.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Iterable, Sequence

from app.servicios.centinela import (
    AVISO_SIN_RUTA_INTERNA,
    MOTIVO_AEROPUERTOS_DISTINTOS,
    MOTIVO_SIN_CAMINO,
    Busqueda,
    Grafo,
    NodoDesconocido,
    Ruta,
    buscar_ruta,
)

CIERRE_NO_DECIDE = (
    "El what-if informa, no decide: no se persiste ni cambia la ruta vigente."
)

DECIMALES = 3


class CierreInvalido(ValueError):
    """La petición de cierre no se puede interpretar sin adivinar."""


class AristaDesconocida(CierreInvalido):
    """El arco pedido no existe entre los arcos activos del grafo."""


class CierreEntreAeropuertos(CierreInvalido):
    """El arco pedido une extremos de aeropuertos distintos."""


class CierreAmbiguo(CierreInvalido):
    """La petición cerraría los dos sentidos sin nombrarlos."""


@dataclass(frozen=True)
class EvaluacionCierre:
    """Comparación entre la ruta vigente y la ruta con el cierre aplicado."""

    origen: str
    destino: str
    ruta_antes: Ruta | None
    ruta_despues: Ruta | None
    delta_minutos: float | None
    alternativas_probadas: int
    aristas_cerradas: tuple[tuple[str, str], ...]
    nodos_cerrados: tuple[str, ...]
    aviso: str | None
    motivo: str | None
    explicacion: str

    @property
    def hay_ruta(self) -> bool:
        """``True`` solo si A* alcanzó el destino con el cierre aplicado."""
        return self.ruta_despues is not None

    def como_dict(self) -> dict[str, object]:
        """Forma serializable del what-if (sin sobre: esta capa no habla HTTP)."""
        return {
            "origen": self.origen,
            "destino": self.destino,
            "ruta_antes": None
            if self.ruta_antes is None
            else self.ruta_antes.como_dict(),
            "ruta_despues": None
            if self.ruta_despues is None
            else self.ruta_despues.como_dict(),
            "delta_minutos": self.delta_minutos,
            "alternativas_probadas": self.alternativas_probadas,
            "aristas_cerradas": [
                {"nodo_origen": origen, "nodo_destino": destino}
                for origen, destino in self.aristas_cerradas
            ],
            "nodos_cerrados": list(self.nodos_cerrados),
            "aviso": self.aviso,
            "motivo": self.motivo,
            "explicacion": self.explicacion,
        }


def _zona(grafo: Grafo, nodo_id: str) -> str:
    return f"{grafo.nodos[nodo_id].nombre_zona} ({nodo_id})"


def _exigir_nodo(grafo: Grafo, nodo_id: object) -> str:
    if not isinstance(nodo_id, str) or not nodo_id.strip():
        raise CierreInvalido(
            "Todo nodo del cierre debe ser un identificador no vacío; "
            f"se recibió {nodo_id!r}."
        )
    limpio = nodo_id.strip()
    if limpio not in grafo.nodos:
        raise NodoDesconocido(
            f"El nodo {limpio!r} no existe en el grafo de búsqueda."
        )
    return limpio


def _par(item: object, indice: int) -> tuple[str, str]:
    """Lee un arco dirigido de la petición, rechazando lo que sería ambiguo."""
    if isinstance(item, (set, frozenset)):
        nodos = ", ".join(repr(nodo) for nodo in sorted(item, key=str))
        raise CierreAmbiguo(
            f"El cierre {indice} no indica sentido ({nodos}): con ese par se "
            "cerrarían los dos sentidos del tramo sin nombrarlos. Los arcos de "
            "conexiones.csv son dirigidos; para cerrar ida y vuelta hay que "
            "nombrar cada sentido, por ejemplo ('A', 'B') y ('B', 'A')."
        )
    if isinstance(item, str):
        raise CierreInvalido(
            f"El cierre {indice} debe ser un par (nodo_origen, nodo_destino); "
            f"se recibió {item!r}."
        )
    try:
        valores = tuple(item)  # type: ignore[arg-type]
    except TypeError:
        raise CierreInvalido(
            f"El cierre {indice} debe ser un par (nodo_origen, nodo_destino); "
            f"se recibió {item!r}."
        ) from None
    if len(valores) != 2:
        raise CierreInvalido(
            f"El cierre {indice} debe tener exactamente dos nodos "
            f"(nodo_origen, nodo_destino); se recibieron {len(valores)}."
        )
    return valores[0], valores[1]


def _arista_existe(grafo: Grafo, origen: str, destino: str) -> bool:
    return any(arco.nodo_destino == destino for arco in grafo.vecinos(origen))


def aristas_de_nodo(grafo: Grafo, nodo_id: str) -> tuple[tuple[str, str], ...]:
    """Arcos activos que entran o salen de ``nodo_id``, ordenados y dirigidos."""
    nodo = _exigir_nodo(grafo, nodo_id)
    return tuple(
        sorted(
            (origen, arco.nodo_destino)
            for origen in grafo.nodos
            for arco in grafo.vecinos(origen)
            if origen == nodo or arco.nodo_destino == nodo
        )
    )


def _resolver(
    grafo: Grafo,
    aristas_cerradas: Iterable[object],
    nodos_cerrados: Iterable[object],
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Valida la petición y devuelve el cierre efectivo, ordenado y sin duplicados."""
    explicitas: list[tuple[str, str]] = []
    for indice, item in enumerate(aristas_cerradas, start=1):
        origen, destino = _par(item, indice)
        origen = _exigir_nodo(grafo, origen)
        destino = _exigir_nodo(grafo, destino)
        if grafo.aeropuerto(origen) != grafo.aeropuerto(destino):
            raise CierreEntreAeropuertos(
                f"El cierre {origen} -> {destino} cruza aeropuertos "
                f"({grafo.aeropuerto(origen)!r} -> {grafo.aeropuerto(destino)!r}): "
                "conexiones.csv no tiene arcos entre aeropuertos y el what-if no "
                "los inventa."
            )
        if not _arista_existe(grafo, origen, destino):
            raise AristaDesconocida(
                f"El arco {origen} -> {destino} no existe entre los arcos activos "
                "(disponible = true) del grafo; solo se puede cerrar lo que el "
                "Centinela recorre."
            )
        explicitas.append((origen, destino))

    nodos: list[str] = []
    for item in nodos_cerrados:
        nodos.append(_exigir_nodo(grafo, item))

    cerradas = set(explicitas)
    for nodo_id in nodos:
        cerradas.update(aristas_de_nodo(grafo, nodo_id))
    return tuple(sorted(cerradas)), tuple(sorted(set(nodos)))


def _grafo_con_cierre(
    grafo: Grafo, cerradas: frozenset[tuple[str, str]]
) -> Grafo:
    """Copia el grafo del Centinela sin los arcos cerrados (el original no cambia)."""
    vecinos = {
        nodo_id: tuple(
            arco
            for arco in grafo.vecinos(nodo_id)
            if (nodo_id, arco.nodo_destino) not in cerradas
        )
        for nodo_id in grafo.nodos
    }
    return replace(grafo, vecinos_por_nodo=MappingProxyType(vecinos))


def _sin_entradas(grafo: Grafo, nodo_id: str) -> bool:
    return not any(
        arco.nodo_destino == nodo_id
        for origen in grafo.nodos
        for arco in grafo.vecinos(origen)
    )


def _explicar_sin_ruta(
    grafo: Grafo,
    grafo_cerrado: Grafo,
    origen: str,
    destino: str,
    busqueda: Busqueda,
    aristas_cerradas: Sequence[tuple[str, str]],
    alternativas_probadas: int,
) -> str:
    if busqueda.motivo == MOTIVO_AEROPUERTOS_DISTINTOS:
        return (
            f"{AVISO_SIN_RUTA_INTERNA}: {origen} y {destino} no comparten "
            "aeropuerto, así que no hay ruta interna que recalcular y el cierre "
            f"no cambia el resultado. {CIERRE_NO_DECIDE}"
        )
    if not any(grafo_cerrado.vecinos(origen)):
        detalle = f"{_zona(grafo, origen)} queda sin ninguna salida activa."
    elif _sin_entradas(grafo_cerrado, destino):
        detalle = f"{_zona(grafo, destino)} queda sin ninguna entrada activa."
    else:
        cantidad = len(aristas_cerradas)
        detalle = (
            f"Los {cantidad} arcos cerrados cortan todos los caminos activos "
            "entre los dos nodos."
        )
    return (
        f"{AVISO_SIN_RUTA_INTERNA}: con el cierre aplicado no hay ruta entre "
        f"{_zona(grafo, origen)} y {_zona(grafo, destino)}; A* expandió "
        f"{len(busqueda.expandidos)} nodos y probó {alternativas_probadas} "
        f"arcos. {detalle} {CIERRE_NO_DECIDE}"
    )


def _explicar_con_ruta(
    grafo: Grafo,
    origen: str,
    destino: str,
    antes: Ruta,
    despues: Ruta,
    aristas_cerradas: Sequence[tuple[str, str]],
    nodos_cerrados: Sequence[str],
    delta_minutos: float,
) -> str:
    tramo = f"entre {_zona(grafo, origen)} y {_zona(grafo, destino)}"
    if not aristas_cerradas and not nodos_cerrados:
        return (
            f"Sin cierre, la ruta vigente se mantiene: "
            f"{antes.minutos:.{DECIMALES}f} min en {len(antes.pasos)} pasos {tramo}."
        )
    cantidad = len(aristas_cerradas)
    arcos = "arco" if cantidad == 1 else "arcos"
    return (
        f"Con el cierre de {cantidad} {arcos}, la ruta pasa de "
        f"{antes.minutos:.{DECIMALES}f} a {despues.minutos:.{DECIMALES}f} min "
        f"({delta_minutos:+.{DECIMALES}f}) y de {len(antes.pasos)} a "
        f"{len(despues.pasos)} pasos {tramo}. {CIERRE_NO_DECIDE}"
    )


def evaluar_cierre(
    grafo: Grafo,
    origen: str,
    destino: str,
    *,
    aristas_cerradas: Iterable[object] = (),
    nodos_cerrados: Iterable[object] = (),
) -> EvaluacionCierre:
    """Recalcula el A* con el cierre aplicado y compara con la ruta vigente.

    ``grafo`` es el grafo ya cargado por el Centinela (no se modifica).
    ``aristas_cerradas`` son arcos **dirigidos** ``(nodo_origen,
    nodo_destino)``; ``nodos_cerrados`` aíslan un nodo cerrando todos sus arcos
    incidentes. Cualquier petición que el módulo no pueda interpretar sin
    adivinar lanza :class:`CierreInvalido` (o una de sus subclases) **antes** de
    buscar, de modo que un rechazo no deja resultado parcial.
    """
    origen = _exigir_nodo(grafo, origen)
    destino = _exigir_nodo(grafo, destino)
    cerradas, nodos = _resolver(grafo, aristas_cerradas, nodos_cerrados)

    antes = buscar_ruta(grafo, origen, destino)
    grafo_cerrado = _grafo_con_cierre(grafo, frozenset(cerradas)) if cerradas else grafo
    despues = buscar_ruta(grafo_cerrado, origen, destino)

    # Alternativas probadas: arcos que la búsqueda con el cierre examinó al
    # expandir cada nodo (misma cifra que produce el A* reutilizado).
    alternativas_probadas = sum(
        len(grafo_cerrado.vecinos(nodo_id)) for nodo_id in despues.expandidos
    )

    delta_minutos = (
        round(despues.ruta.minutos - antes.ruta.minutos, DECIMALES)
        if antes.ruta is not None and despues.ruta is not None
        else None
    )

    if despues.ruta is None:
        explicacion = _explicar_sin_ruta(
            grafo,
            grafo_cerrado,
            origen,
            destino,
            despues,
            cerradas,
            alternativas_probadas,
        )
    elif antes.ruta is None:  # no ocurre: quitar arcos no crea rutas
        explicacion = (
            f"Sin ruta antes del cierre y con ruta de {despues.ruta.minutos:.{DECIMALES}f} "
            f"min después: revisar el grafo de entrada. {CIERRE_NO_DECIDE}"
        )
    else:
        explicacion = _explicar_con_ruta(
            grafo,
            origen,
            destino,
            antes.ruta,
            despues.ruta,
            cerradas,
            nodos,
            delta_minutos,
        )

    return EvaluacionCierre(
        origen=origen,
        destino=destino,
        ruta_antes=antes.ruta,
        ruta_despues=despues.ruta,
        delta_minutos=delta_minutos,
        alternativas_probadas=alternativas_probadas,
        aristas_cerradas=cerradas,
        nodos_cerrados=nodos,
        aviso=despues.aviso,
        motivo=despues.motivo,
        explicacion=explicacion,
    )


__all__ = [
    "CIERRE_NO_DECIDE",
    "AristaDesconocida",
    "CierreAmbiguo",
    "CierreEntreAeropuertos",
    "CierreInvalido",
    "EvaluacionCierre",
    "aristas_de_nodo",
    "evaluar_cierre",
]
