#!/usr/bin/env python3
"""Pruebas de comportamiento del cierre temporal de tramos (T21 · S6.1).

Cubren las reglas verificables de la unidad:

- el servicio es **puro**: recibe el grafo ya cargado por el Centinela y un
  conjunto de arcos cerrados ``(nodo_origen, nodo_destino)`` o un nodo cerrado,
  y **no** lee base de datos, disco ni reloj;
- con el cierre aplicado se **recalcula** la ruta reutilizando el A* del
  Centinela (heurística, desempate y validación incluidos) y se informa
  ``ruta_antes``, ``ruta_despues``, ``delta_minutos``, ``alternativas_probadas``
  y una explicación segura cuando no queda ruta;
- el experimento documentado del cuaderno de búsqueda (cerrar el tramo
  ``LIM03 ↔ LIM04`` en Lima) se reproduce con los números de los CSV
  commiteados: ``8.62`` → ``8.769`` min (``+0.149``);
- cerrar un arco de la ruta vigente obliga a un desvío; cerrar todos los arcos
  de un nodo lo aísla (sin ruta, ``SIN_RUTA_INTERNA``);
- se rechaza cerrar un arco que no existe —incluido uno ``disponible = false``—,
  un cierre que cruza aeropuertos y una petición ambigua que cerraría los dos
  sentidos sin nombrarlos;
- sin cierre, el resultado es **idéntico** al del Centinela (contraste
  diferencial) y la ruta vigente no se altera después del what-if.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/cierre -v
"""

from __future__ import annotations

import csv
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

