#!/usr/bin/env python3
"""Pruebas del lote offline de K-Means por vuelo (T24 · S7).

Cubren las reglas de ``S7`` (``AGENT.md`` §6.1, «K-Means queda separado») y el
protocolo del cuaderno sin credenciales
``notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb``:

- selección de ``k`` por **silueta máxima** entre ``k = 1…k_max`` con la fórmula
  del cuaderno (``k_max = min(8, n - 1, filas distintas)``) y, en empate, el
  **menor** ``k``;
- ``StandardScaler`` ajustado sobre los mismos 200 vuelos y ``KMeans``
  ``init="k-means++"``, ``n_init=50``, ``random_state=42``;
- 200 vuelos asignados, tamaños de grupo que suman 200 y silueta en rango;
- ninguna fuga del ``vuelo_id`` en la asignación ni en la etiqueta del perfil;
- el lote **no escribe archivos** salvo con ``--exportar-destino`` explícito,
  nunca dentro de ``datasets/``, nunca sobrescribiendo sin ``--forzar``, y
  ``--seco`` no escribe nunca.

Ejecución (requiere el entorno local declarado en ``api/ml/README.md``)::

    api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
"""

from __future__ import annotations

import ast
import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]
RAIZ_API = RAIZ_PRUEBAS.parent
RAIZ_REPO = RAIZ_API.parent
DIRECTORIO_ML = RAIZ_API / "ml"
if str(DIRECTORIO_ML) not in sys.path:
    sys.path.insert(0, str(DIRECTORIO_ML))

import kmeans  # noqa: E402  (módulo del lote bajo prueba)

RUTA_MODULO = DIRECTORIO_ML / "kmeans.py"
RUTA_DATOS_REALES = RAIZ_REPO / "datasets" / "derivados" / "kmeans_features.csv"
RUTA_CUADERNO = RAIZ_REPO / "notebooks" / "LATAM_Equipaje_Patrones_KMeans.ipynb"
RUTA_README = DIRECTORIO_ML / "README.md"
DIRECTORIO_DATOS = RAIZ_REPO / "datasets"


