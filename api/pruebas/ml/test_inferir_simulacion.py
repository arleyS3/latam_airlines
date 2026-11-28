#!/usr/bin/env python3
"""Pruebas de la inferencia en vivo del puntaje SVM (T2 · S2).

Cubren las reglas que ``api/ml/inferir_simulacion.py`` agrega sobre el
protocolo ya existente de ``api/ml/riesgo.py``:

- contexto (``Pipeline`` + umbral de validación) ajustado **una sola vez** por
  proceso a partir del CSV histórico fijado, sin pickle ni artefacto;
- proyección de características **en el corte del modelo** (salida programada
  - 20 min) desde el manifiesto observado y los escaneos confirmados;
- escaneos posteriores al corte excluidos, sin consumir filas futuras ni
  incompletas, y sin consultar ``interno.verdad_simulacion`` ni
  ``incidencia_final``;
- estados distinguibles: ``PUNTAJE``, ``RETENIDO`` (el corte aún no se
  alcanza) y ``NO_ELEGIBLE`` (sin escaneo confirmado al corte);
- zonas horarias: ``hora_salida_programada_scl`` en ``America/Santiago``;
- deriva categórica absorbida por el ``OneHotEncoder(handle_unknown="ignore")``
  del pipeline existente;
- paridad con ``datasets/derivados/ml_features.csv`` y con los CSV semilla,
  que se leen como referencia de solo lectura.

Ejecución (requiere el entorno local declarado en ``api/ml/README.md``)::

    api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -p \
        'test_inferir_simulacion.py' -v
"""

from __future__ import annotations

import ast
import functools
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pandas as pd

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]
RAIZ_API = RAIZ_PRUEBAS.parent
RAIZ_REPO = RAIZ_API.parent
DIRECTORIO_ML = RAIZ_API / "ml"
if str(DIRECTORIO_ML) not in sys.path:
    sys.path.insert(0, str(DIRECTORIO_ML))

import inferir_simulacion as inferencia  # noqa: E402
import riesgo  # noqa: E402

DIR_DATOS = RAIZ_REPO / "datasets"
RUTA_FEATURES = DIR_DATOS / "derivados" / "ml_features.csv"
UTC = timezone.utc
#: Equipaje del CSV semilla con escaneos a ambos lados del corte del modelo.
EQUIPAJE_DE_REFERENCIA = "BAG-000001"


def leer_csv_semilla(*partes: str) -> pd.DataFrame:
    """Lee un CSV de ``datasets/`` como texto: son manifiestos, no números."""
    return pd.read_csv(DIR_DATOS.joinpath(*partes), encoding="utf-8-sig", dtype=str)


@functools.lru_cache(maxsize=1)
def manifiesto() -> tuple[dict, dict, dict]:
    """Vuelos, equipajes y escaneos observados del escenario, en memoria."""
    vuelos = leer_csv_semilla("base", "vuelos.csv").set_index("vuelo_id").to_dict("index")
    equipajes = (
        leer_csv_semilla("base", "equipajes.csv").set_index("equipaje_id").to_dict("index")
    )
    escaneos: dict[str, list[dict]] = {}
    for evento in leer_csv_semilla("base", "eventos_escaneo.csv").itertuples(index=False):
        escaneos.setdefault(evento.equipaje_id, []).append(
            {
                "tipo_evento": evento.tipo_evento,
                "resultado_lectura": evento.resultado_lectura,
                "fecha_hora_utc": evento.fecha_hora_utc,
            }
        )
    return vuelos, equipajes, escaneos


def fila_vuelo(vuelo_id: str) -> dict:
    """Manifiesto del vuelo tal como lo entrega el importador (texto ISO-8601)."""
    vuelos, _, _ = manifiesto()
    vuelo = vuelos[vuelo_id]
    return {
        "vuelo_id": vuelo_id,
        "fecha_operacion": vuelo["fecha_operacion"],
        "salida_programada_utc": vuelo["salida_programada_utc"],
        "cantidad_equipajes": vuelo["cantidad_equipajes"],
    }


def fila_equipaje(equipaje_id: str) -> dict:
    """Manifiesto del equipaje tal como lo entrega el importador."""
    _, equipajes, _ = manifiesto()
    equipaje = equipajes[equipaje_id]
    return {
        "equipaje_id": equipaje_id,
        "vuelo_id": equipaje["vuelo_id"],
        "fecha_checkin_utc": equipaje["fecha_checkin_utc"],
        "peso_kg": equipaje["peso_kg"],
        "tipo_equipaje": equipaje["tipo_equipaje"],
    }


