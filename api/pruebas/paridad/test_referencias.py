#!/usr/bin/env python3
"""Referencias históricas y proyección esperada del API (T09 · S6).

Fija, con una **recomputación independiente** desde los CSV allowlisteados
(``datasets/base``, ``datasets/busqueda``, ``datasets/agentes``), dos capas
separadas que nunca se mezclan:

- ``referencia_historica``: las filas **originales** de los CSV, tal como están
  almacenadas (UTC ``+00:00``), sin recortar al corte ni derivar estado. Es
  evidencia fuente. Conserva, por ejemplo, que ``INC-00251`` está
  ``RESUELTA`` con ``fecha_resolucion_utc`` ``2026-09-10T05:52:00+00:00``.
- ``proyeccion_api``: la respuesta **esperada** con solo los campos del
  contrato de ``AGENT.md`` §9 (``EstadoEquipaje`` y la ``ruta`` de
  ``AlertaDetalle``). El estado de la incidencia se **deriva al corte**: antes
  de ``2026-09-10T05:52:00Z`` la maleta ``BAG-007547`` no es ``RESUELTA`` y su
  resolución posterior no se publica; ``fecha_resolucion_utc`` y
  ``ultimo_nodo_confirmado`` no pertenecen al contrato y no aparecen.

Cubre además la paridad documentada de ``AGENT.md`` §6.1 y §7.3:

- ``SCL02→SCL06`` 6.526 · 4 pasos, ``LIM03→LIM06`` 4.286 · 3 pasos,
  ``LIM01→LIM06`` 8.62 · 5 pasos y ``SCL02→LIM06`` sin ruta por cruce de
  aeropuerto, contrastadas con un Dijkstra de referencia que no importa el
  módulo de producción;
- los 30 casos de ``casos_busqueda.csv`` usan únicamente esos pares (20
  `SCL02→SCL06`, 9 `LIM03→LIM06`, 1 `LIM01→LIM06`) y las 30 alertas replican
  su caso (20 `SCL` / 10 `LIM`);
- ``BAG-000040`` al corte documentado ``2026-07-01T17:36:00Z``: un solo evento
  visible (``EVT-0000226``, ``CHECKIN``, ``SCL01``, ``17:16``), ``historial``
  idéntico e ``incidencia`` nula;
- solo lecturas ``CONFIRMADO`` y solo ``fecha_hora_utc <= corte``, con borde
  inclusivo; sin lecturas al corte no hay afirmación de pérdida (``AGENT.md``
  §2 y §5.1);
- los ejemplos **ilustrativos** de ``AGENT.md`` quedan marcados
  ``EJEMPLO_ILUSTRATIVO`` con ``observado: false`` y sus marcadores se
  verifican ausentes en los ocho CSV.

Este módulo no importa ``app`` ni ningún endpoint: la unidad es solo de
referencias históricas y proyección de contrato.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/paridad -v
"""

from __future__ import annotations

import csv
import functools
import heapq
import json
import unittest
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

RAIZ_REPO = Path(__file__).resolve().parents[3]
DATOS = RAIZ_REPO / "datasets"
FIXTURES = Path(__file__).with_name("fixtures.json")

# Allowlist exacta de la unidad: base, busqueda y agentes.
FUENTES_PERMITIDAS = frozenset({"base", "busqueda", "agentes"})
# Rutas que esta unidad no puede usar como insumo (AGENT.md §1.3 y §2).
MARCAS_EXCLUIDAS = (
    "verdad_simulacion",
    "derivados",
    "notebooks",
    "_con_api_key",
    "mcp.json",
)

CORTE_BAG_000040 = "2026-07-01T17:36:00Z"
CORTE_ALT_00011 = "2026-09-10T04:00:00Z"
# Bordes del ejemplo real BAG-007547: reporte, resolución y sus inmediaciones.
CORTE_ANTES_DEL_REPORTE = "2026-09-10T03:59:59Z"
CORTE_ANTES_DE_LA_RESOLUCION = "2026-09-10T05:51:59Z"
CORTE_EN_LA_RESOLUCION = "2026-09-10T05:52:00Z"
CORTE_DESPUES_DE_LA_RESOLUCION = "2026-09-10T05:52:01Z"

# AGENT.md §6.1 (tabla de paridad) y §7.3: valores fijados por el contrato.
PARIDAD_DOCUMENTADA = (
    ("SCL02", "SCL06", 6.526, ["SCL02", "SCL03", "SCL05", "SCL06"]),
    ("LIM03", "LIM06", 4.286, ["LIM03", "LIM04", "LIM06"]),
    ("LIM01", "LIM06", 8.62, ["LIM01", "LIM02", "LIM03", "LIM04", "LIM06"]),
)
PAR_RUTA = [(origen, destino) for origen, destino, _, _ in PARIDAD_DOCUMENTADA]

