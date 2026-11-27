#!/usr/bin/env python3
"""Pruebas de comportamiento del Centinela A* (T06 · S7).

Cubren las reglas verificables de ``S7``/``AGENT.md`` §6.1:

- grafo dirigido construido solo con arcos ``disponible = true`` y costo
  ``tiempo_min``;
- heurística ``minutos_por_metro_min * distancia_euclidiana(n, objetivo)`` con
  ``minutos_por_metro_min = min(tiempo_min / distancia_m)`` de los arcos
  activos con distancia > 0, consistente por desigualdad triangular;
- desempate por contador monótono de inserción + ``nodo_id`` (misma ruta en
  cada ejecución, sin depender del orden de las filas del CSV);
- origen y destino del mismo aeropuerto; si no, sin ruta con aviso
  ``SIN_RUTA_INTERNA``;
- validación de arranque explícita (mismo aeropuerto, ``tiempo_min > 0``,
  extremos existentes, sin autolazos ni pares duplicados);
- las cuatro filas de paridad de ``AGENT.md`` §6.1 fijadas como prueba;
- contraste de optimalidad contra un Dijkstra de referencia, que no se expone
  en el API.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/centinela -v
"""

from __future__ import annotations

import csv
import hashlib
import math
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
DATOS = RAIZ_REPO / "datasets" / "busqueda"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

import referencia  # noqa: E402  (módulo hermano del directorio de pruebas)
from app.servicios.centinela import (  # noqa: E402
    AVISO_SIN_RUTA_INTERNA,
    ErrorDatosGrafo,
    NodoDesconocido,
    buscar_ruta,
    cargar_grafo,
    heuristica,
)

CABECERA_NODOS = ("nodo_id", "aeropuerto", "nombre_zona", "x_m", "y_m")
CABECERA_CONEXIONES = (
    "conexion_id",
    "nodo_origen",
    "nodo_destino",
    "distancia_m",
    "tiempo_min",
    "disponible",
)

NODOS_MINIMOS = [
    ("A1", "SCL", "Zona A", 0, 0),
    ("A2", "SCL", "Zona B", 100, 0),
    ("A3", "SCL", "Zona C", 200, 0),
    ("B1", "LIM", "Zona X", 0, 0),
]

CONEXIONES_MINIMAS = [
    ("C1", "A1", "A2", 100.0, 1.0, True),
    ("C2", "A2", "A3", 100.0, 1.0, True),
]

# Cuatro filas de paridad documentadas en AGENT.md §6.1.
PARIDAD = {
    ("SCL02", "SCL06"): (6.526, ["SCL02", "SCL03", "SCL05", "SCL06"]),
    ("LIM03", "LIM06"): (4.286, ["LIM03", "LIM04", "LIM06"]),
    ("LIM01", "LIM06"): (8.62, ["LIM01", "LIM02", "LIM03", "LIM04", "LIM06"]),
}


def _escribir_csv(ruta: Path, cabecera, filas, bom: bool = False) -> None:
    codificacion = "utf-8-sig" if bom else "utf-8"
    with ruta.open("w", encoding=codificacion, newline="") as archivo:
        escritor = csv.writer(archivo, lineterminator="\n")
        escritor.writerow(cabecera)
        escritor.writerows(filas)


class CasoGrafo(unittest.TestCase):
    """Grafo de juguete en un directorio temporal del sistema, sin tocar el repo."""

    def setUp(self) -> None:
        self.directorio = Path(tempfile.mkdtemp(prefix="centinela-"))
        self.addCleanup(shutil.rmtree, self.directorio, ignore_errors=True)

    def escribir(
        self,
        nodos=NODOS_MINIMOS,
        conexiones=CONEXIONES_MINIMAS,
        bom: bool = False,
    ) -> Path:
        _escribir_csv(self.directorio / "nodos.csv", CABECERA_NODOS, nodos, bom=bom)
        _escribir_csv(
            self.directorio / "conexiones.csv",
            CABECERA_CONEXIONES,
            conexiones,
            bom=bom,
        )
        return self.directorio


