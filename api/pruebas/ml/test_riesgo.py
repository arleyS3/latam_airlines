#!/usr/bin/env python3
"""Pruebas del puntaje de riesgo SVM del Centinela (T16 · S7-S8).

Cubren las reglas de ``S7``/``AGENT.md`` §6.1 que este primer corte local
reproduce desde ``datasets/derivados/ml_features.csv``:

- SVM RBF con ``C=0.1`` y ``class_weight="balanced"``, exactamente la
  configuración del cuaderno predictivo;
- preprocesamiento y ajuste **solo** con la partición ``entrenamiento``;
- umbral por **F2 máxima en validación**, con la regla de desempate del
  cuaderno (en empate, el umbral más alto) y sin mirar prueba;
- inferencia de márgenes **solo** en la partición ``prueba`` de reserva;
- validación de partición temporal y vuelos disjuntos, con parada explícita
  ante datos malformados;
- ninguna etiqueta entre las predictoras ni en la salida pública, y ningún
  puntaje por fila, blob de modelo o volcado de puntajes;
- la materialización y el corte ``disponible_desde`` quedan diferidos: no se
  fabrica un corte de disponibilidad.

Ejecución (requiere el entorno local declarado en ``api/ml/README.md``)::

    api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]
RAIZ_API = RAIZ_PRUEBAS.parent
DIRECTORIO_ML = RAIZ_API / "ml"
if str(DIRECTORIO_ML) not in sys.path:
    sys.path.insert(0, str(DIRECTORIO_ML))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import referencia  # noqa: E402  (módulo hermano del directorio de pruebas)
import soporte  # noqa: E402
import riesgo  # noqa: E402


class BaseRiesgo(unittest.TestCase):
    """Prepara un ``ml_features.csv`` sintético fuera del árbol de trabajo."""

    def setUp(self) -> None:
        self.temporal = Path(tempfile.mkdtemp(prefix="riesgo-ml-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)
        self.ruta = soporte.escribir_csv(
            self.temporal / "ml_features.csv", soporte.filas_sinteticas()
        )

    def escribir(self, filas, nombre: str = "variante.csv", cabecera=None) -> Path:
        cabecera = soporte.CABECERA if cabecera is None else cabecera
        return soporte.escribir_csv(self.temporal / nombre, filas, cabecera)

    def datos(self):
        return riesgo.cargar(self.ruta)


class PruebaConfiguracionDelCuaderno(BaseRiesgo):
    """La configuración se reproduce desde el JSON del cuaderno, sin ejecutarlo."""

    def test_predictoras_coinciden_con_el_cuaderno(self) -> None:
        fuentes = soporte.fuentes_del_cuaderno()
        celda = next(fuente for fuente in fuentes if "NUMERICAS = [" in fuente)
        numericas = ast.literal_eval(re.search(r"NUMERICAS = (\[.*?\])", celda, re.S).group(1))
        categoricas = ast.literal_eval(
            re.search(r"CATEGORICAS = (\[.*?\])", celda, re.S).group(1)
        )
        self.assertEqual(list(riesgo.NUMERICAS), numericas)
        self.assertEqual(list(riesgo.CATEGORICAS), categoricas)
        self.assertEqual(list(riesgo.PREDICTORAS), numericas + categoricas)

    def test_configuracion_svm_y_umbral_aparecen_en_el_cuaderno(self) -> None:
        fuentes = soporte.fuentes_del_cuaderno()
        self.assertTrue(any("SVC(kernel=\"rbf\", class_weight=\"balanced\"" in f for f in fuentes))
        self.assertTrue(any('"C": [0.1, 1, 10]' in f for f in fuentes))
        self.assertTrue(any("SimpleImputer(strategy=\"median\")" in f for f in fuentes))
        self.assertTrue(any("StandardScaler()" in f for f in fuentes))
        self.assertTrue(any("SimpleImputer(strategy=\"most_frequent\")" in f for f in fuentes))
        self.assertTrue(
            any(
                'OneHotEncoder(handle_unknown="ignore", sparse_output=False)' in f
                for f in fuentes
            )
        )
        self.assertTrue(any("precision_recall_curve(y, puntajes)" in f for f in fuentes))
        self.assertTrue(any("umbrales[empates[-1]]" in f for f in fuentes))
        self.assertTrue(any("atol=1e-12" in f for f in fuentes))

    def test_cuaderno_predictivo_no_contiene_credenciales(self) -> None:
        texto = soporte.RUTA_CUADERNO.read_text(encoding="utf-8").lower()
        for marcador in ("api_key", "apikey", "openai", "bearer ", "secret"):
            self.assertNotIn(marcador, texto)


class PruebaParticiones(BaseRiesgo):
    """Partición temporal, vuelos disjuntos y etiquetas fuera de las predictoras."""

    def test_datos_reales_respetan_particion_temporal_y_vuelos_disjuntos(self) -> None:
        datos = riesgo.cargar(soporte.RUTA_DATOS_REALES)
        partes = riesgo.validar(datos)
        self.assertEqual(set(partes), set(riesgo.PARTICIONES))
        self.assertEqual(sum(len(parte) for parte in partes.values()), 10_000)
        vuelos = [set(parte["vuelo_id"]) for parte in partes.values()]
        self.assertFalse(vuelos[0] & vuelos[1])
        self.assertFalse(vuelos[1] & vuelos[2])
        self.assertFalse(vuelos[0] & vuelos[2])
        for anterior, siguiente in zip(riesgo.PARTICIONES, riesgo.PARTICIONES[1:]):
            self.assertLess(
                partes[anterior]["fecha_corte_utc"].max(),
                partes[siguiente]["fecha_corte_utc"].min(),
            )

    def test_etiqueta_y_metadatos_quedan_fuera_de_las_predictoras(self) -> None:
        self.assertNotIn(riesgo.OBJETIVO, riesgo.PREDICTORAS)
        for metadato in riesgo.METADATOS:
            self.assertNotIn(metadato, riesgo.PREDICTORAS)

    def test_modelo_declara_la_configuracion_del_cuaderno(self) -> None:
        modelo = riesgo.construir_modelo()
        estimador = modelo.named_steps["modelo"]
        self.assertEqual(estimador.kernel, "rbf")
        self.assertAlmostEqual(estimador.C, 0.1)
        self.assertEqual(estimador.class_weight, "balanced")


class PruebaUmbralF2(BaseRiesgo):
    """Umbral por F2 en validación y regla de desempate del cuaderno."""

    def test_desempate_elige_el_umbral_mas_alto(self) -> None:
        etiquetas = [0, 1, 0, 0, 1, 0, 1, 0, 0]
        puntajes = [0.17, 0.98, 0.54, 0.49, 0.04, 0.76, 0.79, 0.72, 0.46]
        umbral, f2 = riesgo.umbral_f2(etiquetas, puntajes)
        # La F2 máxima se alcanza en 0.04 y en 0.79; el cuaderno emite menos
        # alertas, así que elige 0.79.
        self.assertAlmostEqual(umbral, 0.79)
        self.assertAlmostEqual(umbral, referencia.umbral_f2_referencia(etiquetas, puntajes))
        self.assertAlmostEqual(f2, referencia.f2_maxima_referencia(etiquetas, puntajes))

    def test_coincide_con_la_referencia_por_fuerza_bruta(self) -> None:
        import numpy as np

        generador = np.random.default_rng(42)
        for _ in range(25):
            tamano = int(generador.integers(4, 30))
            etiquetas = generador.integers(0, 2, tamano)
            if len(set(etiquetas.tolist())) < 2:
                continue
            puntajes = np.round(generador.random(tamano), 3)
            umbral, f2 = riesgo.umbral_f2(etiquetas, puntajes)
            self.assertAlmostEqual(
                umbral,
                referencia.umbral_f2_referencia(etiquetas.tolist(), puntajes.tolist()),
            )
            self.assertAlmostEqual(
                f2, referencia.f2_maxima_referencia(etiquetas.tolist(), puntajes.tolist())
            )


class PruebaAislamiento(BaseRiesgo):
    """Entrenamiento, umbral e inferencia ven solo su propia partición."""

    def test_prueba_no_influye_en_el_ajuste_ni_en_el_umbral(self) -> None:
        base = riesgo.ejecutar(self.datos())
        datos = self.datos()
        mascara = datos["particion"] == "prueba"
        datos.loc[mascara, "anticipacion_checkin_min"] += 500
        datos.loc[mascara, "peso_kg"] *= 3
        datos.loc[mascara, "tipo_equipaje"] = "CategoríaNoVista"
        datos.loc[mascara, riesgo.OBJETIVO] = 1 - datos.loc[mascara, riesgo.OBJETIVO]
        alterado = riesgo.ejecutar(datos)
        self.assertEqual(alterado["validacion"], base["validacion"])
        self.assertEqual(alterado["particiones"], base["particiones"])
        self.assertNotEqual(alterado["prueba"], base["prueba"])

    def test_validacion_no_entra_en_el_ajuste(self) -> None:
        base = riesgo.ejecutar(self.datos())
        datos = self.datos()
        mascara = datos["particion"] == "validacion"
        datos.loc[mascara, "peso_kg"] += 40
        datos.loc[mascara, "minutos_desde_ultimo_escaneo"] *= 4
        alterado = riesgo.ejecutar(datos)
        # El modelo se ajustó solo con entrenamiento: los márgenes de prueba no
        # cambian, aunque el umbral (que sí sale de validación) sí puede cambiar.
        self.assertEqual(alterado["prueba"], base["prueba"])
        self.assertNotEqual(alterado["validacion"], base["validacion"])

    def test_etiquetas_de_prueba_no_cambian_el_umbral(self) -> None:
        base = riesgo.ejecutar(self.datos())
        datos = self.datos()
        mascara = datos["particion"] == "prueba"
        datos.loc[mascara, riesgo.OBJETIVO] = 1 - datos.loc[mascara, riesgo.OBJETIVO]
        informe = riesgo.ejecutar(datos)
        self.assertEqual(informe["validacion"], base["validacion"])
        self.assertEqual(informe["prueba"], base["prueba"])

    def test_solo_prueba_produce_margenes_y_la_salida_es_agregada(self) -> None:
        informe = riesgo.ejecutar(self.datos())
        partes = riesgo.validar(self.datos())
        self.assertEqual(informe["prueba"]["maletas"], len(partes["prueba"]))
        self.assertLessEqual(informe["prueba"]["margen_min"], informe["prueba"]["margen_max"])
        texto = json.dumps(informe, ensure_ascii=False)
        for prohibido in (riesgo.OBJETIVO, "equipaje_id", "BAG-"):
            self.assertNotIn(prohibido, texto)
        self.assertNotIn("margenes_validacion", texto)
        self.assertNotIn("margenes_entrenamiento", texto)
        self.assertEqual(informe["servicio"]["materializacion"], "diferida")
        self.assertNotIn(riesgo.DISPONIBLE_DESDE, riesgo.PREDICTORAS)

    def test_dos_ejecuciones_dan_el_mismo_informe(self) -> None:
        self.assertEqual(riesgo.ejecutar(self.datos()), riesgo.ejecutar(self.datos()))


class PruebaDatosMalformados(BaseRiesgo):
    """Datos malformados detienen el lote con un error explícito."""

    def _variante(self, mutar, nombre: str) -> Path:
        filas = soporte.filas_sinteticas()
        mutar(filas)
        return self.escribir(filas, nombre)

    def _afirmar_error(self, ruta: Path, fragmento: str) -> None:
        with self.assertRaises(riesgo.ErrorDatosRiesgo) as contexto:
            riesgo.cargar(ruta)
        self.assertIn(fragmento, str(contexto.exception))

    def test_columna_faltante(self) -> None:
        cabecera = tuple(c for c in soporte.CABECERA if c != "peso_kg")
        ruta = self.escribir(soporte.filas_sinteticas(), "sin_peso.csv", cabecera)
        self._afirmar_error(ruta, "Faltan columnas en ml_features.csv: peso_kg")

    def test_equipaje_duplicado(self) -> None:
        def mutar(filas):
            filas[1]["equipaje_id"] = filas[0]["equipaje_id"]

        self._afirmar_error(
            self._variante(mutar, "duplicado.csv"),
            "cada equipaje debe aparecer una sola vez",
        )

    def test_etiqueta_no_binaria(self) -> None:
        def mutar(filas):
            filas[0]["incidencia_final"] = "2"

        self._afirmar_error(
            self._variante(mutar, "etiqueta.csv"),
            "incidencia_final debe tener las dos clases binarias 0 y 1",
        )

    def test_particion_desconocida(self) -> None:
        def mutar(filas):
            filas[0]["particion"] = "prueba_extra"

        self._afirmar_error(
            self._variante(mutar, "particion.csv"),
            "Se requieren las particiones entrenamiento, validacion y prueba",
        )

    def test_vuelo_en_dos_particiones(self) -> None:
        def mutar(filas):
            filas[-1]["vuelo_id"] = filas[0]["vuelo_id"]

        self._afirmar_error(
            self._variante(mutar, "vuelo.csv"),
            "Hay vuelos repartidos entre varias particiones",
        )

    def test_particion_con_una_sola_clase(self) -> None:
        def mutar(filas):
            for fila in filas:
                if fila["particion"] == "prueba":
                    fila["incidencia_final"] = "0"

        self._afirmar_error(
            self._variante(mutar, "clase.csv"),
            "Cada partición debe contener ambas clases",
        )

    def test_periodos_superpuestos(self) -> None:
        def mutar(filas):
            for fila in filas:
                if fila["particion"] == "validacion":
                    fila["fecha_corte_utc"] = "2026-01-05T12:00:00+00:00"

        self._afirmar_error(
            self._variante(mutar, "fechas.csv"),
            "Los periodos de las particiones se superponen",
        )

    def test_fecha_invalida(self) -> None:
        def mutar(filas):
            filas[0]["fecha_corte_utc"] = "no-es-fecha"

        self._afirmar_error(
            self._variante(mutar, "fecha_invalida.csv"),
            "fecha_corte_utc no es una fecha ISO-8601 válida",
        )


class PruebaCli(BaseRiesgo):
    """La CLI informa por stdout y no escribe blobs, dumps ni archivos."""

    def test_cli_imprime_informe_y_no_escribe_archivos(self) -> None:
        antes = sorted(p.name for p in self.temporal.iterdir())
        proceso = soporte.ejecutar_cli(
            "--datos", str(self.ruta), cwd=self.temporal
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        informe = json.loads(proceso.stdout)
        self.assertEqual(informe["modelo"]["C"], 0.1)
        self.assertEqual(informe["modelo"]["kernel"], "rbf")
        self.assertIn("umbral", informe["validacion"])
        self.assertEqual(sorted(p.name for p in self.temporal.iterdir()), antes)
        self.assertNotIn("BAG-", proceso.stdout)
        self.assertNotIn(riesgo.OBJETIVO, proceso.stdout)

    def test_cli_falla_sin_salida_parcial_con_datos_malformados(self) -> None:
        cabecera = tuple(c for c in soporte.CABECERA if c != "peso_kg")
        ruta = self.escribir(soporte.filas_sinteticas(), "roto.csv", cabecera)
        proceso = soporte.ejecutar_cli("--datos", str(ruta), cwd=self.temporal)
        self.assertNotEqual(proceso.returncode, 0)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("peso_kg", proceso.stderr)


if __name__ == "__main__":
    unittest.main()
