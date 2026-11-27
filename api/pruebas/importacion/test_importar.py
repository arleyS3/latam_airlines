#!/usr/bin/env python3
"""Pruebas de comportamiento del importador idempotente (T04 · S6).

Cubren las reglas verificables de ``S6`` / ``AGENT.md`` §7.2 y §7.3, con el
driver que fija ``AGENT.md`` §3 (psycopg 3 y ``DATABASE_URL``):

- ``--seco`` imprime el plan de los siete archivos de ``base/`` y ``busqueda/``
  en el orden que respeta las claves foráneas y no abre ninguna conexión; con
  ``--incluir-alertas`` el plan crece con ``agentes/alertas.csv`` y, tras ella,
  ``agentes/consultas.csv`` (la historia del Copiloto, T1);
- ``--verificar`` solo lee y reproduce los conteos de §7.3 **y sus desgloses**
  (estados de incidencia, ruta `SCL → LIM`, lecturas confirmadas y aeropuerto
  de los casos): una distribución distinta con el total intacto también falla;
- el preflight (cabecera, campos, clave vacía o duplicada, archivo ausente)
  falla antes de conectar y sin resumen de lote, distinto de un fallo de
  transacción, que sí informa el archivo y cierra en ``estado=detenido``;
- el hash canónico elimina el BOM UTF-8, normaliza a LF y no depende del orden
  de las filas, así que es estable entre máquinas;
- cada archivo se carga en una transacción: repetir el mismo hash informa
  ``filas_nuevas=0`` sin escribir, y un fallo de validación revierte ese archivo
  completo dejando ``lote_importacion`` intacto;
- ``agentes/consultas.csv`` carga las 200 consultas históricas en
  ``public.consulta`` con sus ocho columnas, sin reclamar claves de
  ``consulta_idempotencia`` (la historia no es una petición reintentable), y
  ``--verificar`` cuenta sus 200 filas y su reparto 100/100 por tipo;
- la conexión llega solo por ``DATABASE_URL`` (nunca por argumentos) y los
  mensajes de error no filtran la cadena de conexión;
- ``datasets/`` es de solo lectura: el importador nunca modifica los CSV.

Ejecución (entorno local del proyecto, ver ``api/datos/README.md``)::

    python3 -m unittest discover -s api/pruebas/importacion -v

Las pruebas que necesitan base usan un Postgres 16 desechable en Docker,
publicado solo en 127.0.0.1; si no está disponible, se omiten con motivo
explícito.
"""

from __future__ import annotations

import csv
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pg_local import MIGRACIONES_AGENTES, PostgresLocal

RAIZ = Path(__file__).resolve().parents[3]
IMPORTADOR = RAIZ / "api" / "datos" / "importar.py"
DATASETS = RAIZ / "datasets"
PYTHON_PROYECTO = RAIZ / "api" / "datos" / ".venv" / "bin" / "python"

# Conexión imposible: si el modo intentara abrirla, fallaría.
DSN_IMPOSIBLE = "postgresql://postgres@127.0.0.1:1/no_existe?connect_timeout=1"

# Los siete archivos de esta unidad, en el orden de §7.2 (vuelo → equipaje →
# nodo → conexion → evento_escaneo → incidencia → caso_busqueda).
ARCHIVOS = (
    ("base/vuelos.csv", "vuelo", 200),
    ("base/equipajes.csv", "equipaje", 10_000),
    ("busqueda/nodos.csv", "nodo", 14),
    ("busqueda/conexiones.csv", "conexion", 32),
    ("base/eventos_escaneo.csv", "evento_escaneo", 58_545),
    ("base/incidencias.csv", "incidencia", 318),
    ("busqueda/casos_busqueda.csv", "caso_busqueda", 30),
)

# Controles de paridad de §7.3 que cubren estos siete archivos.
PARIDAD = {
    "vuelo": 200,
    "equipaje": 10_000,
    "evento_escaneo": 58_545,
    "incidencia": 318,
    "nodo": 14,
    "conexion_activa": 32,
    "caso_busqueda": 30,
}

FILAS_TOTALES = sum(filas for _, _, filas in ARCHIVOS)

# Octavo archivo opcional (T07 · S6): las alertas reales de la rampa, cargadas
# después de `caso_busqueda` solo con `--incluir-alertas`. Por omisión el
# importador publica los siete archivos de siempre.
ARCHIVO_ALERTA = ("agentes/alertas.csv", "alerta", 30)
ARCHIVOS_CON_ALERTAS = (*ARCHIVOS, ARCHIVO_ALERTA)
FILAS_CON_ALERTAS = FILAS_TOTALES + ARCHIVO_ALERTA[2]

# Controles y desgloses de §7.3 para las alertas: se cuentan sobre la tabla
# `alerta` (no sobre los casos), así que un caso de más no los satisface.
PARIDAD_ALERTA = {"alerta": 30}
DESGLOSE_ALERTA = {"alerta_scl": 20, "alerta_lim": 10}

# Novena carga de la misma corrida opt-in (T1 · S1): la historia del Copiloto.
# Va después de `alerta` porque su FK compuesta `(alerta_id, equipaje_id)` exige
# la alerta ya cargada; sus otras dependencias (`equipaje`) ya están entre los
# siete de §7.2, pero `alerta` es opt-in y por eso acompaña a esa bandera.
ARCHIVO_CONSULTA = ("agentes/consultas.csv", "consulta", 200)
ARCHIVOS_CON_AGENTES = (*ARCHIVOS_CON_ALERTAS, ARCHIVO_CONSULTA)
FILAS_CON_AGENTES = FILAS_CON_ALERTAS + ARCHIVO_CONSULTA[2]

# §7.3: 200 consultas, 100 `CONSULTA_ESTADO` y 100 `SEGUIMIENTO_ALERTA`. Se
# cuentan sobre `public.consulta`, no sobre las alertas que las originan.
PARIDAD_AGENTES = {**PARIDAD_ALERTA, "consulta": 200}
DESGLOSE_AGENTES = {
    **DESGLOSE_ALERTA,
    "consulta_estado": 100,
    "consulta_seguimiento": 100,
}

# Desgloses de §7.3 sobre las mismas siete tablas: el total puede quedar igual y
# la distribución cambiar (estados de incidencia, ruta de los vuelos, lecturas
# confirmadas y aeropuerto de los casos de búsqueda).
DESGLOSE = {
    "incidencia_en_investigacion": 110,
    "incidencia_resuelta": 208,
    "vuelo_scl_lim": 200,
    "evento_confirmado": 58_545,
    "caso_busqueda_scl": 20,
    "caso_busqueda_lim": 10,
}