class PruebasGrafoCSV(CasoGrafo):
    """Lectura segura de ``nodos.csv`` + ``conexiones.csv`` y validación de arranque."""

    def test_grafo_dirigido_solo_con_arcos_disponibles(self) -> None:
        self.escribir(
            conexiones=[
                ("C1", "A1", "A2", 100.0, 1.5, True),
                ("C2", "A2", "A3", 100.0, 2.5, False),
                ("C3", "A1", "A3", 200.0, 3.0, False),
            ]
        )
        grafo = cargar_grafo(self.directorio)

        self.assertEqual(
            [arco.nodo_destino for arco in grafo.vecinos("A1")], ["A2"]
        )
        self.assertEqual(grafo.vecinos("A1")[0].tiempo_min, 1.5)
        self.assertEqual(grafo.vecinos("A2"), ())
        self.assertEqual(grafo.vecinos("A3"), ())
        busqueda = buscar_ruta(grafo, "A1", "A3")
        self.assertIsNone(busqueda.ruta)
        self.assertEqual(busqueda.aviso, AVISO_SIN_RUTA_INTERNA)
        self.assertEqual(busqueda.motivo, "SIN_CAMINO")

    def test_minutos_por_metro_es_el_minimo_de_los_arcos_activos(self) -> None:
        self.escribir(
            conexiones=[
                ("C1", "A1", "A2", 100.0, 2.0, True),
                ("C2", "A2", "A3", 200.0, 2.5, True),
                ("C3", "A1", "A3", 0.0, 1.0, True),
                ("C4", "A3", "A1", 500.0, 90.0, False),
            ]
        )
        grafo = cargar_grafo(self.directorio)

        # Se ignora distancia_m = 0 y los arcos no disponibles: 2.5 / 200.
        self.assertAlmostEqual(grafo.minutos_por_metro_min, 0.0125, places=12)

    def test_csv_con_bom_se_lee_sin_alterar_identificadores(self) -> None:
        self.escribir(bom=True)
        grafo = cargar_grafo(self.directorio)

        self.assertIn("A1", grafo.nodos)
        self.assertEqual(grafo.vecinos("A1")[0].nodo_destino, "A2")

    def test_validacion_de_arranque_falla_explicitamente(self) -> None:
        arco_base = ("C1", "A1", "A2", 100.0, 1.0, True)
        casos = {
            "aeropuertos_distintos": (("C1", "A1", "A2", 100.0, 1.0, True), ("C2", "A2", "B1", 100.0, 1.0, True)),
            "tiempo_cero": (arco_base, ("C2", "A2", "A3", 100.0, 0.0, True)),
            "tiempo_negativo": (arco_base, ("C2", "A2", "A3", 100.0, -1.0, True)),
            "tiempo_no_numerico": (arco_base, ("C2", "A2", "A3", 100.0, "rápido", True)),
            "tiempo_infinito": (arco_base, ("C2", "A2", "A3", 100.0, "inf", True)),
            "distancia_negativa": (arco_base, ("C2", "A2", "A3", -1.0, 1.0, True)),
            "nodo_inexistente": (arco_base, ("C2", "A2", "A9", 100.0, 1.0, True)),
            "autolazo": (arco_base, ("C2", "A2", "A2", 100.0, 1.0, True)),
            "par_duplicado": (arco_base, ("C2", "A1", "A2", 90.0, 0.9, True)),
            "conexion_duplicada": (arco_base, ("C1", "A2", "A3", 90.0, 0.9, True)),
            "disponible_invalido": (arco_base, ("C2", "A2", "A3", 90.0, 0.9, "quizás")),
            "campo_faltante": (arco_base, ("C2", "A2", "A3", 90.0, 0.9)),
        }
        for nombre, conexiones in casos.items():
            with self.subTest(caso=nombre):
                self.escribir(conexiones=conexiones)
                with self.assertRaises(ErrorDatosGrafo) as contexto:
                    cargar_grafo(self.directorio)
                mensaje = str(contexto.exception)
                self.assertIn("conexiones.csv", mensaje)
                self.assertIn("fila 3", mensaje)

    def test_validacion_de_nodos_falla_explicitamente(self) -> None:
        casos = {
            "nodo_duplicado": NODOS_MINIMOS + [("A2", "SCL", "Otra zona", 10, 10)],
            "aeropuerto_vacio": [("A1", "", "Zona A", 0, 0)] + NODOS_MINIMOS[1:],
            "coordenada_no_numerica": [("A1", "SCL", "Zona A", "x", 0)] + NODOS_MINIMOS[1:],
        }
        for nombre, nodos in casos.items():
            with self.subTest(caso=nombre):
                self.escribir(nodos=nodos)
                with self.assertRaises(ErrorDatosGrafo) as contexto:
                    cargar_grafo(self.directorio)
                self.assertIn("nodos.csv", str(contexto.exception))

    def test_encabezado_inesperado_falla_y_no_adivina_columnas(self) -> None:
        self.escribir()
        (self.directorio / "conexiones.csv").write_text(
            "conexion_id,origen,destino,distancia_m,tiempo_min,disponible\n"
            "C1,A1,A2,100.0,1.0,True\n",
            encoding="utf-8",
        )
        with self.assertRaises(ErrorDatosGrafo) as contexto:
            cargar_grafo(self.directorio)
        self.assertIn("conexiones.csv", str(contexto.exception))

    def test_csv_ausente_falla_explicitamente(self) -> None:
        self.escribir()
        (self.directorio / "conexiones.csv").unlink()
        with self.assertRaises(ErrorDatosGrafo) as contexto:
            cargar_grafo(self.directorio)
        self.assertIn("conexiones.csv", str(contexto.exception))