def escaneos_de(equipaje_id: str) -> list[dict]:
    _, _, escaneos = manifiesto()
    return [dict(escaneo) for escaneo in escaneos.get(equipaje_id, [])]


def corte_de(vuelo_id: str) -> datetime:
    """Corte del modelo: salida programada - 20 min, en UTC."""
    vuelos, _, _ = manifiesto()
    salida = datetime.fromisoformat(vuelos[vuelo_id]["salida_programada_utc"])
    return (salida - timedelta(minutes=20)).astimezone(UTC)


class BaseInferencia(unittest.TestCase):
    """Contexto de pruebas: el pipeline se reutiliza como en el proceso real."""

    def puntuar(self, equipaje, vuelo, escaneos, ahora=None, **extra):
        ahora = corte_de(vuelo["vuelo_id"]) if ahora is None else ahora
        return inferencia.puntuar_equipaje(
            equipaje, vuelo, escaneos, ahora_utc=ahora, **extra
        )


class PruebaParidadConElLoteHistorico(BaseInferencia):
    """La proyección reproduce exactamente las columnas de ``ml_features.csv``."""

    def test_formulas_exactas_del_equipaje_de_referencia(self) -> None:
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        vuelo = fila_vuelo(equipaje["vuelo_id"])
        proyeccion = inferencia.proyectar_caracteristicas(
            equipaje, vuelo, escaneos_de(EQUIPAJE_DE_REFERENCIA), ahora_utc=corte_de("VUE-0001")
        )
        self.assertEqual(proyeccion.estado, inferencia.ESTADO_PUNTAJE)
        self.assertEqual(
            proyeccion.caracteristicas,
            {
                "anticipacion_checkin_min": 106,
                "peso_kg": 10.2,
                "cantidad_equipajes_vuelo": 47,
                "escaneos_confirmados": 2,
                "clasificacion_origen_confirmada": 1,
                "minutos_desde_ultimo_escaneo": 45.75,
                "tipo_equipaje": "Regular",
                "hora_salida_programada_scl": 15,
                "dia_semana": 2,
                "mes": 7,
            },
        )
        self.assertEqual(
            list(proyeccion.caracteristicas), list(riesgo.PREDICTORAS)
        )

    def test_proyeccion_de_las_diez_mil_filas_coincide_con_el_lote(self) -> None:
        partes = riesgo.validar(riesgo.cargar(RUTA_FEATURES))
        vuelos, equipajes, escaneos = manifiesto()
        columnas = (
            "anticipacion_checkin_min",
            "peso_kg",
            "cantidad_equipajes_vuelo",
            "escaneos_confirmados",
            "clasificacion_origen_confirmada",
            "minutos_desde_ultimo_escaneo",
            "tipo_equipaje",
            "hora_salida_programada_scl",
            "dia_semana",
            "mes",
        )
        discrepancias = []
        for particion in riesgo.PARTICIONES:
            for fila in partes[particion].itertuples(index=False):
                equipaje = equipajes[fila.equipaje_id]
                vuelo = vuelos[fila.vuelo_id]
                proyeccion = inferencia.proyectar_caracteristicas(
                    {
                        "equipaje_id": fila.equipaje_id,
                        "vuelo_id": fila.vuelo_id,
                        "fecha_checkin_utc": equipaje["fecha_checkin_utc"],
                        "peso_kg": equipaje["peso_kg"],
                        "tipo_equipaje": equipaje["tipo_equipaje"],
                    },
                    {
                        "vuelo_id": fila.vuelo_id,
                        "fecha_operacion": vuelo["fecha_operacion"],
                        "salida_programada_utc": vuelo["salida_programada_utc"],
                        "cantidad_equipajes": vuelo["cantidad_equipajes"],
                    },
                    escaneos.get(fila.equipaje_id, []),
                    ahora_utc=fila.fecha_corte_utc.to_pydatetime(),
                )
                observado = proyeccion.caracteristicas
                esperado = {columna: getattr(fila, columna) for columna in columnas}
                if observado != esperado:
                    discrepancias.append(
                        {
                            "equipaje_id": fila.equipaje_id,
                            "observado": observado,
                            "esperado": esperado,
                        }
                    )
        self.assertEqual(
            sum(len(partes[particion]) for particion in riesgo.PARTICIONES), 10_000
        )
        self.assertEqual(discrepancias[:3], [])

    def test_escaneos_posteriores_al_corte_quedan_fuera(self) -> None:
        # BAG-000001 tiene CARGA_CONFIRMADA a las 19:12, después del corte 18:55.
        escaneos = escaneos_de(EQUIPAJE_DE_REFERENCIA)
        posteriores = [
            escaneo
            for escaneo in escaneos
            if datetime.fromisoformat(escaneo["fecha_hora_utc"]) > corte_de("VUE-0001")
        ]
        self.assertEqual(len(posteriores), 4)
        proyeccion = inferencia.proyectar_caracteristicas(
            fila_equipaje(EQUIPAJE_DE_REFERENCIA),
            fila_vuelo("VUE-0001"),
            escaneos,
            ahora_utc=corte_de("VUE-0001"),
        )
        self.assertEqual(proyeccion.caracteristicas["escaneos_confirmados"], 2)
        self.assertEqual(proyeccion.caracteristicas["minutos_desde_ultimo_escaneo"], 45.75)
        # Contarlas daría 3 escaneos y un valor negativo: el corte es obligatorio.
        self.assertNotEqual(proyeccion.caracteristicas["escaneos_confirmados"], len(escaneos))

    def test_corte_incluye_el_escaneo_exactamente_en_el_corte(self) -> None:
        corte = corte_de("VUE-0001")
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        escaneos = [
            {
                "tipo_evento": "CLASIFICACION_ORIGEN",
                "resultado_lectura": "CONFIRMADO",
                "fecha_hora_utc": corte,
            }
        ]
        proyeccion = inferencia.proyectar_caracteristicas(
            equipaje, fila_vuelo("VUE-0001"), escaneos, ahora_utc=corte
        )
        self.assertEqual(proyeccion.estado, inferencia.ESTADO_PUNTAJE)
        self.assertEqual(proyeccion.caracteristicas["escaneos_confirmados"], 1)
        self.assertEqual(proyeccion.caracteristicas["minutos_desde_ultimo_escaneo"], 0.0)

    def test_hora_de_salida_es_local_de_santiago_y_no_utc(self) -> None:
        vuelos, _, _ = manifiesto()
        septiembres = [
            vuelo_id
            for vuelo_id, vuelo in vuelos.items()
            if vuelo["fecha_operacion"].startswith("2026-09")
        ]
        self.assertTrue(septiembres)
        for vuelo_id in septiembres[:20]:
            salida_utc = datetime.fromisoformat(vuelos[vuelo_id]["salida_programada_utc"])
            esperado = salida_utc.astimezone(inferencia.ZONA_SALIDA).hour
            equipaje = next(
                equipaje_id
                for equipaje_id, fila in manifiesto()[1].items()
                if fila["vuelo_id"] == vuelo_id
            )
            proyeccion = inferencia.proyectar_caracteristicas(
                fila_equipaje(equipaje),
                fila_vuelo(vuelo_id),
                escaneos_de(equipaje),
                ahora_utc=corte_de(vuelo_id),
            )
            self.assertEqual(
                proyeccion.caracteristicas["hora_salida_programada_scl"], esperado
            )
            if salida_utc.hour != esperado:
                self.assertNotEqual(
                    proyeccion.caracteristicas["hora_salida_programada_scl"],
                    salida_utc.hour,
                )

    def test_cantidad_de_equipajes_sale_del_manifiesto_del_vuelo(self) -> None:
        proyeccion = inferencia.proyectar_caracteristicas(
            fila_equipaje(EQUIPAJE_DE_REFERENCIA),
            fila_vuelo("VUE-0001"),
            escaneos_de(EQUIPAJE_DE_REFERENCIA),
            ahora_utc=corte_de("VUE-0001"),
        )
        self.assertEqual(proyeccion.caracteristicas["cantidad_equipajes_vuelo"], 47)
        self.assertNotEqual(
            proyeccion.caracteristicas["cantidad_equipajes_vuelo"],
            len(escaneos_de(EQUIPAJE_DE_REFERENCIA)),
        )