# Casos por ruta documentados (AGENT.md §7.3: 30 casos, 20 SCL / 10 LIM).
CASOS_POR_RUTA_ESPERADOS = {
    ("SCL02", "SCL06"): 20,
    ("LIM03", "LIM06"): 9,
    ("LIM01", "LIM06"): 1,
}

# Contrato AGENT.md §9: EstadoEquipaje y sus piezas.
CAMPOS_ESTADO = (
    "equipaje_id",
    "vuelo_id",
    "corte_utc",
    "ultimo_escaneo",
    "historial",
    "incidencia",
)
CAMPOS_INCIDENCIA_CONTRATO = (
    "incidencia_id",
    "tipo_incidencia",
    "estado_incidencia",
    "fecha_reporte_utc",
)
CAMPOS_EVENTO = (
    "evento_id",
    "tipo_evento",
    "nodo_id",
    "aeropuerto",
    "fecha_hora_utc",
    "tecnologia",
)
CAMPOS_RUTA_CONTRATO = ("algoritmo", "minutos", "pasos")
CAMPOS_PASO_CONTRATO = ("nodo_id", "nombre_zona")

# Columnas originales de los CSV (evidencia fuente, no contrato).
CAMPOS_CASO = (
    "caso_id",
    "equipaje_id",
    "vuelo_id",
    "fecha_alerta_utc",
    "aeropuerto",
    "tipo_alerta",
    "ultimo_nodo_confirmado",
    "nodo_objetivo",
    "estado_caso",
)
CAMPOS_ALERTA = (
    "alerta_id",
    "caso_id",
    "equipaje_id",
    "vuelo_id",
    "fecha_alerta_utc",
    "aeropuerto",
    "tipo_alerta",
    "ultimo_nodo_confirmado",
    "nodo_objetivo",
    "prioridad",
    "estado_alerta",
    "origen_alerta",
)
CAMPOS_INCIDENCIA_FUENTE = (
    "incidencia_id",
    "equipaje_id",
    "vuelo_id",
    "fecha_reporte_utc",
    "tipo_incidencia",
    "ultimo_nodo_confirmado",
    "estado_incidencia",
    "fecha_resolucion_utc",
)
CAMPOS_CONSULTA = (
    "consulta_id",
    "equipaje_id",
    "fecha_hora_utc",
    "tipo_consulta",
    "canal",
    "alerta_id",
    "estado_atencion",
    "requiere_humano",
)
# Orden de columnas del CSV original (evidencia fuente, no contrato).
CAMPOS_EVENTO_CSV = (
    "evento_id",
    "equipaje_id",
    "vuelo_id",
    "nodo_id",
    "aeropuerto",
    "tipo_evento",
    "fecha_hora_utc",
    "tecnologia",
    "resultado_lectura",
)


def instante(valor: str) -> datetime:
    """Interpreta un instante ISO-8601 con ``Z`` o ``+00:00`` como UTC."""
    texto = valor.strip()
    if texto.endswith("Z"):
        texto = texto[: -len("Z")] + "+00:00"
    marca = datetime.fromisoformat(texto)
    if marca.tzinfo is None:
        marca = marca.replace(tzinfo=timezone.utc)
    return marca.astimezone(timezone.utc)


def a_z(valor: str) -> str:
    """Normaliza al formato de transporte de AGENT.md §4.2 (``Z``, segundos)."""
    return instante(valor).strftime("%Y-%m-%dT%H:%M:%SZ")


@functools.lru_cache(maxsize=None)
def _leer_csv(relativo: str) -> tuple[dict[str, str], ...]:
    """Lee un CSV allowlisteado (UTF-8 con BOM opcional) y exige la allowlist."""
    ruta = DATOS / relativo
    if ruta.parent.name not in FUENTES_PERMITIDAS:
        raise AssertionError(f"fuente fuera de la allowlist: {relativo}")
    with ruta.open(encoding="utf-8-sig", newline="") as archivo:
        return tuple(csv.DictReader(archivo))


def leer_csv(relativo: str) -> list[dict[str, str]]:
    return list(_leer_csv(relativo))


def grafo_activo() -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    """Grafo dirigido de referencia: solo ``disponible = true`` de ``conexiones.csv``."""
    aeropuertos = {
        fila["nodo_id"]: fila["aeropuerto"] for fila in leer_csv("busqueda/nodos.csv")
    }
    grafo: dict[str, dict[str, float]] = {nodo: {} for nodo in aeropuertos}
    for fila in leer_csv("busqueda/conexiones.csv"):
        if fila["disponible"].strip().lower() != "true":
            continue
        grafo[fila["nodo_origen"]][fila["nodo_destino"]] = float(fila["tiempo_min"])
    return grafo, aeropuertos


def zonas() -> dict[str, str]:
    return {fila["nodo_id"]: fila["nombre_zona"] for fila in leer_csv("busqueda/nodos.csv")}