def python_del_importador() -> str:
    """Intérprete del entorno local que tiene psycopg 3 (único driver permitido)."""
    if not PYTHON_PROYECTO.is_file():
        raise unittest.SkipTest(
            f"falta el entorno local {PYTHON_PROYECTO} con psycopg 3 "
            "(ver api/datos/README.md; no se instala nada global)"
        )
    comprobacion = subprocess.run(
        [str(PYTHON_PROYECTO), "-c", "import psycopg"],
        capture_output=True, text=True, timeout=120,
    )
    if comprobacion.returncode != 0:
        raise unittest.SkipTest("el entorno local del proyecto no tiene psycopg 3")
    return str(PYTHON_PROYECTO)


def entorno_sin_dsn(**extra: str) -> dict[str, str]:
    entorno = {clave: valor for clave, valor in os.environ.items() if clave != "DATABASE_URL"}
    entorno.update(extra)
    return entorno


def correr(argumentos: list[str], *, directorio: Path = DATASETS,
           entorno: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    comando = [python_del_importador(), str(IMPORTADOR),
               "--directorio", str(directorio), *argumentos]
    return subprocess.run(
        comando,
        capture_output=True,
        text=True,
        timeout=600,
        cwd=RAIZ,
        env=entorno_sin_dsn(**(entorno or {})),
    )


def sha256(ruta: Path) -> str:
    return hashlib.sha256(ruta.read_bytes()).hexdigest()


def hash_canonico_esperado(ruta: Path) -> str:
    """SHA-256 de la forma canónica de §7.2 (sin BOM, LF, filas ordenadas)."""
    texto = ruta.read_bytes().decode("utf-8-sig")
    cabecera, *datos = texto.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    datos = sorted(linea for linea in datos if linea)
    return hashlib.sha256(
        ("\n".join([cabecera, *datos]) + "\n").encode("utf-8")
    ).hexdigest()


def lineas_del_plan(directorio: Path, archivos) -> list[str]:
    return [
        f"seco | {archivo} | tabla=public.{tabla} | filas={filas} | "
        f"hash={hash_canonico_esperado(directorio / archivo)}"
        for archivo, tabla, filas in archivos
    ]


def lineas_del_lote(directorio: Path, archivos) -> list[str]:
    """Líneas `lote` de una primera carga completa, en el orden de §7.2."""
    return [
        f"lote | {archivo} | tabla=public.{tabla} | filas={filas} | "
        f"filas_nuevas={filas} | estado=nuevo | "
        f"hash={hash_canonico_esperado(directorio / archivo)}"
        for archivo, tabla, filas in archivos
    ]


def lineas_de_verificacion(controles: dict[str, int],
                           desgloses: dict[str, int]) -> list[str]:
    return [
        f"verificar | {nombre} | csv={filas} | db={filas} | esperado={filas} | estado=ok"
        for nombre, filas in controles.items()
    ] + [
        f"desglose | {nombre} | csv={filas} | db={filas} | esperado={filas} | estado=ok"
        for nombre, filas in desgloses.items()
    ] + [
        f"verificar | controles={len(controles)} | desglose={len(desgloses)} | estado=ok"
    ]


def huellas_de_los_dataset() -> dict[str, str]:
    return {str(ruta.relative_to(DATASETS)): sha256(ruta) for ruta in DATASETS.rglob("*.csv")}


def filas_del_csv(ruta: Path) -> list[str]:
    return ruta.read_text(encoding="utf-8-sig").splitlines()


class PruebaPlanSinBase(unittest.TestCase):
    """El plan y el hash canónico no necesitan base: se prueban sin Docker."""

    @classmethod
    def setUpClass(cls):
        python_del_importador()

    def lineas(self, proceso: subprocess.CompletedProcess) -> list[str]:
        return proceso.stdout.splitlines()

    def test_ayuda_documenta_los_modos_y_la_conexion_por_entorno(self):
        proceso = subprocess.run(
            [python_del_importador(), str(IMPORTADOR), "--help"],
            capture_output=True, text=True, timeout=120, cwd=RAIZ,
            env=entorno_sin_dsn(),
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertIn("--seco", proceso.stdout)
        self.assertIn("--verificar", proceso.stdout)
        self.assertIn("DATABASE_URL", proceso.stdout)
        # La cadena de conexión no se acepta por argumentos ni se documenta allí.
        self.assertNotIn("--dsn", proceso.stdout)
        self.assertNotIn("--psql", proceso.stdout)

    def test_seco_lista_siete_archivos_en_orden_de_fk_y_no_abre_conexion(self):
        proceso = correr(["--seco"], entorno={"DATABASE_URL": DSN_IMPOSIBLE})
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")

        lineas = self.lineas(proceso)
        self.assertEqual(len(lineas), len(ARCHIVOS) + 1, lineas)
        for linea, (archivo, tabla, filas) in zip(lineas, ARCHIVOS):
            partes = linea.split(" | ")
            self.assertEqual(partes[0], "seco", linea)
            self.assertEqual(partes[1], archivo, linea)
            self.assertEqual(partes[2], f"tabla=public.{tabla}", linea)
            self.assertEqual(partes[3], f"filas={filas}", linea)
            self.assertEqual(filas, len(filas_del_csv(DATASETS / archivo)) - 1, archivo)
            self.assertRegex(partes[4], r"^hash=[0-9a-f]{64}$", linea)
        self.assertEqual(
            lineas[-1], f"seco | archivos={len(ARCHIVOS)} | filas={FILAS_TOTALES} | escritura=ninguna"
        )

    def test_la_ayuda_documenta_la_bandera_opcional_de_alertas(self):
        proceso = subprocess.run(
            [python_del_importador(), str(IMPORTADOR), "--help"],
            capture_output=True, text=True, timeout=120, cwd=RAIZ,
            env=entorno_sin_dsn(),
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertIn("--incluir-alertas", proceso.stdout)
        # La bandera no desplaza a los modos ni acepta la conexión por argumento.
        self.assertNotIn("--dsn", proceso.stdout)
        self.assertNotIn("--psql", proceso.stdout)

    def test_seco_con_alertas_agrega_los_archivos_de_agentes_al_final(self):
        # Por omisión el plan publicado no cambia: siete archivos, sin alertas.
        por_omision = correr(["--seco"], entorno={"DATABASE_URL": DSN_IMPOSIBLE})
        self.assertEqual(por_omision.returncode, 0, por_omision.stderr)
        self.assertNotIn("agentes/alertas.csv", por_omision.stdout)
        self.assertEqual(
            por_omision.stdout.splitlines()[-1],
            f"seco | archivos={len(ARCHIVOS)} | filas={FILAS_TOTALES} | escritura=ninguna",
        )

        # Con la bandera, el plan exacto incluye las alertas después del caso.
        proceso = correr(["--seco", "--incluir-alertas"],
                         entorno={"DATABASE_URL": DSN_IMPOSIBLE})
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        self.assertEqual(
            proceso.stdout.splitlines(),
            [
                *lineas_del_plan(DATASETS, ARCHIVOS_CON_AGENTES),
                f"seco | archivos={len(ARCHIVOS_CON_AGENTES)}"
                f" | filas={FILAS_CON_AGENTES} | escritura=ninguna",
            ],
        )

    def test_hash_canonico_ignora_bom_crlf_y_orden_de_las_filas(self):
        referencia = correr(["--seco"], entorno={"DATABASE_URL": DSN_IMPOSIBLE})
        self.assertEqual(referencia.returncode, 0, referencia.stderr)
        huellas = {linea.split(" | ")[1]: linea.split("hash=")[1]
                   for linea in self.lineas(referencia) if ".csv |" in linea}

        with tempfile.TemporaryDirectory(prefix="latam-importacion-canon-") as temporal:
            canonico = Path(temporal) / "datasets"
            for archivo, _, _ in ARCHIVOS:
                destino = canonico / archivo
                destino.parent.mkdir(parents=True, exist_ok=True)
                texto = (DATASETS / archivo).read_bytes().decode("utf-8-sig")
                cabecera, *datos = texto.split("\n") if "\n" in texto else texto.splitlines()
                datos = [linea for linea in datos if linea]
                datos.reverse()
                destino.write_bytes(
                    ("\ufeff" + "\r\n".join([cabecera, *datos]) + "\r\n").encode("utf-8")
                )

            variante = correr(["--seco"], directorio=canonico,
                              entorno={"DATABASE_URL": DSN_IMPOSIBLE})
            self.assertEqual(variante.returncode, 0, variante.stderr)
            for linea in self.lineas(variante):
                if not linea.startswith("seco | "):
                    continue
                archivo = linea.split(" | ")[1]
                if archivo in huellas:
                    self.assertIn(f"hash={huellas[archivo]}", linea, archivo)

            nodos = canonico / "busqueda" / "nodos.csv"
            nodos.write_bytes(nodos.read_bytes().replace(b"SCL01,SCL,Recepci", b"SCL01,SCL,Recepc"))
            distinto = correr(["--seco"], directorio=canonico,
                              entorno={"DATABASE_URL": DSN_IMPOSIBLE})
            self.assertEqual(distinto.returncode, 0, distinto.stderr)
            lineas = {linea.split(" | ")[1]: linea for linea in self.lineas(distinto)
                      if linea.startswith("seco | ")}
            self.assertNotIn(f"hash={huellas['busqueda/nodos.csv']}", lineas["busqueda/nodos.csv"])
            self.assertIn(f"hash={huellas['busqueda/conexiones.csv']}",
                          lineas["busqueda/conexiones.csv"])

    def test_la_conexion_solo_llega_por_el_entorno(self):
        # Sin DATABASE_URL el modo de carga falla de forma explícita...
        sin_entorno = correr([], entorno={"DATABASE_URL": ""})
        self.assertEqual(sin_entorno.returncode, 1, sin_entorno.stdout)
        self.assertIn("DATABASE_URL", sin_entorno.stderr)

        # ...y no existe ninguna bandera para pasarla por argumentos.
        por_argumento = correr(["--dsn", DSN_IMPOSIBLE])
        self.assertEqual(por_argumento.returncode, 2, por_argumento.stdout)
        self.assertIn("unrecognized arguments", por_argumento.stderr)

    def test_el_preflight_falla_antes_de_conectar_y_sin_resumen_de_lote(self):
        temporal = Path(tempfile.mkdtemp(prefix="latam-importacion-preflight-"))
        self.addCleanup(shutil.rmtree, temporal, True)

        # 1. Clave natural duplicada: se detecta al leer, antes de cualquier conexión.
        #    El número de línea se refiere al archivo canónico (filas ordenadas):
        #    el duplicado de SCL01 cae en la línea 10 de esa forma canónica.
        duplicado = temporal / "duplicado"
        shutil.copytree(DATASETS, duplicado)
        nodos = duplicado / "busqueda" / "nodos.csv"
        lineas = nodos.read_text(encoding="utf-8-sig").splitlines()
        nodos.write_bytes(("\n".join([*lineas, lineas[1]]) + "\n").encode("utf-8"))
        proceso = correr(["--seco"], directorio=duplicado,
                         entorno={"DATABASE_URL": DSN_IMPOSIBLE})
        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertEqual(proceso.stdout, "")
        self.assertEqual(
            proceso.stderr,
            f"error | {duplicado} | línea 10: nodo_id duplicada (SCL01)\n",
        )

        # 2. Archivo ausente: tampoco hay resumen de lote ni escritura parcial.
        incompleto = temporal / "incompleto"
        for archivo, _, _ in ARCHIVOS:
            if archivo == "busqueda/conexiones.csv":
                continue
            destino = incompleto / archivo
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(DATASETS / archivo, destino)
        falta = correr([], directorio=incompleto, entorno={"DATABASE_URL": DSN_IMPOSIBLE})
        self.assertEqual(falta.returncode, 1, falta.stdout)
        self.assertEqual(falta.stdout, "")
        self.assertEqual(
            falta.stderr,
            f"error | {incompleto} | no existe {incompleto / 'busqueda' / 'conexiones.csv'}\n",
        )

    def test_el_error_no_expone_la_cadena_de_conexion(self):
        marcador = "clave-que-no-debe-aparecer-en-logs"
        dsn = f"postgresql://postgres:{marcador}@127.0.0.1:1/no_existe?connect_timeout=1"
        proceso = correr([], entorno={"DATABASE_URL": dsn})

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertIn(
            "lote | archivos=0 | filas_nuevas=0 | estado=detenido", proceso.stdout.splitlines()
        )
        self.assertTrue(proceso.stderr.startswith("error | "), proceso.stderr)
        for salida in (proceso.stdout, proceso.stderr):
            self.assertNotIn(marcador, salida)
            self.assertNotIn("postgresql://", salida)
            self.assertNotIn("127.0.0.1", salida)


class PruebaImportacionConBase(unittest.TestCase):
    """Importación real contra un Postgres desechable (una base por prueba)."""

    @classmethod
    def setUpClass(cls):
        python_del_importador()
        cls.cont = PostgresLocal()
        cls.cont.iniciar()
        cls.temporal = tempfile.mkdtemp(prefix="latam-importacion-")

    @classmethod
    def tearDownClass(cls):
        cls.cont.detener()
        shutil.rmtree(cls.temporal, ignore_errors=True)

    def setUp(self):
        self.base = self.cont.crear_base()
        self.dsn = self.cont.dsn(self.base)

    # -- utilidades -------------------------------------------------------
    def correr(self, *argumentos: str, directorio: Path = DATASETS,
               entorno: dict[str, str] | None = None):
        return correr(list(argumentos), directorio=directorio,
                      entorno={"DATABASE_URL": self.dsn, **(entorno or {})})

    def lineas_de(self, proceso: subprocess.CompletedProcess, prefijo: str) -> list[str]:
        return [linea for linea in proceso.stdout.splitlines()
                if linea.startswith(f"{prefijo} | ")]

    def estado_de(self, proceso: subprocess.CompletedProcess) -> dict[str, dict[str, str]]:
        estado = {}
        for linea in self.lineas_de(proceso, "lote"):
            if "tabla=" not in linea:
                continue
            partes = dict(trozo.split("=", 1) for trozo in linea.split(" | ")[2:] if "=" in trozo)
            estado[partes["tabla"].split(".", 1)[1]] = partes
        return estado

    def copia_de_los_dataset(self) -> Path:
        destino = Path(tempfile.mkdtemp(prefix="latam-importacion-datos-", dir=self.temporal))
        shutil.copytree(DATASETS, destino, dirs_exist_ok=True)
        self.addCleanup(shutil.rmtree, destino, True)
        return destino

    # -- casos -------------------------------------------------------------
    def test_seco_no_escribe_lotes_ni_modifica_los_csv(self):
        antes = huellas_de_los_dataset()
        proceso = self.correr("--seco")
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(len(self.lineas_de(proceso, "seco")), len(ARCHIVOS) + 1)
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), 0)
        self.assertEqual(self.cont.cuenta("vuelo", self.base), 0)
        self.assertEqual(huellas_de_los_dataset(), antes)

    def test_importa_los_siete_archivos_con_una_transaccion_por_archivo(self):
        antes = huellas_de_los_dataset()
        proceso = self.correr()
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        # La cadena de conexión nunca viaja por argumentos ni por la salida.
        self.assertNotIn(self.dsn, " ".join(proceso.args))
        self.assertNotIn(self.dsn, proceso.stdout)

        estado = self.estado_de(proceso)
        self.assertEqual(set(estado), {tabla for _, tabla, _ in ARCHIVOS})
        for archivo, tabla, filas in ARCHIVOS:
            self.assertEqual(estado[tabla]["filas_nuevas"], str(filas), archivo)
            self.assertEqual(estado[tabla]["estado"], "nuevo", archivo)
        self.assertIn(
            f"lote | archivos={len(ARCHIVOS)} | filas_nuevas={FILAS_TOTALES} | estado=completo",
            proceso.stdout.splitlines(),
        )

        # Una fila de control por archivo, con hash canónico distinto.
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS))
        self.assertEqual(
            self.cont.escalar("select count(distinct hash_sha256) from public.lote_importacion", self.base),
            str(len(ARCHIVOS)),
        )

        for _, tabla, filas in ARCHIVOS:
            self.assertEqual(self.cont.cuenta(tabla, self.base), filas, tabla)
        self.assertEqual(self.cont.cuenta("conexion", self.base, "disponible"), 32)
        self.assertEqual(huellas_de_los_dataset(), antes)

    def test_repetir_el_mismo_archivo_informa_cero_y_no_escribe(self):
        primera = self.correr()
        self.assertEqual(primera.returncode, 0, primera.stderr)
        antes = {tabla: self.cont.cuenta(tabla, self.base) for _, tabla, _ in ARCHIVOS}

        segunda = self.correr()
        self.assertEqual(segunda.returncode, 0, segunda.stderr)
        estado = self.estado_de(segunda)
        self.assertEqual(set(estado), {tabla for _, tabla, _ in ARCHIVOS})
        for archivo, tabla, _ in ARCHIVOS:
            self.assertEqual(estado[tabla]["filas_nuevas"], "0", archivo)
            self.assertEqual(estado[tabla]["estado"], "repetido", archivo)
        self.assertIn(
            f"lote | archivos={len(ARCHIVOS)} | filas_nuevas=0 | estado=completo",
            segunda.stdout.splitlines(),
        )

        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS))
        for _, tabla, _ in ARCHIVOS:
            self.assertEqual(self.cont.cuenta(tabla, self.base), antes[tabla], tabla)

    def test_fallo_de_validacion_revierte_ese_archivo_y_deja_el_lote_intacto(self):
        datos = self.copia_de_los_dataset()
        incidencias = datos / "base" / "incidencias.csv"
        lineas = incidencias.read_text(encoding="utf-8-sig").splitlines()
        campos = lineas[1].split(",")
        campos[5] = "SCL99"  # ultimo_nodo_confirmado inexistente: viola la FK
        lineas[1] = ",".join(campos)
        incidencias.write_bytes(("\n".join(lineas) + "\n").encode("utf-8"))

        fallo = self.correr(directorio=datos)
        self.assertEqual(fallo.returncode, 1, fallo.stdout)
        self.assertIn("error | base/incidencias.csv |", fallo.stderr)
        self.assertIn(
            "lote | archivos=5 | filas_nuevas=68791 | estado=detenido",
            fallo.stdout.splitlines(),
        )
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), 5)
        self.assertEqual(self.cont.cuenta("incidencia", self.base), 0)
        self.assertEqual(self.cont.cuenta("caso_busqueda", self.base), 0)

        # Corregido el archivo, la reejecución completa lo pendiente y no duplica.
        arreglado = self.copia_de_los_dataset()
        reintento = self.correr(directorio=arreglado)
        self.assertEqual(reintento.returncode, 0, reintento.stderr)
        estado = self.estado_de(reintento)
        for archivo, tabla, filas in ARCHIVOS:
            esperado = "0" if tabla in {
                "vuelo", "equipaje", "nodo", "conexion", "evento_escaneo"
            } else str(filas)
            self.assertEqual(estado[tabla]["filas_nuevas"], esperado, archivo)
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS))
        for _, tabla, filas in ARCHIVOS:
            self.assertEqual(self.cont.cuenta(tabla, self.base), filas, tabla)

    def test_verificar_solo_lee_y_reproduce_los_conteos_de_paridad(self):
        vacia = self.correr("--verificar")
        self.assertEqual(vacia.returncode, 1, vacia.stdout)
        self.assertEqual(
            self.lineas_de(vacia, "verificar")[-1],
            "verificar | controles=7 | desglose=6 | estado=fallo",
        )
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), 0)
        self.assertEqual(self.cont.cuenta("vuelo", self.base), 0)

        self.assertEqual(self.correr().returncode, 0)
        lote_antes = self.cont.cuenta("lote_importacion", self.base)

        verificacion = self.correr("--verificar")
        self.assertEqual(verificacion.returncode, 0, verificacion.stdout)
        self.assertEqual(verificacion.stderr, "")
        lineas = self.lineas_de(verificacion, "verificar")
        self.assertEqual(len(lineas), len(PARIDAD) + 1, lineas)
        observado = {}
        for linea in lineas[:-1]:
            partes = dict(trozo.split("=", 1) for trozo in linea.split(" | ")[2:])
            observado[linea.split(" | ")[1]] = partes
        self.assertEqual(set(observado), set(PARIDAD))
        for control, esperado in PARIDAD.items():
            self.assertEqual(observado[control]["csv"], str(esperado), control)
            self.assertEqual(observado[control]["db"], str(esperado), control)
            self.assertEqual(observado[control]["esperado"], str(esperado), control)
            self.assertEqual(observado[control]["estado"], "ok", control)
        self.assertEqual(lineas[-1], "verificar | controles=7 | desglose=6 | estado=ok")
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), lote_antes)

    # -- desgloses de §7.3 (más allá del total) ----------------------------
    def desglose_de(self, proceso: subprocess.CompletedProcess) -> dict[str, dict[str, str]]:
        desglose = {}
        for linea in self.lineas_de(proceso, "desglose"):
            partes = dict(trozo.split("=", 1) for trozo in linea.split(" | ")[2:])
            desglose[linea.split(" | ")[1]] = partes
        return desglose

    def test_verificar_desglosa_estados_ruta_y_lecturas_confirmadas(self):
        self.assertEqual(self.correr().returncode, 0)

        verificacion = self.correr("--verificar")
        self.assertEqual(verificacion.returncode, 0, verificacion.stdout)
        self.assertEqual(verificacion.stderr, "")
        desglose = self.desglose_de(verificacion)
        self.assertEqual(set(desglose), set(DESGLOSE))
        for nombre, esperado in DESGLOSE.items():
            self.assertEqual(desglose[nombre]["csv"], str(esperado), nombre)
            self.assertEqual(desglose[nombre]["db"], str(esperado), nombre)
            self.assertEqual(desglose[nombre]["esperado"], str(esperado), nombre)
            self.assertEqual(desglose[nombre]["estado"], "ok", nombre)
        self.assertEqual(
            len(self.lineas_de(verificacion, "verificar")), len(PARIDAD) + 1
        )
        self.assertEqual(
            self.lineas_de(verificacion, "verificar")[-1],
            "verificar | controles=7 | desglose=6 | estado=ok",
        )

    def test_verificar_detecta_distribucion_distinta_con_totales_intactos(self):
        self.assertEqual(self.correr().returncode, 0)
        mutacion = self.cont.psql(
            "update public.incidencia"
            " set estado_incidencia = 'RESUELTA',"
            " fecha_resolucion_utc = fecha_reporte_utc + interval '1 hour'"
            " where incidencia_id = (select min(incidencia_id) from public.incidencia"
            " where estado_incidencia = 'EN_INVESTIGACION');"
            "update public.vuelo set origen = 'LIM', destino = 'SCL'"
            " where vuelo_id = 'VUE-0001';",
            base=self.base,
        )
        self.assertEqual(mutacion.codigo, 0, mutacion.error)
        # Los totales de los controles siguen iguales: solo cambió el reparto.
        self.assertEqual(self.cont.cuenta("incidencia", self.base), 318)
        self.assertEqual(self.cont.cuenta("vuelo", self.base), 200)
        lotes_antes = self.cont.cuenta("lote_importacion", self.base)

        verificacion = self.correr("--verificar")
        self.assertEqual(verificacion.returncode, 1, verificacion.stdout)
        controles = {}
        for linea in self.lineas_de(verificacion, "verificar")[:-1]:
            partes = dict(trozo.split("=", 1) for trozo in linea.split(" | ")[2:])
            controles[linea.split(" | ")[1]] = partes
        for control in ("incidencia", "vuelo"):
            self.assertEqual(controles[control]["estado"], "ok", control)

        desglose = self.desglose_de(verificacion)
        self.assertEqual(desglose["incidencia_en_investigacion"]["db"], "109")
        self.assertEqual(desglose["incidencia_resuelta"]["db"], "209")
        self.assertEqual(desglose["vuelo_scl_lim"]["db"], "199")
        for nombre in ("incidencia_en_investigacion", "incidencia_resuelta", "vuelo_scl_lim"):
            self.assertEqual(desglose[nombre]["estado"], "fallo", nombre)
            self.assertEqual(desglose[nombre]["csv"], str(DESGLOSE[nombre]), nombre)
        for nombre in ("evento_confirmado", "caso_busqueda_scl", "caso_busqueda_lim"):
            self.assertEqual(desglose[nombre]["estado"], "ok", nombre)
        self.assertEqual(
            self.lineas_de(verificacion, "verificar")[-1],
            "verificar | controles=7 | desglose=6 | estado=fallo",
        )
        # Sigue siendo solo lectura: no se escribió ningún lote.
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), lotes_antes)

    def test_verificar_detecta_lectura_no_confirmada_aunque_el_total_no_cambie(self):
        self.assertEqual(self.correr().returncode, 0)
        mutacion = self.cont.psql(
            # Simula un catálogo que admita lecturas no confirmadas (el del corte
            # solo permite CONFIRMADO): sin soltar esa restricción no se puede
            # representar una lectura rechazada en la base desechable.
            "alter table public.evento_escaneo drop constraint evento_resultado_catalogo;"
            "update public.evento_escaneo set resultado_lectura = 'NO_LEIDO'"
            " where evento_id = 'EVT-0000001';",
            base=self.base,
        )
        self.assertEqual(mutacion.codigo, 0, mutacion.error)
        self.assertEqual(self.cont.cuenta("evento_escaneo", self.base), 58_545)
        self.assertEqual(
            self.cont.cuenta("evento_escaneo", self.base, "resultado_lectura = 'CONFIRMADO'"),
            58_544,
        )

        verificacion = self.correr("--verificar")
        self.assertEqual(verificacion.returncode, 1, verificacion.stdout)
        controles = {}
        for linea in self.lineas_de(verificacion, "verificar")[:-1]:
            partes = dict(trozo.split("=", 1) for trozo in linea.split(" | ")[2:])
            controles[linea.split(" | ")[1]] = partes
        self.assertEqual(controles["evento_escaneo"]["estado"], "ok")
        self.assertEqual(controles["evento_escaneo"]["db"], "58545")

        desglose = self.desglose_de(verificacion)["evento_confirmado"]
        self.assertEqual(desglose["db"], "58544")
        self.assertEqual(desglose["csv"], "58545")
        self.assertEqual(desglose["estado"], "fallo")
        self.assertEqual(
            self.lineas_de(verificacion, "verificar")[-1],
            "verificar | controles=7 | desglose=6 | estado=fallo",
        )