class PruebaCorteYEstados(BaseInferencia):
    """Antes del corte se retiene; sin escaneo confirmado no hay elegibilidad."""

    def test_antes_del_corte_queda_retenido_sin_caracteristicas(self) -> None:
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        vuelo = fila_vuelo("VUE-0001")
        corte = corte_de("VUE-0001")
        retenido = self.puntuar(
            equipaje,
            vuelo,
            escaneos_de(EQUIPAJE_DE_REFERENCIA),
            ahora=corte - timedelta(seconds=1),
        )
        self.assertEqual(retenido.estado, inferencia.ESTADO_RETENIDO)
        self.assertIsNone(retenido.puntaje)
        self.assertIsNone(retenido.caracteristicas)
        self.assertIsNone(retenido.supera_umbral)
        self.assertIn("20 min", retenido.motivo)
        self.assertEqual(retenido.corte_utc, corte)
        self.assertEqual(retenido.umbral, inferencia.contexto_actual().umbral)
        self.assertEqual(retenido.modelo, inferencia.MODELO)
        self.assertTrue(retenido.version_modelo)

        listo = self.puntuar(equipaje, vuelo, escaneos_de(EQUIPAJE_DE_REFERENCIA), ahora=corte)
        self.assertEqual(listo.estado, inferencia.ESTADO_PUNTAJE)
        self.assertIsInstance(listo.puntaje, float)

    def test_sin_escaneo_confirmado_al_corte_no_es_elegible(self) -> None:
        corte = corte_de("VUE-0001")
        escaneos = [
            {
                "tipo_evento": "CARGA_CONFIRMADA",
                "resultado_lectura": "CONFIRMADO",
                "fecha_hora_utc": corte + timedelta(minutes=17),
            },
            {
                "tipo_evento": "CHECKIN",
                "resultado_lectura": "NO_LEIDO",
                "fecha_hora_utc": corte - timedelta(minutes=60),
            },
        ]
        resultado = self.puntuar(
            fila_equipaje(EQUIPAJE_DE_REFERENCIA), fila_vuelo("VUE-0001"), escaneos
        )
        self.assertEqual(resultado.estado, inferencia.ESTADO_NO_ELEGIBLE)
        self.assertIsNone(resultado.puntaje)
        self.assertIsNone(resultado.caracteristicas)
        self.assertIn("escaneo confirmado", resultado.motivo)
        resultado_con_lista_vacia = self.puntuar(
            fila_equipaje(EQUIPAJE_DE_REFERENCIA), fila_vuelo("VUE-0001"), []
        )
        self.assertEqual(resultado_con_lista_vacia.estado, inferencia.ESTADO_NO_ELEGIBLE)

    def test_recalcular_mas_tarde_da_el_mismo_puntaje(self) -> None:
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        vuelo = fila_vuelo("VUE-0001")
        escaneos = escaneos_de(EQUIPAJE_DE_REFERENCIA)
        corte = corte_de("VUE-0001")
        primero = self.puntuar(equipaje, vuelo, escaneos, ahora=corte)
        # Nueve días después, con los mismos escaneos observados: idéntico.
        despues = self.puntuar(equipaje, vuelo, escaneos, ahora=corte + timedelta(days=9))
        self.assertEqual(despues.puntaje, primero.puntaje)
        self.assertEqual(despues.caracteristicas, primero.caracteristicas)
        self.assertEqual(despues.corte_utc, primero.corte_utc)