def dijkstra(origen: str, destino: str) -> tuple[list[str] | None, float | None]:
    """Dijkstra de referencia ``(ruta, minutos)``; ``(None, None)`` si no hay camino."""
    grafo, aeropuertos = grafo_activo()
    if aeropuertos[origen] != aeropuertos[destino]:
        return None, None
    contador = count()
    cola: list[tuple[float, int, str]] = [(0.0, next(contador), origen)]
    mejor: dict[str, float] = {origen: 0.0}
    previo: dict[str, str] = {}
    while cola:
        costo, _, actual = heapq.heappop(cola)
        if costo > mejor.get(actual, float("inf")) + 1e-12:
            continue
        if actual == destino:
            ruta = [destino]
            while ruta[-1] != origen:
                ruta.append(previo[ruta[-1]])
            return ruta[::-1], round(costo, 3)
        for vecino in sorted(grafo[actual]):
            nuevo = costo + grafo[actual][vecino]
            if nuevo < mejor.get(vecino, float("inf")) - 1e-12:
                mejor[vecino] = nuevo
                previo[vecino] = actual
                heapq.heappush(cola, (nuevo, next(contador), vecino))
    return None, None


def ruta_esperada(origen: str, destino: str) -> dict[str, object] | None:
    """Proyección de contrato de la ``ruta`` de AlertaDetalle (AGENT.md §9).

    ``None`` cuando no hay camino interno; el aviso ``SIN_RUTA_INTERNA`` lo
    declara la ruta HTTP, no este bloque.
    """
    pasos, minutos = dijkstra(origen, destino)
    if pasos is None:
        return None
    zonas_por_nodo = zonas()
    return {
        "algoritmo": "A*",
        "minutos": minutos,
        "pasos": [
            {"nodo_id": nodo, "nombre_zona": zonas_por_nodo[nodo]} for nodo in pasos
        ],
    }


def eventos_visibles(
    filas: list[dict[str, str]], equipaje_id: str, corte: str
) -> list[dict[str, str]]:
    """Regla de referencia (AGENT.md §2 y §5.1).

    Solo ``resultado_lectura = CONFIRMADO`` y ``fecha_hora_utc <= corte``
    (borde inclusivo), ordenados ascendente por instante y ``evento_id``. La
    ausencia de lecturas devuelve una lista vacía: no hay afirmación de pérdida.
    """
    limite = instante(corte)
    seleccion = [
        fila
        for fila in filas
        if fila["equipaje_id"] == equipaje_id
        and fila["resultado_lectura"].strip() == "CONFIRMADO"
        and instante(fila["fecha_hora_utc"]) <= limite
    ]
    return sorted(
        seleccion, key=lambda fila: (instante(fila["fecha_hora_utc"]), fila["evento_id"])
    )


def resumen_escaneo(fila: dict[str, str]) -> dict[str, str]:
    resumen = {campo: fila[campo] for campo in CAMPOS_EVENTO}
    resumen["fecha_hora_utc"] = a_z(resumen["fecha_hora_utc"])
    return resumen


def incidencia_esperada(equipaje_id: str, corte: str) -> dict[str, str] | None:
    """Proyección de contrato de la incidencia, derivada **al corte** (§5.1 y §9).

    Se informa solo si ``fecha_reporte_utc <= corte``. El estado se deriva de
    ``fecha_resolucion_utc`` (``RESUELTA`` solo si la resolución ya ocurrió al
    corte; si no, ``EN_INVESTIGACION``). ``fecha_resolucion_utc`` y
    ``ultimo_nodo_confirmado`` son de la fila fuente, no del contrato: no se
    publican.
    """
    for fila in leer_csv("base/incidencias.csv"):
        if fila["equipaje_id"] != equipaje_id:
            continue
        if instante(fila["fecha_reporte_utc"]) > instante(corte):
            continue
        resuelta = bool(fila["fecha_resolucion_utc"]) and (
            instante(fila["fecha_resolucion_utc"]) <= instante(corte)
        )
        return {
            "incidencia_id": fila["incidencia_id"],
            "tipo_incidencia": fila["tipo_incidencia"],
            "estado_incidencia": "RESUELTA" if resuelta else "EN_INVESTIGACION",
            "fecha_reporte_utc": a_z(fila["fecha_reporte_utc"]),
        }
    return None


def equipaje_esperado(equipaje_id: str, corte: str) -> dict[str, object]:
    """Proyección ``EstadoEquipaje`` completa (AGENT.md §9) al corte."""
    visibles = eventos_visibles(leer_csv("base/eventos_escaneo.csv"), equipaje_id, corte)
    escaneos = [resumen_escaneo(fila) for fila in visibles]
    return {
        "equipaje_id": equipaje_id,
        "vuelo_id": next(
            fila["vuelo_id"]
            for fila in leer_csv("base/equipajes.csv")
            if fila["equipaje_id"] == equipaje_id
        ),
        "corte_utc": corte,
        "ultimo_escaneo": escaneos[-1] if escaneos else None,
        "historial": list(escaneos),
        "incidencia": incidencia_esperada(equipaje_id, corte),
    }