class PruebaArchivoDeAlertas(unittest.TestCase):
    """Archivos opt-in de `agentes/`: `alertas.csv` → `alerta` (T07) y
    `consultas.csv` → `consulta` (T1).

    La base desechable aplica esquema, RLS, alertas y `006_consultas.sql`
    porque `003_alerta.sql` depende de `seguridad.corte_utc()` y `consulta`
    depende de la tabla `alerta`.
    """

    @classmethod
    def setUpClass(cls):
        python_del_importador()
        cls.cont = PostgresLocal()
        cls.cont.iniciar()
        cls.temporal = tempfile.mkdtemp(prefix="latam-importacion-alertas-")

    @classmethod
    def tearDownClass(cls):
        cls.cont.detener()
        shutil.rmtree(cls.temporal, ignore_errors=True)

    def setUp(self):
        self.base = self.cont.crear_base(MIGRACIONES_AGENTES)
        self.dsn = self.cont.dsn(self.base)

    # -- utilidades -------------------------------------------------------
    def correr(self, *argumentos: str, directorio: Path = DATASETS):
        return correr(list(argumentos), directorio=directorio,
                      entorno={"DATABASE_URL": self.dsn})

    def lineas_de(self, proceso: subprocess.CompletedProcess, prefijo: str) -> list[str]:
        return [linea for linea in proceso.stdout.splitlines()
                if linea.startswith(f"{prefijo} | ")]

    def copia_de_los_dataset(self) -> Path:
        destino = Path(tempfile.mkdtemp(prefix="latam-importacion-datos-", dir=self.temporal))
        shutil.copytree(DATASETS, destino, dirs_exist_ok=True)
        self.addCleanup(shutil.rmtree, destino, True)
        return destino

    def partes_de(self, lineas: list[str]) -> dict[str, dict[str, str]]:
        """Indexa líneas `verificar`/`desglose` por el nombre de su segundo campo."""
        partes = {}
        for linea in lineas:
            trozos = linea.split(" | ")
            partes[trozos[1]] = dict(
                trozo.split("=", 1) for trozo in trozos[2:] if "=" in trozo
            )
        return partes

    def estado_de(self, lineas: list[str]) -> dict[str, dict[str, str]]:
        """Indexa las líneas `lote` por tabla destino (ignora el resumen final)."""
        estado = {}
        for linea in lineas:
            campos = dict(
                trozo.split("=", 1) for trozo in linea.split(" | ")[2:] if "=" in trozo
            )
            if "tabla" in campos:
                estado[campos["tabla"].split(".", 1)[1]] = campos
        return estado

    # -- casos -------------------------------------------------------------
    def test_la_bandera_es_optativa_y_carga_los_archivos_de_agentes(self):
        por_omision = self.correr()
        self.assertEqual(por_omision.returncode, 0, por_omision.stderr)
        self.assertEqual(
            por_omision.stdout.splitlines(),
            [
                *lineas_del_lote(DATASETS, ARCHIVOS),
                f"lote | archivos={len(ARCHIVOS)} | filas_nuevas={FILAS_TOTALES}"
                " | estado=completo",
            ],
        )
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS))
        self.assertEqual(self.cont.cuenta("alerta", self.base), 0)

        con_alertas = self.correr("--incluir-alertas")
        self.assertEqual(con_alertas.returncode, 0, con_alertas.stderr)
        self.assertEqual(con_alertas.stderr, "")
        # Los siete archivos ya cargados informan 0; solo los dos archivos de
        # `agentes/` son nuevos y sus líneas van al final, en orden de FK.
        esperado = [
            *(
                linea.replace(
                    f"filas_nuevas={filas} | estado=nuevo",
                    "filas_nuevas=0 | estado=repetido",
                )
                for linea, (_, _, filas) in zip(
                    lineas_del_lote(DATASETS, ARCHIVOS), ARCHIVOS
                )
            ),
            *lineas_del_lote(DATASETS, (ARCHIVO_ALERTA, ARCHIVO_CONSULTA)),
            f"lote | archivos={len(ARCHIVOS_CON_AGENTES)}"
            f" | filas_nuevas={FILAS_CON_AGENTES - FILAS_TOTALES}"
            " | estado=completo",
        ]
        self.assertEqual(con_alertas.stdout.splitlines(), esperado)

        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))
        self.assertEqual(self.cont.cuenta("alerta", self.base), 30)
        self.assertEqual(self.cont.cuenta("alerta", self.base, "aeropuerto = 'SCL'"), 20)
        self.assertEqual(self.cont.cuenta("alerta", self.base, "aeropuerto = 'LIM'"), 10)
        self.assertEqual(self.cont.cuenta("consulta", self.base), 200)
        self.assertEqual(self.cont.cuenta("caso_busqueda", self.base), 30)

    def test_repetir_la_importacion_con_alertas_informa_cero_y_no_escribe(self):
        primera = self.correr("--incluir-alertas")
        self.assertEqual(primera.returncode, 0, primera.stderr)
        antes = {tabla: self.cont.cuenta(tabla, self.base)
                 for _, tabla, _ in ARCHIVOS_CON_AGENTES}

        segunda = self.correr("--incluir-alertas")
        self.assertEqual(segunda.returncode, 0, segunda.stderr)
        estado = self.estado_de(self.lineas_de(segunda, "lote"))
        self.assertEqual(set(estado), {tabla for _, tabla, _ in ARCHIVOS_CON_AGENTES})
        for archivo, tabla, _ in ARCHIVOS_CON_AGENTES:
            self.assertEqual(estado[tabla]["filas_nuevas"], "0", archivo)
            self.assertEqual(estado[tabla]["estado"], "repetido", archivo)
        self.assertIn(
            f"lote | archivos={len(ARCHIVOS_CON_AGENTES)} | filas_nuevas=0 | estado=completo",
            segunda.stdout.splitlines(),
        )
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))
        for _, tabla, _ in ARCHIVOS_CON_AGENTES:
            self.assertEqual(self.cont.cuenta(tabla, self.base), antes[tabla], tabla)

    def test_alerta_incoherente_revierte_solo_ese_archivo_y_deja_el_lote_intacto(self):
        datos = self.copia_de_los_dataset()
        alertas = datos / ARCHIVO_ALERTA[0]
        lineas = alertas.read_text(encoding="utf-8-sig").splitlines()
        campos = lineas[1].split(",")
        campos[8] = "SCL99"  # nodo_objetivo distinto del caso: viola la FK compuesta
        lineas[1] = ",".join(campos)
        alertas.write_bytes(("\n".join(lineas) + "\n").encode("utf-8"))

        fallo = self.correr("--incluir-alertas", directorio=datos)
        self.assertEqual(fallo.returncode, 1, fallo.stdout)
        self.assertTrue(fallo.stderr.startswith("error | agentes/alertas.csv | "), fallo.stderr)
        self.assertIn(
            f"lote | archivos={len(ARCHIVOS)} | filas_nuevas={FILAS_TOTALES} | estado=detenido",
            fallo.stdout.splitlines(),
        )
        # El archivo de alertas se revierte completo: no deja fila en el lote.
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS))
        self.assertEqual(self.cont.cuenta("alerta", self.base), 0)
        self.assertEqual(self.cont.cuenta("caso_busqueda", self.base), 30)

        # Corregido el archivo, la reejecución carga las 30 alertas y la historia.
        reintento = self.correr("--incluir-alertas")
        self.assertEqual(reintento.returncode, 0, reintento.stderr)
        estado = self.estado_de(self.lineas_de(reintento, "lote"))
        self.assertEqual(estado["alerta"]["filas_nuevas"], "30")
        self.assertEqual(estado["alerta"]["estado"], "nuevo")
        self.assertEqual(estado["consulta"]["filas_nuevas"], "200")
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))
        self.assertEqual(self.cont.cuenta("alerta", self.base), 30)

    def test_verificar_con_alertas_compara_conteo_y_aeropuerto_contra_el_csv(self):
        vacia = self.correr("--verificar", "--incluir-alertas")
        self.assertEqual(vacia.returncode, 1, vacia.stdout)
        self.assertEqual(
            self.lineas_de(vacia, "verificar")[-1],
            "verificar | controles=9 | desglose=10 | estado=fallo",
        )

        self.assertEqual(self.correr("--incluir-alertas").returncode, 0)
        lotes_antes = self.cont.cuenta("lote_importacion", self.base)

        verificacion = self.correr("--verificar", "--incluir-alertas")
        self.assertEqual(verificacion.returncode, 0, verificacion.stdout)
        self.assertEqual(verificacion.stderr, "")
        self.assertEqual(
            verificacion.stdout.splitlines(),
            lineas_de_verificacion(
                {**PARIDAD, **PARIDAD_AGENTES}, {**DESGLOSE, **DESGLOSE_AGENTES}
            ),
        )
        # Sigue siendo solo lectura.
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), lotes_antes)

    def test_verificar_por_omision_conserva_los_siete_controles_publicados(self):
        self.assertEqual(self.correr("--incluir-alertas").returncode, 0)

        verificacion = self.correr("--verificar")
        self.assertEqual(verificacion.returncode, 0, verificacion.stdout)
        self.assertEqual(
            verificacion.stdout.splitlines(), lineas_de_verificacion(PARIDAD, DESGLOSE)
        )
        self.assertNotIn("alerta", verificacion.stdout)

    def test_verificar_valida_las_alertas_aunque_cambien_los_casos(self):
        self.assertEqual(self.correr("--incluir-alertas").returncode, 0)
        # Un caso de más con sus mismos nodos: los totales de `alerta` no cambian.
        mutacion = self.cont.psql(
            "insert into public.caso_busqueda"
            " select 'CAS-9001', equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,"
            " tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso"
            " from public.caso_busqueda where caso_id = 'CAS-0001';",
            base=self.base,
        )
        self.assertEqual(mutacion.codigo, 0, mutacion.error)

        verificacion = self.correr("--verificar", "--incluir-alertas")
        self.assertEqual(verificacion.returncode, 1, verificacion.stdout)
        controles = self.partes_de(self.lineas_de(verificacion, "verificar")[:-1])
        desglose = self.partes_de(self.lineas_de(verificacion, "desglose"))

        # El caso de más rompe los controles de casos...
        self.assertEqual(controles["caso_busqueda"]["db"], "31")
        self.assertEqual(controles["caso_busqueda"]["estado"], "fallo")
        self.assertEqual(desglose["caso_busqueda_scl"]["db"], "21")
        self.assertEqual(desglose["caso_busqueda_scl"]["estado"], "fallo")
        # ...y no satisface los de alertas, que se cuentan sobre `alerta`.
        self.assertEqual(controles["alerta"]["db"], "30")
        self.assertEqual(controles["alerta"]["estado"], "ok")
        self.assertEqual(desglose["alerta_scl"]["db"], "20")
        self.assertEqual(desglose["alerta_scl"]["estado"], "ok")
        self.assertEqual(desglose["alerta_lim"]["db"], "10")
        self.assertEqual(desglose["alerta_lim"]["estado"], "ok")
        self.assertEqual(
            self.lineas_de(verificacion, "verificar")[-1],
            "verificar | controles=9 | desglose=10 | estado=fallo",
        )
        # La verificación no escribió nada.
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))