class PruebaAislamiento(BaseInferencia):
    """Ni la verdad interna ni la etiqueta entran como entradas."""

    def test_claves_extra_de_verdad_y_etiqueta_no_cambian_nada(self) -> None:
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        vuelo = fila_vuelo("VUE-0001")
        escaneos = escaneos_de(EQUIPAJE_DE_REFERENCIA)
        limpio = self.puntuar(equipaje, vuelo, escaneos)
        contaminado = self.puntuar(
            {
                **equipaje,
                "incidencia_final": 1,
                "verdad_simulacion": True,
                "nodo_objetivo": "LIM06",
            },
            {**vuelo, "incidencia_final": 0},
            [
                {**escaneo, "incidencia_final": 1, "verdad_simulacion": False}
                for escaneo in escaneos
            ],
        )
        self.assertEqual(contaminado.estado, limpio.estado)
        self.assertEqual(contaminado.puntaje, limpio.puntaje)
        self.assertEqual(contaminado.caracteristicas, limpio.caracteristicas)
        self.assertNotIn(riesgo.OBJETIVO, limpio.caracteristicas)
        for metadato in riesgo.METADATOS:
            self.assertNotIn(metadato, limpio.caracteristicas)


class PruebaReutilizacionDelPipeline(BaseInferencia):
    """El pipeline y el umbral salen del lote fijado, no de cada fila."""

    def test_contexto_se_ajusta_una_sola_vez_por_proceso(self) -> None:
        real = riesgo.entrenar
        llamadas = []

        def contar(partes):
            llamadas.append(len(partes["entrenamiento"]))
            return real(partes)

        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        vuelo = fila_vuelo("VUE-0001")
        escaneos = escaneos_de(EQUIPAJE_DE_REFERENCIA)
        inferencia._contexto.cache_clear()
        with mock.patch.object(riesgo, "entrenar", contar):
            primero = inferencia.contexto_actual()
            segundo = inferencia.contexto_actual()
            for _ in range(3):
                self.puntuar(equipaje, vuelo, escaneos)
        self.assertIs(primero, segundo)
        self.assertEqual(len(llamadas), 1)
        self.assertEqual(
            llamadas[0], len(riesgo.validar(riesgo.cargar(RUTA_FEATURES))["entrenamiento"])
        )

    def test_margen_y_umbral_coinciden_con_el_protocolo_de_riesgo(self) -> None:
        contexto = inferencia.contexto_actual()
        partes = riesgo.validar(riesgo.cargar(RUTA_FEATURES))
        evaluacion = riesgo.evaluar(contexto.estimador, partes)
        self.assertEqual(contexto.umbral, evaluacion.umbral)
        self.assertEqual(contexto.modelo, "SVM-RBF-C0.1")
        self.assertEqual(contexto.version_modelo, inferencia.publicar.version_modelo(riesgo.C))

        esperado = riesgo.puntuacion(contexto.estimador, partes["prueba"].head(1))[0]
        fila = partes["prueba"].iloc[0]
        equipaje = manifiesto()[1][fila["equipaje_id"]]
        resultado = self.puntuar(
            {
                "equipaje_id": fila["equipaje_id"],
                "vuelo_id": fila["vuelo_id"],
                "fecha_checkin_utc": equipaje["fecha_checkin_utc"],
                "peso_kg": fila["peso_kg"],
                "tipo_equipaje": equipaje["tipo_equipaje"],
            },
            fila_vuelo(fila["vuelo_id"]),
            escaneos_de(fila["equipaje_id"]),
            ahora=fila["fecha_corte_utc"].to_pydatetime(),
        )
        self.assertEqual(resultado.estado, inferencia.ESTADO_PUNTAJE)
        self.assertAlmostEqual(resultado.puntaje, float(esperado), places=12)
        self.assertEqual(resultado.umbral, contexto.umbral)
        self.assertIs(resultado.supera_umbral, bool(resultado.puntaje >= contexto.umbral))

    def test_deriva_categorica_la_absorbe_el_pipeline_existente(self) -> None:
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        vuelo = fila_vuelo("VUE-0001")
        escaneos = escaneos_de(EQUIPAJE_DE_REFERENCIA)
        base = self.puntuar(equipaje, vuelo, escaneos)
        inferencia.contexto_actual()
        with mock.patch.object(riesgo, "entrenar", side_effect=AssertionError("reentrena")):
            deriva = self.puntuar(
                {**equipaje, "tipo_equipaje": "Fragil"},
                vuelo,
                escaneos,
            )
        self.assertEqual(deriva.estado, inferencia.ESTADO_PUNTAJE)
        self.assertIsInstance(deriva.puntaje, float)
        self.assertNotEqual(deriva.caracteristicas, base.caracteristicas)
        self.assertEqual(deriva.umbral, base.umbral)