def ejecutar_cli(*argumentos: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Lanza la CLI como proceso aparte, con el intérprete de pruebas."""
    return subprocess.run(
        [sys.executable, str(RUTA_MODULO), *argumentos],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )


def fuentes_del_cuaderno() -> list[str]:
    """Devuelve el texto de las celdas de código del cuaderno, sin ejecutarlo."""
    contenido = json.loads(RUTA_CUADERNO.read_text(encoding="utf-8"))
    return [
        "".join(celda["source"])
        for celda in contenido["cells"]
        if celda["cell_type"] == "code"
    ]


class BaseKMeans(unittest.TestCase):
    """Datos reales de solo lectura y un directorio temporal por prueba."""

    def setUp(self) -> None:
        self.temporal = Path(tempfile.mkdtemp(prefix="kmeans-ml-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)

    def informe(self) -> dict:
        return kmeans.ejecutar(kmeans.cargar(RUTA_DATOS_REALES))

    def copia(self, nombre: str = "kmeans_features.csv") -> Path:
        destino = self.temporal / nombre
        shutil.copyfile(RUTA_DATOS_REALES, destino)
        return destino


class PruebaProtocoloDelCuaderno(BaseKMeans):
    """La configuración se reproduce desde el JSON del cuaderno, sin ejecutarlo."""

    def test_configuracion_coincide_con_el_cuaderno(self) -> None:
        celdas = fuentes_del_cuaderno()
        self.assertTrue(
            any(
                'KMeans(n_clusters=k, init="k-means++", n_init=50, random_state=42)'
                in celda
                for celda in celdas
            )
        )
        self.assertTrue(
            any("min(8, len(X) - 1, len(X.drop_duplicates()))" in celda for celda in celdas)
        )
        self.assertTrue(any("StandardScaler()" in celda for celda in celdas))
        self.assertTrue(any("silhouette_score(Z, modelo.labels_)" in celda for celda in celdas))
        self.assertEqual(kmeans.INIT, "k-means++")
        self.assertEqual(kmeans.N_INIT, 50)
        self.assertEqual(kmeans.SEMILLA, 42)
        self.assertEqual(kmeans.K_MAXIMO, 8)

    def test_variables_operacionales_coinciden_con_el_cuaderno(self) -> None:
        celda = next(celda for celda in fuentes_del_cuaderno() if "nombre_variable = {" in celda)
        variables = ast.literal_eval(
            "{" + celda.split("nombre_variable = {", 1)[1].split("}", 1)[0] + "}"
        )
        self.assertEqual(list(kmeans.VARIABLES), list(variables))
        self.assertEqual(list(kmeans.METADATOS), ["vuelo_id", "fecha_operacion", "mes", "franja_horaria"])
        for metadato in kmeans.METADATOS:
            self.assertNotIn(metadato, kmeans.VARIABLES)

    def test_k_max_sale_de_la_formula_del_cuaderno(self) -> None:
        self.assertEqual(self.informe()["seleccion"]["k_max"], 8)

    def test_datos_reales_tienen_una_fila_por_vuelo(self) -> None:
        datos = kmeans.cargar(RUTA_DATOS_REALES)
        self.assertEqual(len(datos), 200)
        self.assertTrue(datos["vuelo_id"].is_unique)


class PruebaDeterminismo(BaseKMeans):
    """Dos corridas producen exactamente el mismo informe."""

    def test_dos_corridas_de_la_cli_dan_la_misma_salida(self) -> None:
        primera = ejecutar_cli(cwd=self.temporal)
        segunda = ejecutar_cli(cwd=self.temporal)
        self.assertEqual(primera.returncode, 0, primera.stderr)
        self.assertEqual(segunda.returncode, 0, segunda.stderr)
        self.assertEqual(primera.stdout, segunda.stdout)
        self.assertEqual(primera.stderr, "")

    def test_dos_ejecuciones_en_proceso_dan_el_mismo_informe(self) -> None:
        self.assertEqual(self.informe(), self.informe())


class PruebaSeleccionDeK(BaseKMeans):
    """El k elegido es la silueta máxima y la selección es reproducible."""

    def test_k_elegido_es_el_maximo_de_silueta(self) -> None:
        seleccion = self.informe()["seleccion"]
        medidos = [c for c in seleccion["candidatos"] if c["silueta"] is not None]
        self.assertTrue(medidos)
        maximo = max(c["silueta"] for c in medidos)
        self.assertAlmostEqual(seleccion["silueta"], maximo, places=6)
        ganadores = [c["k"] for c in medidos if c["silueta"] == maximo]
        # En empate, el cuaderno favorece el menor k (idxmax sobre la tabla por k).
        self.assertEqual(seleccion["k"], min(ganadores))

    def test_silueta_reproducida_con_una_referencia_independiente(self) -> None:
        from sklearn.cluster import KMeans
        from sklearn.metrics import silhouette_score
        from sklearn.preprocessing import StandardScaler

        datos = kmeans.cargar(RUTA_DATOS_REALES)
        Z = StandardScaler().fit_transform(datos[list(kmeans.VARIABLES)])
        referencia = []
        for k in range(1, 9):
            modelo = KMeans(
                n_clusters=k, init="k-means++", n_init=50, random_state=42
            ).fit(Z)
            referencia.append(
                (
                    k,
                    float(modelo.inertia_),
                    float(silhouette_score(Z, modelo.labels_)) if k > 1 else None,
                )
            )
        informe = self.informe()
        observado = informe["seleccion"]["candidatos"]
        self.assertEqual([c["k"] for c in observado], [r[0] for r in referencia])
        for candidato, (_, inercia, silueta) in zip(observado, referencia):
            self.assertAlmostEqual(candidato["inercia"], inercia, places=4)
            if silueta is None:
                self.assertIsNone(candidato["silueta"])
            else:
                self.assertAlmostEqual(candidato["silueta"], silueta, places=6)
        self.assertEqual(informe["seleccion"]["k"], 2)
        self.assertAlmostEqual(informe["seleccion"]["silueta"], 0.260758, places=6)

    def test_empate_favorece_el_menor_k(self) -> None:
        candidatos = [
            kmeans.Candidato(k=1, inercia=1400.0, silueta=None),
            kmeans.Candidato(k=2, inercia=1100.0, silueta=0.25),
            kmeans.Candidato(k=3, inercia=900.0, silueta=0.25),
        ]
        self.assertEqual(kmeans.elegir_k(candidatos), 2)
        self.assertEqual(
            kmeans.elegir_k([kmeans.Candidato(k=4, inercia=1.0, silueta=0.4)]), 4
        )

    def test_silueta_siempre_en_rango(self) -> None:
        seleccion = self.informe()["seleccion"]
        for candidato in seleccion["candidatos"]:
            if candidato["silueta"] is None:
                self.assertEqual(candidato["k"], 1)
                continue
            self.assertGreaterEqual(candidato["silueta"], -1.0)
            self.assertLessEqual(candidato["silueta"], 1.0)


class PruebaAsignacionPorVuelo(BaseKMeans):
    """Cada vuelo recibe exactamente un perfil y los tamaños suman 200."""

    def test_los_200_vuelos_quedan_asignados(self) -> None:
        informe = self.informe()
        asignacion = informe["asignacion"]
        self.assertEqual(len(asignacion), 200)
        self.assertEqual(len({fila["vuelo_id"] for fila in asignacion}), 200)
        self.assertEqual(
            [fila["vuelo_id"] for fila in asignacion],
            list(kmeans.cargar(RUTA_DATOS_REALES)["vuelo_id"]),
        )
        for fila in asignacion:
            self.assertIn(fila["perfil"], {p["perfil"] for p in informe["perfiles"]})

    def test_tamanos_de_grupo_suman_200(self) -> None:
        informe = self.informe()
        perfiles = informe["perfiles"]
        self.assertEqual(len(perfiles), informe["seleccion"]["k"])
        self.assertEqual(sum(perfil["vuelos"] for perfil in perfiles), 200)
        self.assertAlmostEqual(
            sum(perfil["proporcion"] for perfil in perfiles), 1.0, places=6
        )
        del_informe = {}
        for fila in informe["asignacion"]:
            del_informe[fila["perfil"]] = del_informe.get(fila["perfil"], 0) + 1
        for perfil in perfiles:
            self.assertEqual(perfil["vuelos"], del_informe[perfil["perfil"]])

    def test_perfiles_se_ordenan_por_retraso_medio_de_llegada(self) -> None:
        perfiles = self.informe()["perfiles"]
        llegadas = [perfil["centroide"]["retraso_llegada_min"] for perfil in perfiles]
        self.assertEqual(llegadas, sorted(llegadas))
        self.assertEqual(perfiles[0]["descripcion_orden"], "Menor retraso medio")
        self.assertEqual(perfiles[-1]["descripcion_orden"], "Mayor retraso medio")


class PruebaEtiquetaDelPerfil(BaseKMeans):
    """La etiqueta se deriva de los rasgos dominantes, sin significado inventado."""

    def test_etiqueta_nombra_las_variables_dominantes_del_centroide(self) -> None:
        import pandas as pd

        datos = pd.read_csv(RUTA_DATOS_REALES, encoding="utf-8-sig")
        medias = datos[list(kmeans.VARIABLES)].mean()
        escalas = datos[list(kmeans.VARIABLES)].std(ddof=0)
        for perfil in self.informe()["perfiles"]:
            zs = {
                variable: (perfil["centroide"][variable] - medias[variable]) / escalas[variable]
                for variable in kmeans.VARIABLES
            }
            dominantes = [
                variable
                for variable, _ in sorted(
                    zs.items(), key=lambda par: (-abs(par[1]), list(kmeans.VARIABLES).index(par[0]))
                )[:2]
            ]
            for variable in dominantes:
                self.assertIn(variable, perfil["etiqueta"])
                direccion = "por encima de la media" if zs[variable] > 0 else "por debajo de la media"
                self.assertIn(direccion, perfil["etiqueta"])
            self.assertEqual(perfil["etiqueta"], perfil["etiqueta"].strip())

    def test_etiqueta_no_contiene_identificadores_ni_juicios(self) -> None:
        informe = self.informe()
        texto = " ".join(perfil["etiqueta"] for perfil in informe["perfiles"])
        self.assertNotIn("VUE-", texto)
        for vuelo in informe["asignacion"]:
            self.assertNotIn(vuelo["vuelo_id"], texto)
        for juicio in ("riesgo", "incidencia", "pérdida", "perdida", "alerta", "culpa"):
            self.assertNotIn(juicio, texto.lower())

    def test_centroide_se_presenta_en_unidades_originales(self) -> None:
        import pandas as pd

        datos = pd.read_csv(RUTA_DATOS_REALES, encoding="utf-8-sig")
        informe = self.informe()
        for perfil in informe["perfiles"]:
            subset = [
                fila
                for fila in informe["asignacion"]
                if fila["perfil"] == perfil["perfil"]
            ]
            filas = datos.loc[datos["vuelo_id"].isin([f["vuelo_id"] for f in subset])]
            for variable in kmeans.VARIABLES:
                self.assertAlmostEqual(
                    perfil["centroide"][variable],
                    float(filas[variable].mean()),
                    places=3,
                )


class PruebaSinFugaDeVueloId(BaseKMeans):
    """El identificador del vuelo nunca entra como variable del modelo."""

    def test_cambiar_el_identificador_no_cambia_la_asignacion(self) -> None:
        original = self.informe()
        ruta = self.copia()
        lineas = ruta.read_text(encoding="utf-8-sig").splitlines()
        cabecera, cuerpo = lineas[0], lineas[1:]
        renombrado = [
            ",".join([f"VUELO-RENOMBRADO-{indice:04d}", *linea.split(",")[1:]])
            for indice, linea in enumerate(cuerpo, 1)
        ]
        ruta.write_text("\n".join([cabecera, *renombrado]) + "\n", encoding="utf-8-sig")
        alterado = kmeans.ejecutar(kmeans.cargar(ruta))

        self.assertEqual(alterado["seleccion"], original["seleccion"])
        self.assertEqual(alterado["perfiles"], original["perfiles"])
        self.assertEqual(
            [(f["perfil"], f["cluster"]) for f in alterado["asignacion"]],
            [(f["perfil"], f["cluster"]) for f in original["asignacion"]],
        )
        self.assertEqual(
            [f["vuelo_id"] for f in alterado["asignacion"]],
            [linea.split(",")[0] for linea in renombrado],
        )


class PruebaExportacion(BaseKMeans):
    """Contrato de columnas del CSV y guardas de escritura."""

    def test_exporta_las_columnas_documentadas(self) -> None:
        destino = self.temporal / "perfil_vuelo.csv"
        proceso = ejecutar_cli("--exportar-destino", str(destino), cwd=self.temporal)
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        informe = json.loads(proceso.stdout)
        self.assertEqual(informe["exportacion"]["escrituras"], 1)
        self.assertEqual(informe["salida"]["archivos_escritos"], 1)
        crudo = destino.read_bytes()
        self.assertFalse(crudo.startswith(b"\xef\xbb\xbf"), "el CSV no lleva BOM")
        self.assertNotIn(b"\r\n", crudo, "el CSV usa LF")
        with destino.open(encoding="utf-8", newline="") as archivo:
            filas = list(csv.DictReader(archivo))
        with destino.open(encoding="utf-8", newline="") as archivo:
            cabecera = next(csv.reader(archivo))
        self.assertEqual(tuple(cabecera), kmeans.COLUMNAS_EXPORTACION)
        self.assertEqual(len(filas), 200)
        por_vuelo = {fila["vuelo_id"]: fila for fila in informe["asignacion"]}
        for fila in filas:
            asignada = por_vuelo[fila["vuelo_id"]]
            self.assertEqual(int(fila["perfil"]), asignada["perfil"])
            self.assertEqual(int(fila["cluster"]), asignada["cluster"])
            self.assertEqual(int(fila["k"]), informe["seleccion"]["k"])
            self.assertAlmostEqual(
                float(fila["silueta"]), informe["seleccion"]["silueta"], places=6
            )
            etiqueta = next(
                p["etiqueta"]
                for p in informe["perfiles"]
                if p["perfil"] == asignada["perfil"]
            )
            self.assertEqual(fila["etiqueta"], etiqueta)
            self.assertTrue(fila["protocolo"])

    def test_el_contrato_de_columnas_esta_documentado(self) -> None:
        texto = RUTA_README.read_text(encoding="utf-8")
        for columna in kmeans.COLUMNAS_EXPORTACION:
            self.assertIn(f"`{columna}`", texto, columna)
        for token in (
            "api/ml/.venv/bin/python api/ml/kmeans.py",
            "--seco",
            "--exportar-destino",
            "--forzar",
        ):
            self.assertIn(token, texto, token)

    def test_rechaza_sobrescribir_sin_forzar(self) -> None:
        destino = self.temporal / "existente.csv"
        destino.write_text("contenido previo\n", encoding="utf-8")
        proceso = ejecutar_cli("--exportar-destino", str(destino), cwd=self.temporal)
        self.assertEqual(proceso.returncode, 2)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("--forzar", proceso.stderr)
        self.assertEqual(destino.read_text(encoding="utf-8"), "contenido previo\n")

    def test_forzar_sobrescribe(self) -> None:
        destino = self.temporal / "existente.csv"
        destino.write_text("contenido previo\n", encoding="utf-8")
        proceso = ejecutar_cli(
            "--exportar-destino", str(destino), "--forzar", cwd=self.temporal
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        cabeza = destino.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(cabeza, ",".join(kmeans.COLUMNAS_EXPORTACION))

    def test_seco_no_escribe_archivos(self) -> None:
        destino = self.temporal / "no_debe_existir.csv"
        proceso = ejecutar_cli(
            "--seco", "--exportar-destino", str(destino), cwd=self.temporal
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertFalse(destino.exists())
        informe = json.loads(proceso.stdout)
        self.assertEqual(informe["exportacion"]["escrituras"], 0)
        self.assertEqual(informe["salida"]["archivos_escritos"], 0)
        self.assertEqual(informe["seleccion"]["k"], 2)

    def test_sin_exportar_nunca_escribe(self) -> None:
        antes = sorted(p.name for p in self.temporal.iterdir())
        proceso = ejecutar_cli(cwd=self.temporal)
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(sorted(p.name for p in self.temporal.iterdir()), antes)
        informe = json.loads(proceso.stdout)
        self.assertIsNone(informe["exportacion"]["destino"])
        self.assertEqual(informe["exportacion"]["escrituras"], 0)

    def test_la_guarda_rechaza_rutas_dentro_de_datasets(self) -> None:
        datos = self.temporal / "datasets"
        datos.mkdir()
        for ruta in (
            datos / "perfil_vuelo.csv",
            datos / "derivados" / "perfil_vuelo.csv",
            datos / "derivados" / ".." / "derivados" / "perfil_vuelo.csv",
        ):
            with self.assertRaises(kmeans.ErrorDestino) as contexto:
                kmeans.validar_destino(ruta, forzar=True, directorio_datos=datos)
            self.assertIn("datasets", str(contexto.exception))
            self.assertFalse(ruta.exists())
        with self.assertRaises(kmeans.ErrorDestino):
            kmeans.validar_destino(DIRECTORIO_DATOS / "x.csv", forzar=True)
        self.assertFalse((DIRECTORIO_DATOS / "x.csv").exists())

    def test_la_cli_no_escribe_en_el_datasets_del_repositorio(self) -> None:
        # La ruta señalada está dentro de datasets/ y su padre es un archivo: ni
        # siquiera una guarda rota podría crear nada ahí; la CLI debe negarse
        # antes, con el mismo código que un uso inválido.
        destino = DIRECTORIO_DATOS / "diccionario_datos_LATAM_Equipaje.xlsm" / "perfil.csv"
        proceso = ejecutar_cli(
            "--exportar-destino", str(destino), "--forzar", cwd=self.temporal
        )
        self.assertEqual(proceso.returncode, 2)
        self.assertIn("datasets", proceso.stderr)
        self.assertFalse(destino.exists())

    def test_rechaza_un_directorio_padre_inexistente(self) -> None:
        destino = self.temporal / "sin" / "carpeta" / "perfil.csv"
        proceso = ejecutar_cli("--exportar-destino", str(destino), cwd=self.temporal)
        self.assertEqual(proceso.returncode, 2)
        self.assertIn("directorio", proceso.stderr.lower())
        self.assertFalse(destino.exists())


class PruebaDatosMalformados(BaseKMeans):
    """Un CSV que viola el contrato detiene el lote con error explícito."""

    CABECERA = (
        "vuelo_id",
        "fecha_operacion",
        "mes",
        "franja_horaria",
        "cantidad_equipajes",
        "retraso_salida_min",
        "retraso_llegada_min",
        "tasa_sin_clasificacion_pct",
        "tasa_sin_carga_pct",
        "tasa_sin_faja_pct",
        "tiempo_medio_faja_min",
    )

    def _escribir(self, filas, cabecera=None) -> Path:
        destino = self.temporal / "variante.csv"
        cabecera = self.CABECERA if cabecera is None else cabecera
        with destino.open("w", encoding="utf-8-sig", newline="") as archivo:
            archivo.write(",".join(cabecera) + "\n")
            for fila in filas:
                archivo.write(",".join(str(fila[columna]) for columna in cabecera) + "\n")
        return destino

    def _filas(self, cantidad: int = 6) -> list[dict[str, object]]:
        filas = []
        for indice in range(cantidad):
            filas.append(
                {
                    "vuelo_id": f"VUE-{9000 + indice:04d}",
                    "fecha_operacion": f"2026-07-{indice + 1:02d}",
                    "mes": 7,
                    "franja_horaria": ("Mañana", "Tarde", "Noche")[indice % 3],
                    "cantidad_equipajes": 40 + 3 * indice,
                    "retraso_salida_min": 2 * indice,
                    "retraso_llegada_min": 3 * indice,
                    "tasa_sin_clasificacion_pct": "0.0",
                    "tasa_sin_carga_pct": 1.5 * indice,
                    "tasa_sin_faja_pct": 2.0 * (indice % 4),
                    "tiempo_medio_faja_min": 50.0 + indice,
                }
            )
        return filas

    def _afirmar_error(self, ruta: Path, fragmento: str) -> None:
        with self.assertRaises(kmeans.ErrorDatosKMeans) as contexto:
            kmeans.cargar(ruta)
        self.assertIn(fragmento, str(contexto.exception))
        proceso = ejecutar_cli("--datos", str(ruta), cwd=self.temporal)
        self.assertEqual(proceso.returncode, 2)
        self.assertEqual(proceso.stdout, "")
        self.assertIn(fragmento, proceso.stderr)

    def test_columna_faltante(self) -> None:
        cabecera = tuple(c for c in self.CABECERA if c != "retraso_llegada_min")
        ruta = self._escribir(self._filas(), cabecera)
        self._afirmar_error(ruta, "Faltan columnas en kmeans_features.csv: retraso_llegada_min")

    def test_vuelo_duplicado(self) -> None:
        filas = self._filas()
        filas[1]["vuelo_id"] = filas[0]["vuelo_id"]
        self._afirmar_error(self._escribir(filas), "vuelo_id debe ser único")

    def test_valor_no_numerico(self) -> None:
        filas = self._filas()
        filas[0]["retraso_salida_min"] = "n/d"
        self._afirmar_error(self._escribir(filas), "valores numéricos finitos")

    def test_tasa_fuera_de_rango(self) -> None:
        filas = self._filas()
        filas[0]["tasa_sin_carga_pct"] = 140
        self._afirmar_error(self._escribir(filas), "entre 0 y 100")

    def test_fecha_invalida(self) -> None:
        filas = self._filas()
        filas[0]["fecha_operacion"] = "no-es-fecha"
        self._afirmar_error(self._escribir(filas), "fecha_operacion no es una fecha ISO-8601 válida")

    def test_menos_de_tres_vuelos_o_un_solo_perfil(self) -> None:
        filas = self._filas(3)
        for fila in filas:
            for variable in kmeans.VARIABLES:
                fila[variable] = 1
        self._afirmar_error(
            self._escribir(filas),
            "Se necesitan al menos tres vuelos y dos perfiles distintos",
        )

    def test_archivo_inexistente(self) -> None:
        self._afirmar_error(self.temporal / "no-existe.csv", "No existe el archivo de datos")


if __name__ == "__main__":
    unittest.main()
