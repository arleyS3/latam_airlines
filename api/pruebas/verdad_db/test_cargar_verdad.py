#!/usr/bin/env python3
"""Pruebas de comportamiento del cargador de la verdad del simulador (T2 · S1).

Cubren ``api/datos/cargar_verdad.py``, el cargador de una sola corrida que
puebla ``interno.verdad_simulacion`` (``api/migraciones/001_esquema.sql:314``)
desde las etiquetas del generador, sobre las migraciones commiteadas
``001_esquema.sql`` y ``002_rls.sql``:

- **carga inicial**: las filas del fixture entran en la tabla con el `jsonb`
  declarado (seis claves, `fuente = 'CUADERNO'`, instantes en UTC y `null` para
  la maleta sin `INGRESO_FAJA`);
- **idempotencia por clave natural**: una segunda corrida informa
  ``filas_nuevas=0``, ``estado=repetido`` y **no escribe** (``generado_en`` no
  cambia);
- **rechazo sin carga parcial**: una fila malformada detiene la corrida entera
  antes de conectar, deja la tabla **igual** (el conteo se afirma antes y
  después) y nombra la línea y el motivo; un `equipaje_id` duplicado y una fila
  con el número de campos equivocado se rechazan igual;
- **nunca pisa otro productor**: si la maleta ya tiene verdad del generador
  (`fuente = 'GENERADOR'`), la corrida no la sobrescribe, informa cuántas omitió
  y sale con código `1`;
- **`--verificar`**: conforme tras la carga; falla con una fila **faltante**, con
  una **sobrante** y con un **payload que discrepa**, con código distinto de `0`;
- **archivo inexistente**: código distinto de `0` y mensaje explícito, sin
  conectar;
- **aislamiento**: la tabla sigue fuera del alcance de `api_app` y con RLS
  activa, que es la razón por la que ninguna ruta de servicio puede leerla.

Ejecución (necesita ``psycopg``; no se instala nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/verdad_db

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, las pruebas se omiten con
motivo explícito. El CSV real (``notebooks/verdad_simulacion.csv``, 10 000 filas)
está en ``.gitignore:26``, así que nunca se usa aquí: la prueba trae su propio
fixture versionado de cinco filas.
"""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import psycopg

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ = RAIZ_API.parent
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from pg_local import USUARIO, PostgresLocal  # noqa: E402  (mismo directorio)

CARGADOR = RAIZ / "api" / "datos" / "cargar_verdad.py"
FIXTURE = Path(__file__).resolve().parent / "verdad_simulacion_fixture.csv"
SEPARADOR = " | "
TABLA = "interno.verdad_simulacion"
TOTAL_FIXTURE = 5
CABECERA = (
    "equipaje_id",
    "vuelo_id",
    "resultado_simulado",
    "incidencia_final",
    "tipo_incidencia",
    "ingreso_faja_real_utc",
)
#: DSN que no puede resolverse: prueba que un modo no abre conexión.
DSN_IMPOSIBLE = "postgresql://nadie@127.0.0.1:1/ninguna"

_PG: PostgresLocal | None = None
_ERROR_ARRANQUE: str | None = None


def setUpModule() -> None:  # noqa: N802 (API de unittest)
    global _PG, _ERROR_ARRANQUE
    pg = PostgresLocal()
    try:
        pg.iniciar()
    except unittest.SkipTest:
        raise
    except Exception as error:  # noqa: BLE001 (se reporta como fallo del módulo)
        _ERROR_ARRANQUE = str(error)
        return
    try:
        for nombre, resultado in pg.aplicar_migraciones().items():
            if resultado.codigo != 0:
                raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