class PruebasParidadAEstrella(unittest.TestCase):
    """Filas de paridad de AGENT.md §6.1 sobre los CSV del repositorio."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = cargar_grafo(DATOS)

    def test_rutas_y_costos_documentados(self) -> None:
        for (origen, destino), (minutos, nodos) in PARIDAD.items():
            with self.subTest(ruta=f"{origen}->{destino}"):
                busqueda = buscar_ruta(self.grafo, origen, destino)
                self.assertIsNotNone(busqueda.ruta)
                self.assertIsNone(busqueda.aviso)
                ruta = busqueda.ruta
                self.assertEqual(ruta.algoritmo, "A*")
                self.assertEqual(ruta.minutos, minutos)
                self.assertEqual([paso.nodo_id for paso in ruta.pasos], nodos)
                self.assertEqual(ruta.como_dict()["minutos"], minutos)

    def test_cruce_de_aeropuerto_no_tiene_ruta_interna(self) -> None:
        busqueda = buscar_ruta(self.grafo, "SCL02", "LIM06")

        self.assertIsNone(busqueda.ruta)
        self.assertEqual(busqueda.aviso, AVISO_SIN_RUTA_INTERNA)
        self.assertEqual(busqueda.motivo, "AEROPUERTOS_DISTINTOS")
        self.assertEqual(busqueda.expandidos, ())

    def test_pasos_llevan_nombre_de_zona(self) -> None:
        ruta = buscar_ruta(self.grafo, "LIM03", "LIM06").ruta

        self.assertEqual(
            [(paso.nodo_id, paso.nombre_zona) for paso in ruta.pasos],
            [
                ("LIM03", "Clasificación llegada"),
                ("LIM04", "Inspección secundaria"),
                ("LIM06", "Faja de entrega"),
            ],
        )

    def test_salida_json_con_tres_decimales(self) -> None:
        ruta = buscar_ruta(self.grafo, "LIM01", "LIM06").ruta

        self.assertEqual(
            ruta.como_dict(),
            {
                "algoritmo": "A*",
                "minutos": 8.62,
                "pasos": [
                    {"nodo_id": "LIM01", "nombre_zona": "Zona de descarga"},
                    {"nodo_id": "LIM02", "nombre_zona": "Acceso rampa"},
                    {"nodo_id": "LIM03", "nombre_zona": "Clasificación llegada"},
                    {"nodo_id": "LIM04", "nombre_zona": "Inspección secundaria"},
                    {"nodo_id": "LIM06", "nombre_zona": "Faja de entrega"},
                ],
            },
        )
        self.assertIsInstance(ruta.como_dict()["minutos"], float)

    def test_origen_igual_destino(self) -> None:
        busqueda = buscar_ruta(self.grafo, "SCL04", "SCL04")

        self.assertEqual(busqueda.ruta.minutos, 0.0)
        self.assertEqual([p.nodo_id for p in busqueda.ruta.pasos], ["SCL04"])
        self.assertIsNone(busqueda.aviso)

    def test_nodo_desconocido_falla_explicitamente(self) -> None:
        with self.assertRaises(NodoDesconocido) as contexto:
            buscar_ruta(self.grafo, "SCL02", "SCL99")
        self.assertIn("SCL99", str(contexto.exception))

    def test_datos_del_repositorio(self) -> None:
        self.assertEqual(len(self.grafo.nodos), 14)
        activos = sum(len(self.grafo.vecinos(n)) for n in self.grafo.nodos)
        self.assertEqual(activos, 32)
        self.assertAlmostEqual(
            self.grafo.minutos_por_metro_min, 4.155 / 219.32, places=12
        )


class PruebasHeuristica(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = cargar_grafo(DATOS)

    def test_heuristica_cero_en_el_objetivo(self) -> None:
        estimacion = heuristica(self.grafo, "SCL06")

        self.assertEqual(estimacion["SCL06"], 0.0)
        self.assertTrue(all(valor >= 0 for valor in estimacion.values()))
        self.assertAlmostEqual(
            estimacion["SCL02"],
            self.grafo.minutos_por_metro_min
            * math.dist(
                (self.grafo.nodos["SCL02"].x_m, self.grafo.nodos["SCL02"].y_m),
                (self.grafo.nodos["SCL06"].x_m, self.grafo.nodos["SCL06"].y_m),
            ),
            places=12,
        )

    def test_heuristica_consistente_por_desigualdad_triangular(self) -> None:
        for objetivo in ("SCL06", "LIM06"):
            with self.subTest(objetivo=objetivo):
                estimacion = heuristica(self.grafo, objetivo)
                for origen in self.grafo.nodos:
                    for arco in self.grafo.vecinos(origen):
                        self.assertLessEqual(
                            estimacion[origen],
                            arco.tiempo_min + estimacion[arco.nodo_destino] + 1e-9,
                            f"{origen}->{arco.nodo_destino} hacia {objetivo}",
                        )


class PruebasOptimalidadContraDijkstra(unittest.TestCase):
    """Diferencial: A* debe empatar en costo con el Dijkstra de referencia."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = cargar_grafo(DATOS)
        cls.referencia = referencia.cargar_grafo(DATOS)
        cls.aeropuertos = {
            nodo_id: nodo.aeropuerto for nodo_id, nodo in cls.grafo.nodos.items()
        }

    def test_mismos_costos_que_dijkstra_en_todos_los_pares(self) -> None:
        for aeropuerto in ("SCL", "LIM"):
            nodos = sorted(
                n for n, a in self.aeropuertos.items() if a == aeropuerto
            )
            for origen in nodos:
                for destino in nodos:
                    with self.subTest(ruta=f"{origen}->{destino}"):
                        busqueda = buscar_ruta(self.grafo, origen, destino)
                        _, costo, _ = referencia.dijkstra(
                            self.referencia, origen, destino
                        )
                        self.assertIsNotNone(busqueda.ruta)
                        self.assertAlmostEqual(busqueda.ruta.minutos, costo, places=3)
                        if origen == destino:
                            self.assertEqual(busqueda.ruta.minutos, 0.0)

    def test_todos_los_cruces_entre_aeropuertos_quedan_sin_ruta(self) -> None:
        scl = sorted(n for n, a in self.aeropuertos.items() if a == "SCL")
        lim = sorted(n for n, a in self.aeropuertos.items() if a == "LIM")
        for origen in scl:
            for destino in lim:
                with self.subTest(ruta=f"{origen}->{destino}"):
                    busqueda = buscar_ruta(self.grafo, origen, destino)
                    self.assertIsNone(busqueda.ruta)
                    self.assertEqual(busqueda.aviso, AVISO_SIN_RUTA_INTERNA)

    def test_a_estrella_no_expande_mas_nodos_que_dijkstra(self) -> None:
        for origen in sorted(self.aeropuertos):
            for destino in sorted(self.aeropuertos):
                if self.aeropuertos[origen] != self.aeropuertos[destino]:
                    continue
                with self.subTest(ruta=f"{origen}->{destino}"):
                    _, _, expandidos = referencia.dijkstra(
                        self.referencia, origen, destino
                    )
                    busqueda = buscar_ruta(self.grafo, origen, destino)
                    self.assertLessEqual(
                        len(busqueda.expandidos), len(expandidos)
                    )

    def test_a_estrella_expande_menos_en_la_ruta_documentada(self) -> None:
        _, _, expandidos = referencia.dijkstra(self.referencia, "SCL02", "SCL06")
        busqueda = buscar_ruta(self.grafo, "SCL02", "SCL06")

        self.assertLess(len(busqueda.expandidos), len(expandidos))