class CasoFixtures(unittest.TestCase):
    """Carga única de ``fixtures.json`` y helpers de acceso."""

    @classmethod
    def setUpClass(cls) -> None:
        if not FIXTURES.exists():
            raise AssertionError(
                "falta api/pruebas/paridad/fixtures.json: las referencias históricas "
                "deben capturarse de los CSV allowlisteados"
            )
        with FIXTURES.open(encoding="utf-8") as archivo:
            cls.fixtures = json.load(archivo)

    @property
    def historica(self) -> dict[str, object]:
        return self.fixtures["referencia_historica"]

    @property
    def proyeccion(self) -> dict[str, object]:
        return self.fixtures["proyeccion_api"]

    def obtener_proyeccion(self, equipaje_id: str, corte: str) -> dict[str, object]:
        for entrada in self.proyeccion["equipajes"]:
            if entrada["equipaje_id"] == equipaje_id and entrada["corte_utc"] == corte:
                return entrada
        self.fail(f"proyeccion_api no tiene {equipaje_id} al corte {corte}")

    def esperado(self, equipaje_id: str, corte: str) -> dict[str, object]:
        return self.obtener_proyeccion(equipaje_id, corte)["esperado"]

    def obtener_ruta(self, origen: str, destino: str) -> dict[str, object]:
        for entrada in self.proyeccion["rutas"]:
            if entrada["origen"] == origen and entrada["destino"] == destino:
                return entrada
        self.fail(f"proyeccion_api no tiene la ruta {origen}→{destino}")


class PruebasFuentes(CasoFixtures):
    """Las referencias solo salen de la allowlist y no citan fuentes excluidas."""

    def test_captura_solo_fuentes_permitidas(self) -> None:
        self.assertTrue(self.fixtures["capturado_de"])
        for fuente in self.fixtures["capturado_de"]:
            partes = Path(fuente).parts
            self.assertEqual(partes[0], "datasets", fuente)
            self.assertIn(partes[1], FUENTES_PERMITIDAS, fuente)
            self.assertTrue((RAIZ_REPO / fuente).is_file(), f"no existe {fuente}")

    def test_fixture_no_cita_fuentes_excluidas(self) -> None:
        texto = FIXTURES.read_text(encoding="utf-8").lower()
        for marca in MARCAS_EXCLUIDAS:
            self.assertNotIn(marca.lower(), texto)

    def test_separa_evidencia_fuente_de_proyeccion(self) -> None:
        self.assertEqual(self.fixtures["esquema"], "paridad.referencias")
        self.assertEqual(set(self.fixtures) - {"esquema", "version", "nota", "capturado_de"},
                         {"referencia_historica", "proyeccion_api", "ilustrativos"})
        for seccion in ("eventos_escaneo", "incidencias", "consultas", "casos", "alertas"):
            self.assertIn(seccion, self.historica)
        for seccion in ("rutas", "equipajes"):
            self.assertTrue(self.proyeccion[seccion])

    def test_fixture_no_afirma_perdida(self) -> None:
        texto = FIXTURES.read_text(encoding="utf-8").upper()
        for prohibido in ("PERDIDO", "PERDIDA", "EXTRAVIAD"):
            self.assertNotIn(prohibido, texto)