class PruebaArchivoDeConsultas(unittest.TestCase):
    """Novena carga: `agentes/consultas.csv` → `public.consulta` (T1 · S1).

    La base desechable aplica esquema, RLS, alertas y `006_consultas.sql`: la
    tabla nace en esa migración y su FK compuesta `(alerta_id, equipaje_id)`
    exige la alerta ya cargada, así que la historia del Copiloto viaja en la
    misma corrida opt-in que `agentes/alertas.csv` y **después** de ella.
    """

    @classmethod
    def setUpClass(cls):
        python_del_importador()
        cls.cont = PostgresLocal()
        cls.cont.iniciar()
        cls.temporal = tempfile.mkdtemp(prefix="latam-importacion-consultas-")

    @classmethod
    def tearDownClass(cls):
        cls.cont.detener()
        shutil.rmtree(cls.temporal, ignore_errors=True)

    def setUp(self):
        self.base = self.cont.crear_base(MIGRACIONES_AGENTES)
        self.dsn = self.cont.dsn(self.base)

    # -- utilidades -------------------------------------------------------
    def correr(self, *argumentos: str, directorio: Path = DATASETS):
        return correr(list(argumentos), directorio=directorio,
                      entorno={"DATABASE_URL": self.dsn})

    def lineas_de(self, proceso: subprocess.CompletedProcess, prefijo: str) -> list[str]:
        return [linea for linea in proceso.stdout.splitlines()
                if linea.startswith(f"{prefijo} | ")]

    def partes_de(self, lineas: list[str]) -> dict[str, dict[str, str]]:
        partes = {}
        for linea in lineas:
            trozos = linea.split(" | ")
            partes[trozos[1]] = dict(
                trozo.split("=", 1) for trozo in trozos[2:] if "=" in trozo
            )
        return partes

    def estado_de(self, lineas: list[str]) -> dict[str, dict[str, str]]:
        """Indexa las líneas `lote` por tabla destino (ignora el resumen final)."""
        estado = {}
        for linea in lineas:
            campos = dict(
                trozo.split("=", 1) for trozo in linea.split(" | ")[2:] if "=" in trozo
            )
            if "tabla" in campos:
                estado[campos["tabla"].split(".", 1)[1]] = campos
        return estado

    def copia_de_los_dataset(self) -> Path:
        destino = Path(tempfile.mkdtemp(prefix="latam-importacion-datos-", dir=self.temporal))
        shutil.copytree(DATASETS, destino, dirs_exist_ok=True)
        self.addCleanup(shutil.rmtree, destino, True)
        return destino

    # -- casos -------------------------------------------------------------
    def test_la_historia_carga_200_consultas_y_la_segunda_corrida_no_inserta(self):
        primera = self.correr("--incluir-alertas")
        self.assertEqual(primera.returncode, 0, primera.stderr)
        self.assertEqual(primera.stderr, "")
        self.assertEqual(
            primera.stdout.splitlines(),
            [
                *lineas_del_lote(DATASETS, ARCHIVOS_CON_AGENTES),
                f"lote | archivos={len(ARCHIVOS_CON_AGENTES)}"
                f" | filas_nuevas={FILAS_CON_AGENTES} | estado=completo",
            ],
        )
        estado = self.estado_de(self.lineas_de(primera, "lote"))
        self.assertEqual(estado["consulta"]["filas_nuevas"], "200")
        self.assertEqual(estado["consulta"]["estado"], "nuevo")

        # Las 200 filas del CSV están en la tabla, con su reparto de §7.3.
        self.assertEqual(self.cont.cuenta("consulta", self.base), 200)
        self.assertEqual(
            self.cont.cuenta("consulta", self.base, "tipo_consulta = 'CONSULTA_ESTADO'"),
            100,
        )
        self.assertEqual(
            self.cont.cuenta("consulta", self.base, "tipo_consulta = 'SEGUIMIENTO_ALERTA'"),
            100,
        )
        # Ni la alerta vacía ni el booleano se pierden en el viaje: `alerta_id`
        # nulo en las consultas de estado y 33 filas con `requiere_humano`.
        self.assertEqual(
            self.cont.cuenta("consulta", self.base, "alerta_id is null"), 100
        )
        self.assertEqual(self.cont.cuenta("consulta", self.base, "requiere_humano"), 33)
        self.assertEqual(
            self.cont.escalar(
                "select min(fecha_hora_utc)::text || '..' || max(fecha_hora_utc)::text"
                " from public.consulta",
                self.base,
            ),
            "2026-07-01 17:36:00+00..2026-09-30 16:34:00+00",
        )
        # La historia no reclama claves de idempotencia: no es una petición
        # reintentable, y `consulta_idempotencia` exige principal y huella.
        self.assertEqual(self.cont.cuenta("consulta_idempotencia", self.base), 0)
        self.assertEqual(self.cont.cuenta("alerta", self.base), 30)
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))

        # El hash canónico del archivo ya está en el lote: la segunda corrida
        # informa cero y no escribe ninguna fila.
        segunda = self.correr("--incluir-alertas")
        self.assertEqual(segunda.returncode, 0, segunda.stderr)
        estado = self.estado_de(self.lineas_de(segunda, "lote"))
        self.assertEqual(set(estado), {tabla for _, tabla, _ in ARCHIVOS_CON_AGENTES})
        for archivo, tabla, _ in ARCHIVOS_CON_AGENTES:
            self.assertEqual(estado[tabla]["filas_nuevas"], "0", archivo)
            self.assertEqual(estado[tabla]["estado"], "repetido", archivo)
        self.assertIn(
            f"lote | archivos={len(ARCHIVOS_CON_AGENTES)} | filas_nuevas=0 | estado=completo",
            segunda.stdout.splitlines(),
        )
        self.assertEqual(self.cont.cuenta("consulta", self.base), 200)
        self.assertEqual(self.cont.cuenta("consulta_idempotencia", self.base), 0)
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))

    def test_una_fila_fuera_del_esquema_es_error_y_no_deja_carga_parcial(self):
        datos = self.copia_de_los_dataset()
        consultas = datos / ARCHIVO_CONSULTA[0]
        lineas = consultas.read_text(encoding="utf-8-sig").splitlines()
        campos = lineas[1].split(",")
        campos[3] = "CONSULTA_PRECIO"  # fuera del catálogo de tipo_consulta (§2)
        lineas[1] = ",".join(campos)
        consultas.write_bytes(("\n".join(lineas) + "\n").encode("utf-8"))

        fallo = self.correr("--incluir-alertas", directorio=datos)
        self.assertEqual(fallo.returncode, 1, fallo.stdout)
        self.assertTrue(
            fallo.stderr.startswith("error | agentes/consultas.csv | "), fallo.stderr
        )
        self.assertIn(
            f"lote | archivos={len(ARCHIVOS_CON_AGENTES) - 1}"
            f" | filas_nuevas={FILAS_CON_AGENTES - ARCHIVO_CONSULTA[2]} | estado=detenido",
            fallo.stdout.splitlines(),
        )
        # La fila mala no se salta: se revierte el archivo completo y el lote
        # conserva solo los ocho archivos anteriores.
        self.assertEqual(self.cont.cuenta("consulta", self.base), 0)
        self.assertEqual(self.cont.cuenta("alerta", self.base), 30)
        self.assertEqual(
            self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES) - 1
        )

        # Corregido el archivo, la reejecución carga las 200 y no duplica nada.
        reintento = self.correr("--incluir-alertas")
        self.assertEqual(reintento.returncode, 0, reintento.stderr)
        estado = self.estado_de(self.lineas_de(reintento, "lote"))
        self.assertEqual(estado["consulta"]["filas_nuevas"], "200")
        self.assertEqual(self.cont.cuenta("consulta", self.base), 200)
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), len(ARCHIVOS_CON_AGENTES))

    def test_verificar_cuenta_las_consultas_y_detecta_una_carga_parcial(self):
        vacia = self.correr("--verificar", "--incluir-alertas")
        self.assertEqual(vacia.returncode, 1, vacia.stdout)
        self.assertEqual(
            self.lineas_de(vacia, "verificar")[-1],
            "verificar | controles=9 | desglose=10 | estado=fallo",
        )

        self.assertEqual(self.correr("--incluir-alertas").returncode, 0)
        lote_antes = self.cont.cuenta("lote_importacion", self.base)

        verificacion = self.correr("--verificar", "--incluir-alertas")
        self.assertEqual(verificacion.returncode, 0, verificacion.stdout)
        self.assertEqual(verificacion.stderr, "")
        self.assertEqual(
            verificacion.stdout.splitlines(),
            lineas_de_verificacion(
                {**PARIDAD, **PARIDAD_AGENTES}, {**DESGLOSE, **DESGLOSE_AGENTES}
            ),
        )
        # Sigue siendo solo lectura.
        self.assertEqual(self.cont.cuenta("lote_importacion", self.base), lote_antes)

        # Una carga parcial (199 de 200) falla aunque el resto esté intacto.
        self.assertEqual(
            self.cont.psql(
                "delete from public.consulta where consulta_id = 'CON-00001';",
                base=self.base,
            ).codigo,
            0,
        )
        parcial = self.correr("--verificar", "--incluir-alertas")
        self.assertEqual(parcial.returncode, 1, parcial.stdout)
        controles = self.partes_de(self.lineas_de(parcial, "verificar")[:-1])
        desglose = self.partes_de(self.lineas_de(parcial, "desglose"))
        self.assertEqual(controles["consulta"]["db"], "199")
        self.assertEqual(controles["consulta"]["csv"], "200")
        self.assertEqual(controles["consulta"]["estado"], "fallo")
        self.assertEqual(desglose["consulta_estado"]["db"], "99")
        self.assertEqual(desglose["consulta_estado"]["estado"], "fallo")
        self.assertEqual(desglose["consulta_seguimiento"]["estado"], "ok")
        self.assertEqual(
            self.lineas_de(parcial, "verificar")[-1],
            "verificar | controles=9 | desglose=10 | estado=fallo",
        )


if __name__ == "__main__":
    unittest.main()