class PruebaContratoDeSalida(BaseInferencia):
    """La identidad del modelo y el umbral viajan en el resultado para T3."""

    def test_resultado_publica_lo_que_la_persistencia_necesita(self) -> None:
        resultado = self.puntuar(
            fila_equipaje(EQUIPAJE_DE_REFERENCIA),
            fila_vuelo("VUE-0001"),
            escaneos_de(EQUIPAJE_DE_REFERENCIA),
        )
        datos = resultado.como_dict()
        self.assertEqual(
            sorted(datos),
            sorted(
                (
                    "estado",
                    "motivo",
                    "corte_utc",
                    "modelo",
                    "version_modelo",
                    "umbral",
                    "puntaje",
                    "supera_umbral",
                )
            ),
        )
        self.assertEqual(datos["modelo"], "SVM-RBF-C0.1")
        self.assertEqual(datos["corte_utc"], "2026-07-01T18:55:00Z")
        self.assertEqual(datos["estado"], inferencia.ESTADO_PUNTAJE)
        self.assertEqual(datos["umbral"], inferencia.contexto_actual().umbral)
        self.assertIsNone(datos["motivo"])

    def test_la_unidad_no_persiste_artefactos_ni_usa_pickle(self) -> None:
        fuente = Path(inferencia.__file__).read_text(encoding="utf-8")
        importados = {
            (alias.name if alias.name else "")
            for nodo in ast.walk(ast.parse(fuente))
            if isinstance(nodo, ast.Import)
            for alias in nodo.names
        } | {
            (nodo.module or "")
            for nodo in ast.walk(ast.parse(fuente))
            if isinstance(nodo, ast.ImportFrom)
        }
        for modulo in ("pickle", "joblib"):
            self.assertFalse(
                any(nombre.endswith(modulo) for nombre in importados), importados
            )

        temporal = Path(tempfile.mkdtemp(prefix="inferir-simulacion-"))
        self.addCleanup(shutil.rmtree, temporal, True)
        anterior = os.getcwd()
        os.chdir(temporal)
        self.addCleanup(os.chdir, anterior)
        self.puntuar(
            fila_equipaje(EQUIPAJE_DE_REFERENCIA),
            fila_vuelo("VUE-0001"),
            escaneos_de(EQUIPAJE_DE_REFERENCIA),
        )
        self.assertEqual(sorted(p.name for p in temporal.iterdir()), [])