class PruebasReferenciaHistorica(CasoFixtures):
    """La evidencia fuente conserva las filas originales, sin recortar ni derivar."""

    def test_eventos_originales_se_preservan(self) -> None:
        eventos = leer_csv("base/eventos_escaneo.csv")
        self.assertEqual(set(CAMPOS_EVENTO_CSV), set(eventos[0]))
        for equipaje_id in ("BAG-000040", "BAG-007547"):
            with self.subTest(equipaje=equipaje_id):
                originales = [
                    {campo: fila[campo] for campo in CAMPOS_EVENTO_CSV}
                    for fila in eventos
                    if fila["equipaje_id"] == equipaje_id
                ]
                self.assertEqual(self.historica["eventos_escaneo"][equipaje_id], originales)
                # Se conserva el formato original del CSV (+00:00), no el de transporte.
                self.assertTrue(originales)
                for fila in originales:
                    self.assertTrue(fila["fecha_hora_utc"].endswith("+00:00"))

    def test_incidencia_original_conserva_resolucion_posterior(self) -> None:
        fuente = [
            {campo: fila[campo] for campo in CAMPOS_INCIDENCIA_FUENTE}
            for fila in leer_csv("base/incidencias.csv")
            if fila["equipaje_id"] == "BAG-007547"
        ]
        self.assertEqual(self.historica["incidencias"], fuente)
        self.assertEqual(len(fuente), 1)
        fila = fuente[0]
        self.assertEqual(fila["incidencia_id"], "INC-00251")
        self.assertEqual(fila["estado_incidencia"], "RESUELTA")
        self.assertEqual(fila["fecha_reporte_utc"], "2026-09-10T04:00:00+00:00")
        self.assertEqual(fila["fecha_resolucion_utc"], "2026-09-10T05:52:00+00:00")
        self.assertGreater(
            instante(fila["fecha_resolucion_utc"]), instante(CORTE_ALT_00011)
        )

    def test_consultas_originales_se_preservan(self) -> None:
        consultas = [
            {campo: fila[campo] for campo in CAMPOS_CONSULTA}
            for fila in leer_csv("agentes/consultas.csv")
            if fila["consulta_id"] == "CON-00001"
        ]
        self.assertEqual(self.historica["consultas"], consultas)
        self.assertEqual(consultas[0]["equipaje_id"], "BAG-000040")
        self.assertEqual(consultas[0]["fecha_hora_utc"], "2026-07-01T17:36:00+00:00")
        self.assertEqual(consultas[0]["tipo_consulta"], "CONSULTA_ESTADO")
        self.assertEqual(consultas[0]["canal"], "APP")

    def test_casos_y_alertas_originales_se_preservan(self) -> None:
        casos = [{campo: fila[campo] for campo in CAMPOS_CASO}
                 for fila in leer_csv("busqueda/casos_busqueda.csv")]
        alertas = [{campo: fila[campo] for campo in CAMPOS_ALERTA}
                   for fila in leer_csv("agentes/alertas.csv")]
        self.assertEqual(self.historica["casos"], casos)
        self.assertEqual(self.historica["alertas"], alertas)
        self.assertEqual(len(casos), 30)
        self.assertEqual(len(alertas), 30)

    def test_cortes_documentados_apuntan_a_la_consulta_y_a_la_alerta(self) -> None:
        cortes = self.historica["cortes_documentados"]
        self.assertEqual(cortes["BAG-000040"], CORTE_BAG_000040)
        self.assertEqual(cortes["BAG-007547"], CORTE_ALT_00011)


class PruebasProyeccionContrato(CasoFixtures):
    """La proyección usa solo los campos del contrato, derivados al corte."""

    def test_proyeccion_estado_tiene_solo_campos_del_contrato(self) -> None:
        for entrada in self.proyeccion["equipajes"]:
            with self.subTest(equipaje=entrada["equipaje_id"], corte=entrada["corte_utc"]):
                self.assertEqual(
                    set(entrada), {"equipaje_id", "corte_utc", "consulta_id", "esperado"}
                )
                self.assertEqual(set(entrada["esperado"]), set(CAMPOS_ESTADO))
                incidencia = entrada["esperado"]["incidencia"]
                if incidencia is not None:
                    self.assertEqual(set(incidencia), set(CAMPOS_INCIDENCIA_CONTRATO))
                for escaneo in entrada["esperado"]["historial"]:
                    self.assertEqual(set(escaneo), set(CAMPOS_EVENTO))

    def test_proyeccion_no_publica_campos_fuera_del_contrato(self) -> None:
        texto = json.dumps(
            {"rutas": self.proyeccion["rutas"], "equipajes": self.proyeccion["equipajes"]},
            ensure_ascii=False,
        )
        for ajeno in ("fecha_resolucion_utc", "origen_alerta", "requiere_humano",
                      "anticipacion_checkin_min", "peso_kg"):
            self.assertNotIn(ajeno, texto)
        # `ultimo_nodo_confirmado` sí existe en alertas/casos, pero nunca en el
        # bloque de incidencia de la proyección de estado.
        for entrada in self.proyeccion["equipajes"]:
            incidencia = entrada["esperado"]["incidencia"]
            if incidencia is not None:
                self.assertNotIn("ultimo_nodo_confirmado", incidencia)
                self.assertEqual(set(incidencia), set(CAMPOS_INCIDENCIA_CONTRATO))

    def test_proyeccion_equipajes_reproduce_la_recomputacion(self) -> None:
        for entrada in self.proyeccion["equipajes"]:
            with self.subTest(equipaje=entrada["equipaje_id"], corte=entrada["corte_utc"]):
                self.assertEqual(
                    entrada["esperado"],
                    equipaje_esperado(entrada["equipaje_id"], entrada["corte_utc"]),
                )