from app.servicios.centinela import (  # noqa: E402
    AVISO_SIN_RUTA_INTERNA,
    MOTIVO_AEROPUERTOS_DISTINTOS,
    MOTIVO_SIN_CAMINO,
    NodoDesconocido,
    buscar_ruta,
    cargar_grafo,
)
from app.servicios.cierre import (  # noqa: E402
    AristaDesconocida,
    CierreAmbiguo,
    CierreEntreAeropuertos,
    CierreInvalido,
    EvaluacionCierre,
    aristas_de_nodo,
    evaluar_cierre,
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

# Filas de paridad documentadas en AGENT.md §6.1, fijadas aquí como contraste
# diferencial del what-if contra el Centinela.
PARIDAD = {
    ("SCL02", "SCL06"): (6.526, ("SCL02", "SCL03", "SCL05", "SCL06")),
    ("LIM03", "LIM06"): (4.286, ("LIM03", "LIM04", "LIM06")),
    ("LIM01", "LIM06"): (8.62, ("LIM01", "LIM02", "LIM03", "LIM04", "LIM06")),
}

# Arcos incidentes de LIM06 en los CSV commiteados (C025…C030): cerrarlos todos
# aísla la faja de entrega, la comprobación «Sin ruta» del cuaderno.
INCIDENTES_LIM06 = (
    ("LIM04", "LIM06"),
    ("LIM05", "LIM06"),
    ("LIM06", "LIM04"),
    ("LIM06", "LIM05"),
    ("LIM06", "LIM07"),
    ("LIM07", "LIM06"),
)

NODOS_JUGUETE = [
    ("A1", "SCL", "Zona A", 0, 0),
    ("A2", "SCL", "Zona B", 100, 0),
    ("A3", "SCL", "Zona C", 200, 0),
    ("A4", "SCL", "Zona D", 100, 100),
    ("B1", "LIM", "Zona X", 0, 0),
]

CONEXIONES_JUGUETE = [
    ("C1", "A1", "A2", 100.0, 1.0, True),
    ("C2", "A2", "A1", 100.0, 1.0, True),
    ("C3", "A2", "A3", 100.0, 1.0, True),
    ("C4", "A3", "A2", 100.0, 1.0, True),
    ("C5", "A1", "A4", 100.0, 5.0, True),
    ("C6", "A4", "A3", 100.0, 5.0, True),
    # Arco declarado pero no disponible: no forma parte del grafo activo.
    ("C7", "A2", "A4", 100.0, 0.5, False),
]


def _escribir_csv(ruta: Path, cabecera, filas) -> None:
    with ruta.open("w", encoding="utf-8", newline="") as archivo:
        escritor = csv.writer(archivo, lineterminator="\n")
        escritor.writerow(cabecera)
        escritor.writerows(filas)


class BaseGrafo(unittest.TestCase):
    """Carga el grafo commiteado una vez por clase; nunca lo modifica."""

    grafo = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = cargar_grafo(DATOS)

    def evaluar(self, origen, destino, **cierre) -> EvaluacionCierre:
        return evaluar_cierre(self.grafo, origen, destino, **cierre)


class PruebasExperimentoDelCuaderno(BaseGrafo):
    """Paso 6 del cuaderno: cerrar el tramo Lima ``LIM03 ↔ LIM04``."""

    def test_cierre_del_tramo_lima_desvia_la_ruta_con_los_numeros_commiteados(self) -> None:
        evaluacion = self.evaluar(
            "LIM01",
            "LIM06",
            aristas_cerradas=[("LIM03", "LIM04"), ("LIM04", "LIM03")],
        )

        self.assertEqual(evaluacion.ruta_antes.minutos, 8.62)
        self.assertEqual(
            evaluacion.ruta_antes.nodos,
            ("LIM01", "LIM02", "LIM03", "LIM04", "LIM06"),
        )
        self.assertEqual(evaluacion.ruta_despues.minutos, 8.769)
        self.assertEqual(
            evaluacion.ruta_despues.nodos,
            ("LIM01", "LIM02", "LIM03", "LIM05", "LIM06"),
        )
        self.assertEqual(evaluacion.delta_minutos, 0.149)
        # A* recorrió 5 nodos y examinó la salida de cada uno de ellos.
        self.assertEqual(evaluacion.alternativas_probadas, 11)
        self.assertEqual(
            evaluacion.aristas_cerradas,
            (("LIM03", "LIM04"), ("LIM04", "LIM03")),
        )
        self.assertEqual(evaluacion.nodos_cerrados, ())
        self.assertIsNone(evaluacion.aviso)
        self.assertIsNone(evaluacion.motivo)
        self.assertIn("8.620", evaluacion.explicacion)
        self.assertIn("8.769", evaluacion.explicacion)
        self.assertIn("+0.149", evaluacion.explicacion)

    def test_el_desvio_no_necesita_cerrar_el_sentido_contrario(self) -> None:
        """Cerrar solo el sentido que usa la ruta produce el mismo desvío."""

        ambos = self.evaluar(
            "LIM01",
            "LIM06",
            aristas_cerradas=[("LIM03", "LIM04"), ("LIM04", "LIM03")],
        )
        uno = self.evaluar("LIM01", "LIM06", aristas_cerradas=[("LIM03", "LIM04")])

        self.assertEqual(uno.ruta_despues, ambos.ruta_despues)
        self.assertEqual(uno.delta_minutos, ambos.delta_minutos)
        self.assertEqual(uno.aristas_cerradas, (("LIM03", "LIM04"),))

    def test_cerrar_todos_los_arcos_de_lim06_lo_aisla(self) -> None:
        """Aislar la faja de entrega deja el what-if sin ruta, nunca «perdido»."""

        evaluacion = self.evaluar(
            "LIM01", "LIM06", aristas_cerradas=INCIDENTES_LIM06
        )

        self.assertEqual(evaluacion.ruta_antes.minutos, 8.62)
        self.assertIsNone(evaluacion.ruta_despues)
        self.assertIsNone(evaluacion.delta_minutos)
        self.assertEqual(evaluacion.aviso, AVISO_SIN_RUTA_INTERNA)
        self.assertEqual(evaluacion.motivo, MOTIVO_SIN_CAMINO)
        self.assertEqual(evaluacion.alternativas_probadas, 10)
        self.assertIn("SIN_RUTA_INTERNA", evaluacion.explicacion)
        self.assertIn("Faja de entrega", evaluacion.explicacion)
        self.assertIn("no hay ruta", evaluacion.explicacion)
        for prohibida in ("perdida", "perdido", "extraviad"):
            self.assertNotIn(prohibida, evaluacion.explicacion.lower())

    def test_cerrar_el_nodo_equivale_a_cerrar_sus_arcos_incidentes(self) -> None:
        por_nodo = self.evaluar("LIM01", "LIM06", nodos_cerrados=["LIM06"])
        por_arcos = self.evaluar(
            "LIM01", "LIM06", aristas_cerradas=INCIDENTES_LIM06
        )

        self.assertEqual(tuple(aristas_de_nodo(self.grafo, "LIM06")), INCIDENTES_LIM06)
        self.assertEqual(por_nodo.nodos_cerrados, ("LIM06",))
        self.assertEqual(por_nodo.aristas_cerradas, por_arcos.aristas_cerradas)
        self.assertIsNone(por_nodo.ruta_despues)
        self.assertEqual(por_nodo.aviso, por_arcos.aviso)
        self.assertEqual(por_nodo.motivo, por_arcos.motivo)
        self.assertEqual(por_nodo.alternativas_probadas, por_arcos.alternativas_probadas)


class PruebasDesvioForzado(BaseGrafo):
    """Cerrar un arco de la ruta vigente obliga a un desvío medible."""

    def test_cerrar_un_arco_de_la_ruta_actual_obliga_a_desviarse(self) -> None:
        evaluacion = self.evaluar("LIM03", "LIM06", aristas_cerradas=[("LIM03", "LIM04")])

        self.assertEqual(evaluacion.ruta_antes.minutos, 4.286)
        self.assertEqual(evaluacion.ruta_despues.minutos, 4.435)
        self.assertEqual(evaluacion.ruta_despues.nodos, ("LIM03", "LIM05", "LIM06"))
        self.assertEqual(evaluacion.delta_minutos, 0.149)
        self.assertEqual(evaluacion.alternativas_probadas, 7)
        self.assertNotIn(
            ("LIM03", "LIM04"),
            tuple(
                (a, b)
                for a, b in zip(
                    evaluacion.ruta_despues.nodos, evaluacion.ruta_despues.nodos[1:]
                )
            ),
        )

    def test_cierre_en_santiago_encarece_la_ruta_sin_cambiar_de_aeropuerto(self) -> None:
        evaluacion = self.evaluar(
            "SCL02",
            "SCL06",
            aristas_cerradas=[("SCL05", "SCL06"), ("SCL06", "SCL05")],
        )

        self.assertEqual(evaluacion.ruta_antes.minutos, 6.526)
        self.assertEqual(evaluacion.ruta_despues.minutos, 7.909)
        self.assertEqual(
            evaluacion.ruta_despues.nodos, ("SCL02", "SCL04", "SCL07", "SCL06")
        )
        self.assertEqual(evaluacion.delta_minutos, 1.383)
        self.assertEqual(evaluacion.alternativas_probadas, 13)

    def test_cerrar_el_sentido_contrario_no_cambia_la_ruta(self) -> None:
        """Los cierres son dirigidos: cerrar ``A3 → A2`` no afecta a ``A1 → A3``."""

        evaluacion = self.evaluar("LIM03", "LIM06", aristas_cerradas=[("LIM04", "LIM03")])

        self.assertEqual(evaluacion.ruta_despues, evaluacion.ruta_antes)
        self.assertEqual(evaluacion.delta_minutos, 0.0)


class PruebasSinCierre(BaseGrafo):
    """Sin cierre el what-if es un contraste diferencial del Centinela."""

    def test_sin_cierre_reproduce_las_cuatro_filas_de_paridad(self) -> None:
        for (origen, destino), (minutos, nodos) in PARIDAD.items():
            with self.subTest(par=f"{origen}->{destino}"):
                evaluacion = evaluar_cierre(self.grafo, origen, destino)
                centinela = buscar_ruta(self.grafo, origen, destino)

                self.assertEqual(evaluacion.ruta_antes, centinela.ruta)
                self.assertEqual(evaluacion.ruta_despues, centinela.ruta)
                self.assertEqual(evaluacion.ruta_despues.minutos, minutos)
                self.assertEqual(evaluacion.ruta_despues.nodos, nodos)
                self.assertEqual(evaluacion.delta_minutos, 0.0)
                self.assertEqual(evaluacion.aristas_cerradas, ())
                self.assertEqual(evaluacion.nodos_cerrados, ())
                self.assertIsNone(evaluacion.aviso)
                self.assertIsNone(evaluacion.motivo)
                self.assertTrue(evaluacion.explicacion.startswith("Sin cierre"))
                self.assertIn(f"{minutos:.3f}", evaluacion.explicacion)

    def test_alternativas_probadas_coincide_con_las_expansiones_del_centinela(self) -> None:
        evaluacion = evaluar_cierre(self.grafo, "SCL02", "SCL06")
        expandidos = buscar_ruta(self.grafo, "SCL02", "SCL06").expandidos

        self.assertEqual(
            evaluacion.alternativas_probadas,
            sum(len(self.grafo.vecinos(nodo)) for nodo in expandidos),
        )

    def test_par_de_aeropuertos_distintos_no_tiene_ruta_y_lo_explica(self) -> None:
        evaluacion = self.evaluar("SCL02", "LIM06")

        self.assertIsNone(evaluacion.ruta_antes)
        self.assertIsNone(evaluacion.ruta_despues)
        self.assertIsNone(evaluacion.delta_minutos)
        self.assertEqual(evaluacion.aviso, AVISO_SIN_RUTA_INTERNA)
        self.assertEqual(evaluacion.motivo, MOTIVO_AEROPUERTOS_DISTINTOS)
        self.assertEqual(evaluacion.alternativas_probadas, 0)
        self.assertIn("SIN_RUTA_INTERNA", evaluacion.explicacion)


class PruebasRechazos(BaseGrafo):
    """Peticiones que el what-if rechaza en lugar de adivinar."""

    def test_cerrar_un_arco_que_no_existe_se_rechaza(self) -> None:
        with self.assertRaises(AristaDesconocida) as contexto:
            self.evaluar("SCL02", "SCL06", aristas_cerradas=[("SCL01", "SCL06")])

        self.assertIn("SCL01", str(contexto.exception))
        self.assertIn("SCL06", str(contexto.exception))

    def test_cerrar_un_arco_no_disponible_se_rechaza(self) -> None:
        directorio = Path(tempfile.mkdtemp(prefix="cierre-"))
        self.addCleanup(shutil.rmtree, directorio, ignore_errors=True)
        _escribir_csv(directorio / "nodos.csv", CABECERA_NODOS, NODOS_JUGUETE)
        _escribir_csv(
            directorio / "conexiones.csv", CABECERA_CONEXIONES, CONEXIONES_JUGUETE
        )
        grafo = cargar_grafo(directorio)

        with self.assertRaises(AristaDesconocida):
            evaluar_cierre(grafo, "A1", "A3", aristas_cerradas=[("A2", "A4")])
        with self.assertRaises(AristaDesconocida):
            evaluar_cierre(grafo, "A1", "A3", aristas_cerradas=[("A4", "A2")])

    def test_el_cierre_que_cruza_aeropuertos_se_rechaza(self) -> None:
        with self.assertRaises(CierreEntreAeropuertos) as contexto:
            self.evaluar("SCL02", "SCL06", aristas_cerradas=[("SCL05", "LIM03")])

        self.assertIn("SCL05", str(contexto.exception))
        self.assertIn("LIM03", str(contexto.exception))

    def test_un_par_sin_sentido_es_ambiguo_y_se_rechaza(self) -> None:
        with self.assertRaises(CierreAmbiguo) as contexto:
            self.evaluar("LIM01", "LIM06", aristas_cerradas=[{"LIM03", "LIM04"}])

        mensaje = str(contexto.exception)
        self.assertIn("sentido", mensaje)
        self.assertIn("LIM03", mensaje)
        self.assertIn("LIM04", mensaje)

    def test_un_par_con_un_nodo_inexistente_se_rechaza(self) -> None:
        with self.assertRaises(NodoDesconocido):
            self.evaluar("SCL02", "SCL06", aristas_cerradas=[("SCL02", "SCL99")])

    def test_cerrar_un_nodo_inexistente_se_rechaza(self) -> None:
        with self.assertRaises(NodoDesconocido):
            self.evaluar("SCL02", "SCL06", nodos_cerrados=["LIM99"])

    def test_un_par_mal_formado_se_rechaza(self) -> None:
        for invalido in ([("SCL02", "SCL06", "SCL01")], [("SCL02",)], ["SCL02"]):
            with self.subTest(invalido=invalido):
                with self.assertRaises(CierreInvalido):
                    self.evaluar("SCL02", "SCL06", aristas_cerradas=invalido)

    def test_un_cierre_rechazado_no_altera_la_ruta_vigente(self) -> None:
        antes = buscar_ruta(self.grafo, "SCL02", "SCL06")
        with self.assertRaises(CierreEntreAeropuertos):
            self.evaluar("SCL02", "SCL06", aristas_cerradas=[("SCL05", "LIM03")])

        self.assertEqual(buscar_ruta(self.grafo, "SCL02", "SCL06"), antes)


class PruebasGrafoDeJuguete(unittest.TestCase):
    """Casos controlados sobre un grafo temporal, fuera del repositorio."""

    def setUp(self) -> None:
        self.directorio = Path(tempfile.mkdtemp(prefix="cierre-"))
        self.addCleanup(shutil.rmtree, self.directorio, ignore_errors=True)
        _escribir_csv(
            self.directorio / "nodos.csv", CABECERA_NODOS, NODOS_JUGUETE
        )
        _escribir_csv(
            self.directorio / "conexiones.csv",
            CABECERA_CONEXIONES,
            CONEXIONES_JUGUETE,
        )
        self.grafo = cargar_grafo(self.directorio)

    def test_el_desvio_usa_la_alternativa_activa(self) -> None:
        evaluacion = evaluar_cierre(
            self.grafo, "A1", "A3", aristas_cerradas=[("A2", "A3")]
        )

        self.assertEqual(evaluacion.ruta_antes.minutos, 2.0)
        self.assertEqual(evaluacion.ruta_despues.minutos, 10.0)
        self.assertEqual(evaluacion.ruta_despues.nodos, ("A1", "A4", "A3"))
        self.assertEqual(evaluacion.delta_minutos, 8.0)

    def test_sin_alternativa_el_resultado_es_sin_ruta(self) -> None:
        evaluacion = evaluar_cierre(
            self.grafo,
            "A1",
            "A3",
            aristas_cerradas=[("A2", "A3"), ("A1", "A4")],
        )

        self.assertIsNone(evaluacion.ruta_despues)
        self.assertIsNone(evaluacion.delta_minutos)
        self.assertEqual(evaluacion.aviso, AVISO_SIN_RUTA_INTERNA)
        self.assertEqual(evaluacion.motivo, MOTIVO_SIN_CAMINO)
        self.assertIn("Zona C", evaluacion.explicacion)

    def test_cerrar_un_nodo_lo_aisla_de_entrada_y_salida(self) -> None:
        evaluacion = evaluar_cierre(self.grafo, "A1", "A3", nodos_cerrados=["A2"])

        self.assertEqual(
            evaluacion.aristas_cerradas,
            (("A1", "A2"), ("A2", "A1"), ("A2", "A3"), ("A3", "A2")),
        )
        self.assertEqual(evaluacion.ruta_despues.nodos, ("A1", "A4", "A3"))

    def test_cerrar_todos_los_accesos_del_origen_lo_aisla(self) -> None:
        evaluacion = evaluar_cierre(
            self.grafo, "A1", "A3", nodos_cerrados=["A1"]
        )

        self.assertIsNone(evaluacion.ruta_despues)
        self.assertEqual(evaluacion.motivo, MOTIVO_SIN_CAMINO)
        self.assertIn("Zona A", evaluacion.explicacion)

    def test_una_peticion_repetida_es_idempotente(self) -> None:
        unica = evaluar_cierre(
            self.grafo, "A1", "A3", aristas_cerradas=[("A2", "A3")]
        )
        repetida = evaluar_cierre(
            self.grafo, "A1", "A3", aristas_cerradas=[("A2", "A3"), ("A2", "A3")]
        )

        self.assertEqual(repetida, unica)
        self.assertEqual(repetida.aristas_cerradas, (("A2", "A3"),))
        self.assertEqual(repetida.explicacion, unica.explicacion)

    def test_el_what_if_no_altera_el_grafo_del_centinela(self) -> None:
        antes = buscar_ruta(self.grafo, "A1", "A3")
        evaluar_cierre(self.grafo, "A1", "A3", nodos_cerrados=["A2"])
        despues = buscar_ruta(self.grafo, "A1", "A3")

        self.assertEqual(despues, antes)
        self.assertEqual(despues.ruta.minutos, 2.0)

    def test_la_evaluacion_se_serializa_con_las_claves_del_contrato(self) -> None:
        evaluacion = evaluar_cierre(
            self.grafo, "A1", "A3", aristas_cerradas=[("A2", "A3")]
        )

        datos = evaluacion.como_dict()

        self.assertEqual(
            tuple(datos),
            (
                "origen",
                "destino",
                "ruta_antes",
                "ruta_despues",
                "delta_minutos",
                "alternativas_probadas",
                "aristas_cerradas",
                "nodos_cerrados",
                "aviso",
                "motivo",
                "explicacion",
            ),
        )
        self.assertEqual(datos["ruta_antes"]["minutos"], 2.0)
        self.assertEqual(datos["ruta_despues"]["minutos"], 10.0)
        self.assertEqual(
            datos["aristas_cerradas"],
            [{"nodo_origen": "A2", "nodo_destino": "A3"}],
        )
        self.assertIsInstance(evaluacion, EvaluacionCierre)


class PruebasPreservacion(BaseGrafo):
    """El comportamiento previo del Centinela sigue intacto tras el what-if."""

    def test_las_cuatro_filas_de_paridad_siguen_vigentes_despues_de_un_cierre(self) -> None:
        self.evaluar("LIM01", "LIM06", nodos_cerrados=["LIM06"])

        for (origen, destino), (minutos, nodos) in PARIDAD.items():
            with self.subTest(par=f"{origen}->{destino}"):
                ruta = buscar_ruta(self.grafo, origen, destino).ruta
                self.assertEqual(ruta.minutos, minutos)
                self.assertEqual(ruta.nodos, nodos)
        self.assertIsNone(buscar_ruta(self.grafo, "SCL02", "LIM06").ruta)
        self.assertEqual(
            buscar_ruta(self.grafo, "SCL02", "LIM06").aviso, AVISO_SIN_RUTA_INTERNA
        )


if __name__ == "__main__":
    unittest.main()