class PruebaEntradaMalformada(BaseInferencia):
    """Una entrada que no cumple el contrato se detiene con un motivo explícito."""

    def _afirmar_error(self, fragmento: str, **cambios) -> None:
        equipaje = cambios.get("equipaje", fila_equipaje(EQUIPAJE_DE_REFERENCIA))
        vuelo = cambios.get("vuelo", fila_vuelo("VUE-0001"))
        escaneos = cambios.get("escaneos", escaneos_de(EQUIPAJE_DE_REFERENCIA))
        ahora = cambios.get("ahora", corte_de("VUE-0001"))
        with self.assertRaises(inferencia.ErrorProyeccion) as contexto:
            inferencia.puntuar_equipaje(equipaje, vuelo, escaneos, ahora_utc=ahora)
        self.assertIn(fragmento, str(contexto.exception))
        self.assertIsInstance(contexto.exception, ValueError)

    def test_falta_un_campo_del_manifiesto(self) -> None:
        equipaje = fila_equipaje(EQUIPAJE_DE_REFERENCIA)
        equipaje.pop("peso_kg")
        self._afirmar_error("peso_kg", equipaje=equipaje)

    def test_fecha_sin_zona(self) -> None:
        self._afirmar_error(
            "zona",
            vuelo={**fila_vuelo("VUE-0001"), "salida_programada_utc": "2026-07-01T19:15:00"},
        )

    def test_ahora_sin_zona(self) -> None:
        self._afirmar_error("zona", ahora=datetime(2026, 7, 1, 18, 55))

    def test_escaneo_sin_resultado(self) -> None:
        self._afirmar_error(
            "resultado_lectura",
            escaneos=[
                {"tipo_evento": "CHECKIN", "fecha_hora_utc": "2026-07-01T17:29:00+00:00"}
            ],
        )

    def test_vuelo_que_no_corresponde_al_equipaje(self) -> None:
        equipaje = {**fila_equipaje(EQUIPAJE_DE_REFERENCIA), "vuelo_id": "VUE-0002"}
        self._afirmar_error("vuelo_id", equipaje=equipaje)

    def test_no_es_numerico(self) -> None:
        equipaje = {**fila_equipaje(EQUIPAJE_DE_REFERENCIA), "peso_kg": "diez"}
        self._afirmar_error("peso_kg", equipaje=equipaje)


if __name__ == "__main__":
    unittest.main()