class PruebasRutasDocumentadas(CasoFixtures):
    """Paridad A* documentada, reproducida con un Dijkstra independiente."""

    def test_paridad_documentada_reproducida(self) -> None:
        for origen, destino, minutos, pasos in PARIDAD_DOCUMENTADA:
            with self.subTest(ruta=f"{origen}→{destino}"):
                ruta = self.obtener_ruta(origen, destino)
                esperado = ruta["esperado"]
                self.assertEqual(set(esperado), set(CAMPOS_RUTA_CONTRATO))
                self.assertEqual(esperado["algoritmo"], "A*")
                self.assertEqual(esperado["minutos"], minutos)
                self.assertEqual([paso["nodo_id"] for paso in esperado["pasos"]], pasos)
                self.assertEqual(
                    esperado, ruta_esperada(origen, destino), "proyección vs Dijkstra"
                )

    def test_pasos_declaran_la_zona_del_nodo(self) -> None:
        zonas_por_nodo = zonas()
        for origen, destino, _, _ in PARIDAD_DOCUMENTADA:
            for paso in self.obtener_ruta(origen, destino)["esperado"]["pasos"]:
                self.assertEqual(set(paso), set(CAMPOS_PASO_CONTRATO))
                self.assertEqual(paso["nombre_zona"], zonas_por_nodo[paso["nodo_id"]])

    def test_cruce_de_aeropuerto_sin_ruta(self) -> None:
        ruta = self.obtener_ruta("SCL02", "LIM06")
        self.assertIsNone(ruta["esperado"])
        self.assertEqual(ruta["aviso"], "SIN_RUTA_INTERNA")
        self.assertEqual(ruta_esperada("SCL02", "LIM06"), None)
        self.assertEqual(dijkstra("SCL02", "LIM06"), (None, None))

    def test_casos_reales_usan_unicamente_rutas_documentadas(self) -> None:
        casos = [
            {campo: fila[campo] for campo in CAMPOS_CASO}
            for fila in leer_csv("busqueda/casos_busqueda.csv")
        ]
        rutas = {par: self.obtener_ruta(*par) for par in PAR_RUTA}
        for caso in casos:
            par = (caso["ultimo_nodo_confirmado"], caso["nodo_objetivo"])
            self.assertIn(par, rutas, caso["caso_id"])
            pasos = [paso["nodo_id"] for paso in rutas[par]["esperado"]["pasos"]]
            self.assertEqual(pasos[0], caso["ultimo_nodo_confirmado"], caso["caso_id"])
            self.assertEqual(pasos[-1], caso["nodo_objetivo"], caso["caso_id"])

    def test_casos_por_ruta_coinciden_con_el_csv(self) -> None:
        casos = [
            {campo: fila[campo] for campo in CAMPOS_CASO}
            for fila in leer_csv("busqueda/casos_busqueda.csv")
        ]
        recuento = {par: 0 for par in PAR_RUTA}
        for caso in casos:
            recuento[(caso["ultimo_nodo_confirmado"], caso["nodo_objetivo"])] += 1
        self.assertEqual(recuento, CASOS_POR_RUTA_ESPERADOS)
        self.assertEqual(sum(recuento.values()), 30)
        self.assertEqual(self.historica["casos"], casos)

    def test_alertas_replican_su_caso(self) -> None:
        casos = {
            fila["caso_id"]: {campo: fila[campo] for campo in CAMPOS_CASO}
            for fila in leer_csv("busqueda/casos_busqueda.csv")
        }
        alertas = [
            {campo: fila[campo] for campo in CAMPOS_ALERTA}
            for fila in leer_csv("agentes/alertas.csv")
        ]
        self.assertEqual(len(alertas), 30)
        aeropuertos = {"SCL": 0, "LIM": 0}
        for alerta in alertas:
            caso = casos[alerta["caso_id"]]
            for campo in CAMPOS_CASO:
                if campo == "estado_caso":
                    continue
                self.assertEqual(alerta[campo], caso[campo], alerta["alerta_id"])
            self.assertEqual(alerta["estado_alerta"], "PENDIENTE_REVISION")
            aeropuertos[alerta["aeropuerto"]] += 1
        self.assertEqual(aeropuertos, {"SCL": 20, "LIM": 10})