def python_del_cargador() -> str:
    """Intérprete con psycopg 3 (el driver del cargador, ``AGENT.md`` §3)."""

    comprobacion = subprocess.run(
        [sys.executable, "-c", "import psycopg"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if comprobacion.returncode != 0:
        raise unittest.SkipTest(
            f"el intérprete {sys.executable} no tiene psycopg 3: "
            "el cargador no se puede ejercer (no se instala nada)"
        )
    return sys.executable


def entorno(dsn: str | None) -> dict[str, str]:
    limpio = {clave: valor for clave, valor in os.environ.items() if clave != "DATABASE_URL"}
    if dsn is not None:
        limpio["DATABASE_URL"] = dsn
    return limpio


def filas_fixture() -> list[list[str]]:
    """Cabecera y filas del fixture versionado, como listas de campos."""

    texto = FIXTURE.read_text(encoding="utf-8")
    return [fila for fila in csv.reader(texto.splitlines()) if fila]


def escribir(directorio: Path, filas: list[list[str]], *, nombre: str = "verdad.csv",
             bom: bool = False, crlf: bool = False) -> Path:
    """Escribe un CSV de verdad en ``directorio`` con el formato pedido."""

    destino = directorio / nombre
    separador = "\r\n" if crlf else "\n"
    cuerpo = separador.join(",".join(fila) for fila in filas) + separador
    datos = cuerpo.encode("utf-8")
    destino.write_bytes((b"\xef\xbb\xbf" if bom else b"") + datos)
    return destino


def correr(argumentos: list[str], archivo: Path, dsn: str | None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [python_del_cargador(), str(CARGADOR), "--archivo", str(archivo), *argumentos],
        capture_output=True,
        text=True,
        timeout=600,
        cwd=RAIZ,
        env=entorno(dsn),
    )


def partes(linea: str) -> dict[str, str]:
    """Campos ``clave=valor`` de una línea `` | `` del cargador."""

    campos: dict[str, str] = {}
    for trozo in linea.split(SEPARADOR):
        if "=" in trozo:
            clave, valor = trozo.split("=", 1)
            campos[clave] = valor
    return campos


class PruebaPlanSinBase(unittest.TestCase):
    """El plan y la validación no necesitan Docker ni base: se prueban sin conexión."""

    @classmethod
    def setUpClass(cls) -> None:
        python_del_cargador()

    def test_ayuda_documenta_los_modos_y_la_conexion_por_entorno(self) -> None:
        proceso = subprocess.run(
            [python_del_cargador(), str(CARGADOR), "--help"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=RAIZ,
            env=entorno(None),
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertIn("--archivo", proceso.stdout)
        self.assertIn("--seco", proceso.stdout)
        self.assertIn("--verificar", proceso.stdout)
        self.assertIn("DATABASE_URL", proceso.stdout)
        # La conexión no se acepta por argumentos ni se documenta allí.
        self.assertNotIn("--dsn", proceso.stdout)
        self.assertNotIn("--psql", proceso.stdout)

    def test_seco_lista_el_archivo_y_no_abre_conexion(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latam-verdad-") as temporal:
            archivo = escribir(Path(temporal), filas_fixture())
            proceso = correr(["--seco"], archivo, DSN_IMPOSIBLE)
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        lineas = proceso.stdout.splitlines()
        self.assertEqual(len(lineas), 2, lineas)
        self.assertEqual(lineas[0].split(SEPARADOR)[:2], ["seco", str(archivo)], lineas[0])
        campos = partes(lineas[0])
        self.assertEqual(campos["tabla"], TABLA)
        self.assertEqual(campos["filas"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["clave"], "equipaje_id")
        self.assertEqual(campos["fuente"], "CUADERNO")
        self.assertEqual(
            lineas[1],
            f"seco{SEPARADOR}filas={TOTAL_FIXTURE}{SEPARADOR}escritura=ninguna",
        )

    def test_un_archivo_inexistente_falla_con_mensaje_y_sin_conectar(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latam-verdad-") as temporal:
            archivo = Path(temporal) / "no_existe.csv"
            proceso = correr([], archivo, DSN_IMPOSIBLE)
        self.assertNotEqual(proceso.returncode, 0)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("no existe", proceso.stderr)
        self.assertIn(str(archivo), proceso.stderr)
        # Falló en la lectura, no en la conexión: la validación va primero.
        self.assertNotIn("conectar", proceso.stderr)


class BaseVerdad(unittest.TestCase):
    """Base desechable por módulo y un directorio temporal por prueba."""

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.directorio = Path(tempfile.mkdtemp(prefix="latam-verdad-"))
        self.addCleanup(shutil.rmtree, self.directorio, True)
        self.limpiar()

    # -- utilidades ------------------------------------------------------
    def limpiar(self) -> None:
        self.pg.consulta(f"delete from {TABLA};")

    def conectar(self):
        conexion = psycopg.connect(self.pg.dsn(USUARIO))
        self.addCleanup(conexion.close)
        return conexion

    def fixture(self, *, nombre: str = "verdad.csv", bom: bool = False,
                crlf: bool = False) -> Path:
        return escribir(self.directorio, filas_fixture(), nombre=nombre, bom=bom, crlf=crlf)

    def cargar(self, archivo: Path | None = None,
               argumentos: list[str] | None = None) -> subprocess.CompletedProcess:
        proceso = correr(list(argumentos or []), archivo or self.fixture(),
                         self.pg.dsn(USUARIO))
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        return proceso

    def filas(self, archivo: Path | None = None,
              argumentos: list[str] | None = None) -> subprocess.CompletedProcess:
        """Corre el cargador dejando el código de salida a la prueba."""

        return correr(list(argumentos or []), archivo or self.fixture(),
                      self.pg.dsn(USUARIO))

    def filas_en_tabla(self) -> int:
        return self.pg.cuenta(TABLA)

    def instante_de_escritura(self) -> str:
        """Máximo ``generado_en``: cambia solo si la corrida escribió."""

        return self.pg.escalar(f"select coalesce(max(generado_en)::text, 'ninguno') from {TABLA}")

    def valor(self, equipaje_id: str, ruta: str) -> str:
        return self.pg.escalar(
            f"select verdad->>{ruta!r} from {TABLA} where equipaje_id = '{equipaje_id}'"
        )


class PruebaCarga(BaseVerdad):
    """Carga inicial, idempotencia, rechazo sin carga parcial y no sobrescritura."""

    def test_la_carga_inicial_inserta_las_filas_del_fixture(self) -> None:
        archivo = self.fixture()
        proceso = self.cargar(archivo)

        lineas = proceso.stdout.splitlines()
        self.assertEqual(len(lineas), 2, lineas)
        self.assertEqual(lineas[0].split(SEPARADOR)[:2], ["verdad", str(archivo)], lineas[0])
        campos = partes(lineas[0])
        self.assertEqual(campos["tabla"], TABLA)
        self.assertEqual(campos["filas"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["filas_nuevas"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["filas_omitidas"], "0")
        self.assertEqual(campos["estado"], "nuevo")
        self.assertEqual(
            lineas[1],
            f"verdad{SEPARADOR}filas={TOTAL_FIXTURE}"
            f"{SEPARADOR}filas_nuevas={TOTAL_FIXTURE}"
            f"{SEPARADOR}filas_omitidas=0{SEPARADOR}estado=completo",
        )

        self.assertEqual(self.filas_en_tabla(), TOTAL_FIXTURE)
        self.assertEqual(
            self.pg.filas(f"select equipaje_id from {TABLA} order by equipaje_id"),
            [f"BAG-90000{n}" for n in range(1, TOTAL_FIXTURE + 1)],
        )

    def test_la_fila_guardada_tiene_la_forma_declarada(self) -> None:
        self.cargar()

        # `verdad` es el jsonb de la tabla, con las seis claves del CSV y la
        # procedencia: nada se renombra y nada se inventa.
        self.assertEqual(
            self.pg.escalar(
                f"select string_agg(clave, ',' order by clave) from "
                f"(select jsonb_object_keys(verdad) as clave from {TABLA}"
                f" where equipaje_id = 'BAG-900001') as claves"
            ),
            "fuente,incidencia_final,ingreso_faja_real_utc,resultado_simulado,"
            "tipo_incidencia,vuelo_id",
        )
        self.assertEqual(self.valor("BAG-900001", "fuente"), "CUADERNO")
        self.assertEqual(self.valor("BAG-900001", "vuelo_id"), "VUE-0001")
        self.assertEqual(self.valor("BAG-900001", "resultado_simulado"), "NORMAL")
        self.assertEqual(self.valor("BAG-900001", "incidencia_final"), "0")
        self.assertEqual(self.valor("BAG-900001", "tipo_incidencia"), "NINGUNA")
        # El instante se normaliza a UTC (§14: `YYYY-MM-DDTHH:MM:SSZ`).
        self.assertEqual(
            self.valor("BAG-900001", "ingreso_faja_real_utc"), "2026-07-01T23:47:00Z"
        )
        self.assertEqual(self.valor("BAG-900002", "incidencia_final"), "1")
        self.assertEqual(self.valor("BAG-900002", "tipo_incidencia"), "ENTREGA_TARDIA")

    def test_una_maleta_sin_ingreso_a_faja_guarda_null_no_cadena_vacia(self) -> None:
        self.cargar()

        self.assertEqual(
            self.pg.escalar(
                f"select verdad->'ingreso_faja_real_utc' = 'null'::jsonb "
                f"from {TABLA} where equipaje_id = 'BAG-900004'"
            ),
            "t",
        )
        self.assertEqual(self.valor("BAG-900004", "resultado_simulado"), "NO_EMBARCADO")

    def test_la_segunda_corrida_no_inserta_ni_escribe(self) -> None:
        self.cargar()
        antes = self.instante_de_escritura()

        proceso = self.cargar()

        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["filas"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["filas_nuevas"], "0")
        self.assertEqual(campos["filas_omitidas"], "0")
        self.assertEqual(campos["estado"], "repetido")
        self.assertEqual(partes(proceso.stdout.splitlines()[1])["estado"], "completo")
        self.assertEqual(self.filas_en_tabla(), TOTAL_FIXTURE)
        # Sin escritura: `generado_en` de todas las filas sigue siendo el mismo.
        self.assertEqual(self.instante_de_escritura(), antes)

    def test_acepta_el_bom_y_los_saltos_crlf_del_archivo_del_cuaderno(self) -> None:
        # El CSV real lo escribe pandas con `encoding="utf-8-sig"` (BOM) y podría
        # llegar con CRLF; el cargador lo trata igual.
        archivo = self.fixture(bom=True, crlf=True)
        proceso = self.cargar(archivo)
        self.assertEqual(partes(proceso.stdout.splitlines()[0])["filas_nuevas"], str(TOTAL_FIXTURE))
        self.assertEqual(self.filas_en_tabla(), TOTAL_FIXTURE)

    def test_una_fila_malformada_no_deja_carga_parcial(self) -> None:
        self.cargar()
        antes = self.filas_en_tabla()
        instante = self.instante_de_escritura()
        self.assertEqual(antes, TOTAL_FIXTURE)

        # Cuatro filas nuevas y válidas, con un `incidencia_final` imposible en
        # la tercera línea de datos: si hubiera carga parcial, entrarían las dos
        # primeras.
        filas = filas_fixture()
        filas[3] = ["BAG-900013", "VUE-0002", "NORMAL", "2", "NINGUNA",
                    "2026-07-02T00:30:00+00:00"]
        for indice, numero in ((1, 11), (2, 12), (4, 14), (5, 15)):
            filas[indice] = [f"BAG-9000{numero}", "VUE-0001", "NORMAL", "0",
                             "NINGUNA", "2026-07-01T23:47:00+00:00"]
        archivo = escribir(self.directorio, filas, nombre="malformada.csv")

        proceso = self.filas(archivo)

        self.assertNotEqual(proceso.returncode, 0)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("línea 4", proceso.stderr)
        self.assertIn("incidencia_final", proceso.stderr)
        self.assertEqual(self.filas_en_tabla(), antes)
        self.assertEqual(self.instante_de_escritura(), instante)
        self.assertEqual(
            self.pg.cuenta(TABLA, "equipaje_id like 'BAG-90001%'"), 0
        )

    def test_una_fila_malformada_se_rechaza_antes_de_conectar(self) -> None:
        filas = filas_fixture()
        filas[3] = filas[3][:5]  # un campo menos: 5 en vez de 6
        archivo = escribir(self.directorio, filas, nombre="campos.csv")

        proceso = correr([], archivo, DSN_IMPOSIBLE)

        self.assertNotEqual(proceso.returncode, 0)
        self.assertIn("línea 4", proceso.stderr)
        self.assertIn("6 campos", proceso.stderr)
        # Falló en la validación, no en la conexión: no llegó a conectar.
        self.assertNotIn("conectar", proceso.stderr)

    def test_un_equipaje_duplicado_no_escribe_nada(self) -> None:
        self.cargar()
        antes = self.filas_en_tabla()

        filas = filas_fixture()
        filas[3] = list(filas[2])  # repite BAG-900002 en la línea 4
        archivo = escribir(self.directorio, filas, nombre="duplicada.csv")

        proceso = self.filas(archivo)

        self.assertNotEqual(proceso.returncode, 0)
        self.assertIn("línea 4", proceso.stderr)
        self.assertIn("duplicada", proceso.stderr)
        self.assertIn("BAG-900002", proceso.stderr)
        self.assertEqual(self.filas_en_tabla(), antes)

    def test_no_pisa_la_verdad_que_escribio_el_generador(self) -> None:
        self.pg.consulta(
            f"insert into {TABLA} (equipaje_id, verdad) values "
            f"('BAG-900001', '{{\"fuente\": \"GENERADOR\", \"vuelo_id\": \"VUE-0001\","
            f" \"origen\": \"SCL\", \"destino\": \"LIM\", \"ciclo\": [],"
            f" \"incidencia\": null}}'::jsonb);"
        )
        instante = self.pg.escalar(
            f"select generado_en::text from {TABLA} where equipaje_id = 'BAG-900001'"
        )

        proceso = self.filas()

        self.assertNotEqual(proceso.returncode, 0, proceso.stdout)
        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["filas"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["filas_nuevas"], str(TOTAL_FIXTURE - 1))
        self.assertEqual(campos["filas_omitidas"], "1")
        self.assertEqual(campos["estado"], "conflicto")
        self.assertEqual(partes(proceso.stdout.splitlines()[1])["estado"], "divergente")
        # La fila del generador se conserva intacta, con su payload y su instante.
        self.assertEqual(self.valor("BAG-900001", "fuente"), "GENERADOR")
        self.assertEqual(
            self.pg.escalar(
                f"select generado_en::text from {TABLA} where equipaje_id = 'BAG-900001'"
            ),
            instante,
        )
        self.assertEqual(self.filas_en_tabla(), TOTAL_FIXTURE)


class PruebaVerificacion(BaseVerdad):
    """``--verificar``: conteos por lado, contenido y veredicto."""

    def test_verificar_conforma_tras_la_carga(self) -> None:
        self.cargar()
        proceso = self.filas(argumentos=["--verificar"])

        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        lineas = proceso.stdout.splitlines()
        self.assertEqual(
            lineas[0],
            f"verificar{SEPARADOR}filas{SEPARADOR}csv={TOTAL_FIXTURE}"
            f"{SEPARADOR}db={TOTAL_FIXTURE}{SEPARADOR}esperado={TOTAL_FIXTURE}"
            f"{SEPARADOR}otras_fuentes=0{SEPARADOR}estado=ok",
        )
        self.assertEqual(
            lineas[1],
            f"verificar{SEPARADOR}contenido{SEPARADOR}csv={TOTAL_FIXTURE}"
            f"{SEPARADOR}db={TOTAL_FIXTURE}{SEPARADOR}esperado={TOTAL_FIXTURE}"
            f"{SEPARADOR}estado=ok",
        )
        self.assertEqual(
            partes(lineas[2]),
            {"db": "0", "esperado": "0", "estado": "ok"},
        )
        self.assertEqual(
            partes(lineas[3]),
            {"db": "0", "esperado": "0", "estado": "ok"},
        )
        self.assertEqual(lineas[4], f"verificar{SEPARADOR}controles=4{SEPARADOR}estado=ok")

    def test_verificar_sin_carga_falla(self) -> None:
        proceso = self.filas(argumentos=["--verificar"])

        self.assertNotEqual(proceso.returncode, 0)
        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["csv"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["db"], "0")
        self.assertEqual(campos["estado"], "fallo")
        self.assertIn("faltan=BAG-900001", proceso.stderr)

    def test_verificar_detecta_una_fila_faltante(self) -> None:
        self.cargar()
        self.pg.consulta(f"delete from {TABLA} where equipaje_id = 'BAG-900003';")

        proceso = self.filas(argumentos=["--verificar"])

        self.assertNotEqual(proceso.returncode, 0)
        lineas = proceso.stdout.splitlines()
        self.assertEqual(
            (partes(lineas[0])["csv"], partes(lineas[0])["db"]), ("5", "4")
        )
        self.assertEqual(lineas[2].split(SEPARADOR)[1], "faltantes")
        self.assertEqual(partes(lineas[2])["db"], "1")
        self.assertEqual(partes(lineas[2])["estado"], "fallo")
        self.assertEqual(partes(lineas[3])["db"], "0")
        self.assertIn("faltan=BAG-900003", proceso.stderr)

    def test_verificar_detecta_una_fila_sobrante(self) -> None:
        self.cargar()
        self.pg.consulta(
            f"insert into {TABLA} (equipaje_id, verdad) values "
            f"('BAG-999999', '{{\"fuente\": \"CUADERNO\"}}'::jsonb);"
        )

        proceso = self.filas(argumentos=["--verificar"])

        self.assertNotEqual(proceso.returncode, 0)
        lineas = proceso.stdout.splitlines()
        self.assertEqual(partes(lineas[0])["db"], str(TOTAL_FIXTURE + 1))
        self.assertEqual(partes(lineas[3])["db"], "1")
        self.assertEqual(partes(lineas[3])["estado"], "fallo")
        self.assertIn("sobran=BAG-999999", proceso.stderr)

    def test_verificar_detecta_un_payload_que_discrepa(self) -> None:
        self.cargar()
        self.pg.consulta(
            f"update {TABLA} set verdad = jsonb_set("
            f"verdad, '{{resultado_simulado}}', '\"NO_EMBARCADO\"'::jsonb) "
            f"where equipaje_id = 'BAG-900001';"
        )

        proceso = self.filas(argumentos=["--verificar"])

        self.assertNotEqual(proceso.returncode, 0)
        lineas = proceso.stdout.splitlines()
        # Los conteos de los dos lados coinciden: lo que falla es el contenido.
        self.assertEqual(partes(lineas[0])["csv"], partes(lineas[0])["db"])
        self.assertEqual(partes(lineas[0])["estado"], "ok")
        self.assertEqual(lineas[1].split(SEPARADOR)[1], "contenido")
        self.assertEqual(partes(lineas[1])["db"], str(TOTAL_FIXTURE - 1))
        self.assertEqual(partes(lineas[1])["estado"], "fallo")
        self.assertEqual(partes(lineas[4])["estado"], "fallo")

    def test_verificar_no_cuenta_las_filas_de_otros_productores(self) -> None:
        self.cargar()
        self.pg.consulta(
            f"insert into {TABLA} (equipaje_id, verdad) values "
            f"('BAG-900099', '{{\"fuente\": \"GENERADOR\"}}'::jsonb);"
        )

        proceso = self.filas(argumentos=["--verificar"])

        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["db"], str(TOTAL_FIXTURE))
        self.assertEqual(campos["otras_fuentes"], "1")


class PruebaAislamiento(unittest.TestCase):
    """La tabla sigue fuera del alcance del API: por eso se carga offline."""

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG

    def test_api_app_no_puede_leer_ni_escribir_la_tabla(self) -> None:
        self.assertEqual(
            self.pg.escalar(
                f"select has_table_privilege('api_app', '{TABLA}', 'SELECT')::text"
            ),
            "false",
        )
        self.assertEqual(
            self.pg.escalar(
                f"select has_table_privilege('api_app', '{TABLA}', 'INSERT')::text"
            ),
            "false",
        )
        self.assertEqual(
            self.pg.escalar(
                "select has_schema_privilege('api_app', 'interno', 'USAGE')::text"
            ),
            "false",
        )

    def test_la_tabla_entera_esta_en_el_mismo_esquema(self) -> None:
        # El cargador escribe `interno.verdad_simulacion` y nada más: la tabla
        # existe desde `001_esquema.sql:314` y no se altera su forma.
        self.assertEqual(
            self.pg.filas(
                "select column_name from information_schema.columns "
                f"where table_schema = 'interno' and table_name = 'verdad_simulacion' "
                "order by ordinal_position"
            ),
            ["equipaje_id", "verdad", "generado_en"],
        )


if __name__ == "__main__":
    unittest.main()