class PruebasDeterminismo(CasoGrafo):
    """Misma ruta en cada ejecución, sin depender del orden de las filas."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = cargar_grafo(DATOS)

    def test_repeticion_devuelve_la_misma_ruta(self) -> None:
        primera = buscar_ruta(self.grafo, "SCL02", "SCL06")
        segunda = buscar_ruta(self.grafo, "SCL02", "SCL06")

        self.assertEqual(primera.ruta.como_dict(), segunda.ruta.como_dict())
        self.assertEqual(primera.expandidos, segunda.expandidos)

    def test_orden_de_filas_del_csv_no_altera_la_ruta(self) -> None:
        filas = self._leer_filas(DATOS / "conexiones.csv")
        nodos = self._leer_filas(DATOS / "nodos.csv")
        self.escribir(
            nodos=[tuple(fila) for fila in nodos[1:]],
            conexiones=[tuple(fila) for fila in reversed(filas[1:])],
        )
        grafo_invertido = cargar_grafo(self.directorio)

        for origen in sorted(self.grafo.nodos):
            for destino in sorted(self.grafo.nodos):
                if (
                    self.grafo.nodos[origen].aeropuerto
                    != self.grafo.nodos[destino].aeropuerto
                ):
                    continue
                with self.subTest(ruta=f"{origen}->{destino}"):
                    self.assertEqual(
                        buscar_ruta(self.grafo, origen, destino).ruta.como_dict(),
                        buscar_ruta(grafo_invertido, origen, destino).ruta.como_dict(),
                    )

    def test_cargar_el_grafo_no_altera_los_csv_de_solo_lectura(self) -> None:
        antes = {
            nombre: hashlib.sha256((DATOS / nombre).read_bytes()).hexdigest()
            for nombre in ("nodos.csv", "conexiones.csv")
        }

        cargar_grafo(DATOS)

        despues = {
            nombre: hashlib.sha256((DATOS / nombre).read_bytes()).hexdigest()
            for nombre in ("nodos.csv", "conexiones.csv")
        }
        self.assertEqual(antes, despues)

    @staticmethod
    def _leer_filas(ruta: Path) -> list[list[str]]:
        with ruta.open(encoding="utf-8-sig", newline="") as archivo:
            return list(csv.reader(archivo))


if __name__ == "__main__":
    unittest.main()