class PruebasEquipajeAlCorte(CasoFixtures):
    """``BAG-000040`` al corte documentado, solo confirmados y filtro temporal."""

    def setUp(self) -> None:
        self.eventos = leer_csv("base/eventos_escaneo.csv")

    def test_bag_000040_al_corte_documentado(self) -> None:
        proyeccion = self.obtener_proyeccion("BAG-000040", CORTE_BAG_000040)
        self.assertEqual(proyeccion["consulta_id"], "CON-00001")
        esperado = proyeccion["esperado"]
        self.assertEqual(esperado, equipaje_esperado("BAG-000040", CORTE_BAG_000040))
        self.assertEqual(esperado["vuelo_id"], "VUE-0001")
        self.assertEqual(len(esperado["historial"]), 1)
        self.assertEqual(
            esperado["ultimo_escaneo"],
            {
                "evento_id": "EVT-0000226",
                "tipo_evento": "CHECKIN",
                "nodo_id": "SCL01",
                "aeropuerto": "SCL",
                "fecha_hora_utc": "2026-07-01T17:16:00Z",
                "tecnologia": "QR",
            },
        )
        self.assertEqual(esperado["historial"], [esperado["ultimo_escaneo"]])
        self.assertIsNone(esperado["incidencia"])
        self.assertIsNone(incidencia_esperada("BAG-000040", CORTE_BAG_000040))

    def test_bag_000040_no_tiene_incidencia_en_la_fuente(self) -> None:
        self.assertEqual(
            [fila for fila in leer_csv("base/incidencias.csv")
             if fila["equipaje_id"] == "BAG-000040"],
            [],
        )

    def test_eventos_posteriores_al_corte_no_se_publican(self) -> None:
        posteriores = [
            fila
            for fila in self.eventos
            if fila["equipaje_id"] == "BAG-000040"
            and instante(fila["fecha_hora_utc"]) > instante(CORTE_BAG_000040)
        ]
        self.assertEqual(len(posteriores), 5)
        publicados = {
            escaneo["evento_id"]
            for escaneo in self.esperado("BAG-000040", CORTE_BAG_000040)["historial"]
        }
        self.assertEqual(publicados, {"EVT-0000226"})
        for fila in posteriores:
            self.assertNotIn(fila["evento_id"], publicados)

    def test_solo_lecturas_confirmadas_son_visibles(self) -> None:
        resultados = {fila["resultado_lectura"] for fila in self.eventos}
        self.assertEqual(resultados, {"CONFIRMADO"})

        sinteticas = [
            {"evento_id": "EVT-9000001", "equipaje_id": "BAG-999999",
             "resultado_lectura": "CONFIRMADO", "fecha_hora_utc": "2026-07-01T17:35:59+00:00"},
            {"evento_id": "EVT-9000002", "equipaje_id": "BAG-999999",
             "resultado_lectura": "RECHAZADO", "fecha_hora_utc": "2026-07-01T17:00:00+00:00"},
            {"evento_id": "EVT-9000003", "equipaje_id": "BAG-999999",
             "resultado_lectura": "CONFIRMADO", "fecha_hora_utc": "2026-07-01T17:36:00+00:00"},
            {"evento_id": "EVT-9000004", "equipaje_id": "BAG-999999",
             "resultado_lectura": "CONFIRMADO", "fecha_hora_utc": "2026-07-01T17:36:01+00:00"},
        ]
        visibles = eventos_visibles(sinteticas, "BAG-999999", CORTE_BAG_000040)
        # El borde exacto del corte entra; el rechazo y lo posterior no.
        self.assertEqual(
            [fila["evento_id"] for fila in visibles], ["EVT-9000001", "EVT-9000003"]
        )

    def test_corte_sin_lecturas_no_afirma_perdida(self) -> None:
        self.assertEqual(
            eventos_visibles(self.eventos, "BAG-000040", "2026-07-01T17:00:00Z"), []
        )

    def test_filtrado_temporal_ordenado(self) -> None:
        en_tercera = eventos_visibles(self.eventos, "BAG-000040", "2026-07-01T19:12:00Z")
        self.assertEqual(
            [fila["evento_id"] for fila in en_tercera],
            ["EVT-0000226", "EVT-0000227", "EVT-0000228"],
        )
        posteriores = eventos_visibles(self.eventos, "BAG-000040", "2026-07-02T00:00:00Z")
        self.assertEqual(len(posteriores), 6)
        instantes = [instante(fila["fecha_hora_utc"]) for fila in posteriores]
        self.assertEqual(instantes, sorted(instantes))
        self.assertEqual(posteriores[-1]["evento_id"], "EVT-0000231")


class PruebasIncidenciaAlCorte(CasoFixtures):
    """``BAG-007547`` no puede aparecer resuelta antes de su resolución."""

    def test_al_corte_documentado_sigue_en_investigacion(self) -> None:
        esperado = self.esperado("BAG-007547", CORTE_ALT_00011)
        self.assertEqual(
            esperado["incidencia"],
            {
                "incidencia_id": "INC-00251",
                "tipo_incidencia": "NO_ENTREGADO_EN_PLAZO",
                "estado_incidencia": "EN_INVESTIGACION",
                "fecha_reporte_utc": CORTE_ALT_00011,
            },
        )
        self.assertEqual(esperado, equipaje_esperado("BAG-007547", CORTE_ALT_00011))
        self.assertEqual(len(esperado["historial"]), 5)
        self.assertEqual(esperado["ultimo_escaneo"]["evento_id"], "EVT-0044186")

    def test_inmediatamente_antes_de_la_resolucion(self) -> None:
        esperado = self.esperado("BAG-007547", CORTE_ANTES_DE_LA_RESOLUCION)
        self.assertEqual(esperado["incidencia"]["estado_incidencia"], "EN_INVESTIGACION")
        self.assertEqual(len(esperado["historial"]), 5)
        self.assertNotIn(
            "EVT-0044187", [escaneo["evento_id"] for escaneo in esperado["historial"]]
        )
        self.assertEqual(
            esperado, equipaje_esperado("BAG-007547", CORTE_ANTES_DE_LA_RESOLUCION)
        )

    def test_borde_inclusivo_de_la_resolucion(self) -> None:
        # A la hora exacta de la resolución ya está resuelta, y el INGRESO_FAJA
        # de la misma marca de tiempo ya es visible: ambos bordes son inclusivos.
        esperado = self.esperado("BAG-007547", CORTE_EN_LA_RESOLUCION)
        self.assertEqual(esperado["incidencia"]["estado_incidencia"], "RESUELTA")
        self.assertEqual(esperado["incidencia"]["fecha_reporte_utc"], CORTE_ALT_00011)
        self.assertEqual(len(esperado["historial"]), 6)
        self.assertEqual(esperado["ultimo_escaneo"]["evento_id"], "EVT-0044187")
        self.assertEqual(
            esperado, equipaje_esperado("BAG-007547", CORTE_EN_LA_RESOLUCION)
        )

    def test_despues_de_la_resolucion_sigue_resuelta(self) -> None:
        esperado = self.esperado("BAG-007547", CORTE_DESPUES_DE_LA_RESOLUCION)
        self.assertEqual(esperado["incidencia"]["estado_incidencia"], "RESUELTA")
        self.assertEqual(len(esperado["historial"]), 6)
        self.assertEqual(
            esperado, equipaje_esperado("BAG-007547", CORTE_DESPUES_DE_LA_RESOLUCION)
        )

    def test_antes_del_reporte_no_se_informa_incidencia(self) -> None:
        esperado = self.esperado("BAG-007547", CORTE_ANTES_DEL_REPORTE)
        self.assertIsNone(esperado["incidencia"])
        self.assertEqual(len(esperado["historial"]), 5)
        self.assertEqual(
            esperado, equipaje_esperado("BAG-007547", CORTE_ANTES_DEL_REPORTE)
        )

    def test_la_resolucion_posterior_es_evidencia_no_respuesta(self) -> None:
        fuente = next(
            fila for fila in self.historica["incidencias"]
            if fila["incidencia_id"] == "INC-00251"
        )
        self.assertEqual(fuente["estado_incidencia"], "RESUELTA")
        self.assertEqual(fuente["fecha_resolucion_utc"], "2026-09-10T05:52:00+00:00")
        incidencia = self.esperado("BAG-007547", CORTE_ALT_00011)["incidencia"]
        self.assertNotEqual(incidencia["estado_incidencia"], fuente["estado_incidencia"])
        self.assertEqual(set(incidencia), set(CAMPOS_INCIDENCIA_CONTRATO))
        self.assertNotIn("2026-09-10T05:52:00Z", json.dumps(incidencia))

    def test_estado_derivado_es_monotono(self) -> None:
        cortes = (
            CORTE_ANTES_DEL_REPORTE,
            CORTE_ALT_00011,
            CORTE_ANTES_DE_LA_RESOLUCION,
            CORTE_EN_LA_RESOLUCION,
            CORTE_DESPUES_DE_LA_RESOLUCION,
        )
        estados = [
            (self.esperado("BAG-007547", corte)["incidencia"] or {}).get("estado_incidencia")
            for corte in cortes
        ]
        self.assertEqual(
            estados,
            [None, "EN_INVESTIGACION", "EN_INVESTIGACION", "RESUELTA", "RESUELTA"],
        )


class PruebasEjemplosIlustrativos(CasoFixtures):
    """Los ejemplos ilustrativos nunca se presentan como valores observados."""

    def test_ilustrativos_marcados_y_no_observados(self) -> None:
        self.assertTrue(self.fixtures["ilustrativos"])
        textos = {
            relativo: (RAIZ_REPO / relativo).read_text(encoding="utf-8-sig")
            for relativo in self.fixtures["capturado_de"]
        }
        observado = json.dumps(
            {"referencia_historica": self.historica, "proyeccion_api": self.proyeccion},
            ensure_ascii=False,
        )
        for entrada in self.fixtures["ilustrativos"]:
            with self.subTest(ejemplo=entrada["id"]):
                self.assertEqual(entrada["etiqueta"], "EJEMPLO_ILUSTRATIVO")
                self.assertIs(entrada["observado"], False)
                self.assertTrue(entrada["motivo"])
                self.assertIn("AGENT.md", entrada["referencia"])
                marcador = entrada["marcador"]
                self.assertTrue(marcador)
                for relativo, texto in textos.items():
                    self.assertNotIn(marcador, texto, f"{marcador} aparece en {relativo}")
                self.assertNotIn(marcador, observado)

    def test_riesgo_ilustrativo_no_se_confunde_con_la_matriz_real(self) -> None:
        ilustrativo = next(
            entrada for entrada in self.fixtures["ilustrativos"]
            if entrada["id"] == "rampa.alerta.riesgo"
        )
        self.assertIs(ilustrativo["valores"]["disponible"], True)
        self.assertEqual(ilustrativo["valores"]["modelo"], "SVM-RBF-C0.1")
        # La matriz real de alertas no tiene modelo ni puntaje: son de lote.
        campos_alerta = set(leer_csv("agentes/alertas.csv")[0])
        self.assertNotIn("puntaje", campos_alerta)
        self.assertNotIn("modelo", campos_alerta)


if __name__ == "__main__":
    unittest.main(verbosity=2)
