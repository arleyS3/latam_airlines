#!/usr/bin/env python3
"""Publicador offline del puntaje de riesgo (T16 · S7-S8).

Cubre ``api/ml/publicar.py``, la pieza que hace **publicable** el margen SVM del
Centinela sin fabricar disponibilidad:

- calcula el lote con el protocolo ya validado de ``api/ml/riesgo.py`` (ajuste
  solo con ``entrenamiento``, umbral F2 solo con ``validacion`` y márgenes por
  fila solo en la partición ``prueba``), y mantiene esos márgenes **dentro** del
  publicador: el informe de ``riesgo.py`` sigue sin exponer ni un puntaje por
  fila;
- inserta una fila por maleta de la partición de prueba en
  ``public.puntaje_riesgo`` con ``corte_utc`` = el corte de su fila, ``modelo =
  SVM-RBF-C0.1``, una versión derivada del entorno fijado, ``procedencia =
  LOTE_OFFLINE`` y ``particion = prueba``, sin declarar ``disponible_desde`` ni
  actualizar jamás una fila: repetir la corrida no duplica ni reescribe;
- registra la evidencia de publicación en **otra** transacción de nivel
  superior, ya confirmada la del puntaje, que es la regla dura de
  ``007_publicacion_riesgo.sql``;
- imprime un resumen (puntajes insertados y ya existentes, evidencia registrada
  y cuántas alertas podrían leer un puntaje) sin volcar puntajes por fila;
- exige el DSN del destino **solo** por entorno, con errores saneados, y tiene
  un modo ``--seco`` que no conecta ni escribe.

Dos mitades, dos intérpretes. El árbol de trabajo tiene las dependencias
separadas: ``api/ml/.venv`` trae ``scikit-learn``/``pandas`` y ``api/.venv`` trae
``psycopg`` 3; ningún intérprete existente tiene las dos. Por eso:

- el **lote del modelo** y la CLI en modo ``--seco`` se prueban con
  ``api/ml/.venv/bin/python``; las pruebas de PostgreSQL se omiten ahí con
  motivo explícito;
- la **publicación real** contra el Postgres desechable se prueba con un
  intérprete que tenga ``psycopg`` (``api/.venv/bin/python``); las pruebas del
  modelo se omiten ahí con motivo explícito.

Ejecución::

    api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
    api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_publicar.py" -v

La base es un Postgres 16 desechable en Docker con el puerto solo en loopback,
``--rm``, migraciones montadas en solo lectura y los roles de Supabase simulados
en local. Si Docker o la imagen no están disponibles, las pruebas de base se
omiten con motivo explícito.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

DIRECTORIO_PRUEBAS = Path(__file__).resolve().parent
DIRECTORIO_ML = DIRECTORIO_PRUEBAS.parents[1] / "ml"
for ruta in (DIRECTORIO_ML, DIRECTORIO_PRUEBAS):
    if str(ruta) not in sys.path:
        sys.path.insert(0, str(ruta))

import soporte  # noqa: E402

try:  # rojo explícito y legible si falta el publicador
    import publicar  # noqa: E402
except Exception as _error:  # noqa: BLE001 - se reporta en cada prueba
    publicar = None  # type: ignore[assignment]
    _ERROR_PUBLICADOR = f"no se pudo importar api/ml/publicar.py: {_error}"
else:
    _ERROR_PUBLICADOR = ""

TIENE_SKLEARN = importlib.util.find_spec("sklearn") is not None
TIENE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
MOTIVO_SKLEARN = "requiere el entorno api/ml/.venv (scikit-learn y pandas)"
MOTIVO_PSYCOPG = "requiere un intérprete con psycopg 3 (por ejemplo api/.venv)"

MODELO = "SVM-RBF-C0.1"
PROCEDENCIA = "LOTE_OFFLINE"
PARTICION = "prueba"
VARIABLE_DSN = "PUNTAJE_RIESGO_DSN"
PATRON_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$")
SQLSTATE_CHECK = "23514"
UMBRAL = -0.4


def _exigir_publicador(test: unittest.TestCase) -> None:
    if _ERROR_PUBLICADOR:
        test.fail(_ERROR_PUBLICADOR)


def _datos(tmp: Path) -> Path:
    return soporte.escribir_csv(
        tmp / "ml_features.csv", soporte.filas_sinteticas()
    )


def _iso(momento: datetime) -> str:
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


# ---------------------------------------------------------------------------
# Lote sintético del publicador (sin sklearn): filas del CSV con ids en un
# espacio que no colisiona con los CSV históricos de ``datasets/``.
# ---------------------------------------------------------------------------
def _filas(prefijo: int) -> list[dict[str, str]]:
    filas = []
    for indice, fila in enumerate(soporte.filas_sinteticas()):
        numero_vuelo = int(fila["vuelo_id"].split("-")[1])
        filas.append(
            {
                **fila,
                "equipaje_id": f"BAG-9{prefijo}{indice + 1:04d}",
                "vuelo_id": f"VUE-9{prefijo}{numero_vuelo:02d}",
            }
        )
    return filas


def _margen(indice: int) -> float:
    return round(-1.5 + 0.05 * indice, 6)


def _lote(filas, *, umbral: float = UMBRAL, version: str = "sk-prueba-1"):
    puntajes = tuple(
        publicar.Puntaje(
            equipaje_id=fila["equipaje_id"],
            vuelo_id=fila["vuelo_id"],
            corte_utc=datetime.fromisoformat(fila["fecha_corte_utc"]),
            puntaje=_margen(indice),
            particion=fila["particion"],
        )
        for indice, fila in enumerate(filas)
    )
    return publicar.Lote(
        modelo=MODELO,
        version_modelo=version,
        umbral=umbral,
        puntajes=puntajes,
    )


def _vuelos_de(filas) -> list[dict[str, str]]:
    unicos: dict[str, dict[str, str]] = {}
    for fila in filas:
        unicos.setdefault(
            fila["vuelo_id"],
            {
                "vuelo_id": fila["vuelo_id"],
                "fecha_operacion": "2026-09-01",
                "origen": "SCL",
                "destino": "LIM",
                "salida_programada_utc": "2026-09-01T10:00:00Z",
                "salida_real_utc": "2026-09-01T10:05:00Z",
                "llegada_programada_utc": "2026-09-01T15:00:00Z",
                "llegada_real_utc": "2026-09-01T15:05:00Z",
                "retraso_salida_min": "5",
                "retraso_llegada_min": "5",
                "cantidad_equipajes": "16",
            },
        )
    return list(unicos.values())


COLUMNAS_VUELO = [
    "vuelo_id",
    "fecha_operacion",
    "origen",
    "destino",
    "salida_programada_utc",
    "salida_real_utc",
    "llegada_programada_utc",
    "llegada_real_utc",
    "retraso_salida_min",
    "retraso_llegada_min",
    "cantidad_equipajes",
]
COLUMNAS_EQUIPAJE = [
    "equipaje_id",
    "vuelo_id",
    "fecha_checkin_utc",
    "anticipacion_checkin_min",
    "peso_kg",
    "tipo_equipaje",
]


def _equipajes_de(filas) -> list[dict[str, str]]:
    return [
        {
            "equipaje_id": fila["equipaje_id"],
            "vuelo_id": fila["vuelo_id"],
            "fecha_checkin_utc": "2026-09-01T07:00:00Z",
            "anticipacion_checkin_min": fila["anticipacion_checkin_min"],
            "peso_kg": fila["peso_kg"],
            "tipo_equipaje": "Regular",
        }
        for fila in filas
    ]


# ---------------------------------------------------------------------------
# Lote del modelo (necesita scikit-learn)
# ---------------------------------------------------------------------------
class BaseModelo(unittest.TestCase):
    def setUp(self) -> None:
        _exigir_publicador(self)
        self.temporal = Path(tempfile.mkdtemp(prefix="publicar-ml-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)
        self.ruta = _datos(self.temporal)

    def datos(self):
        import riesgo

        return riesgo.cargar(self.ruta)


@unittest.skipUnless(TIENE_SKLEARN, MOTIVO_SKLEARN)
class PruebaLoteDelModelo(BaseModelo):
    """El lote sale del protocolo validado y solo de la partición de prueba."""

    def test_una_fila_por_maleta_de_la_particion_de_prueba(self) -> None:
        lote = publicar.calcular_lote(self.ruta)
        filas = soporte.filas_sinteticas()
        esperadas = [fila for fila in filas if fila["particion"] == PARTICION]
        self.assertEqual(len(lote.puntajes), len(esperadas))
        self.assertEqual(
            {puntaje.equipaje_id for puntaje in lote.puntajes},
            {fila["equipaje_id"] for fila in esperadas},
        )
        self.assertEqual({puntaje.particion for puntaje in lote.puntajes}, {PARTICION})
        self.assertEqual({puntaje.vuelo_id for puntaje in lote.puntajes},
                         {fila["vuelo_id"] for fila in esperadas})

    def test_cada_puntaje_lleva_el_corte_de_su_fila(self) -> None:
        lote = publicar.calcular_lote(self.ruta)
        cortes = {
            fila["equipaje_id"]: datetime.fromisoformat(fila["fecha_corte_utc"])
            for fila in soporte.filas_sinteticas()
            if fila["particion"] == PARTICION
        }
        for puntaje in lote.puntajes:
            self.assertEqual(puntaje.corte_utc, cortes[puntaje.equipaje_id])
            self.assertTrue(-10 < puntaje.puntaje < 10)
            self.assertNotEqual(puntaje.puntaje, int(puntaje.puntaje))

    def test_el_umbral_es_el_de_validacion_y_no_mira_la_parte_de_prueba(self) -> None:
        import riesgo

        lote = publicar.calcular_lote(self.ruta)
        informe = riesgo.ejecutar(self.datos())
        self.assertEqual(round(lote.umbral, 6), informe["validacion"]["umbral"])

        # Cambiar las etiquetas de prueba no toca el umbral: se fija en
        # validación, igual que en el cuaderno.
        filas = soporte.filas_sinteticas()
        for fila in filas:
            if fila["particion"] == PARTICION:
                fila["incidencia_final"] = str(1 - int(fila["incidencia_final"]))
        otra = soporte.escribir_csv(self.temporal / "otra.csv", filas)
        self.assertEqual(
            round(publicar.calcular_lote(otra).umbral, 6),
            informe["validacion"]["umbral"],
        )

    def test_metadatos_y_version_del_lote(self) -> None:
        import platform

        import sklearn

        lote = publicar.calcular_lote(self.ruta)
        self.assertEqual(lote.modelo, MODELO)
        self.assertEqual(publicar.PROCEDENCIA, PROCEDENCIA)
        self.assertEqual(publicar.PARTICION, PARTICION)
        self.assertRegex(lote.version_modelo, PATRON_VERSION)
        self.assertIn(sklearn.__version__, lote.version_modelo)
        self.assertIn(
            f"py{platform.python_version().rsplit('.', 1)[0]}", lote.version_modelo
        )
        self.assertTrue(all(p.particion == PARTICION for p in lote.puntajes))

    def test_el_informe_publico_no_expone_margenes_por_fila(self) -> None:
        import riesgo

        informe = riesgo.ejecutar(self.datos())
        texto = json.dumps(informe, ensure_ascii=False)
        for prohibido in (riesgo.OBJETIVO, "equipaje_id", "BAG-", "margenes_prueba",
                          "margenes_validacion"):
            self.assertNotIn(prohibido, texto)
        # PRESERVE: el informe conserva sus claves y sigue declarando la
        # materialización como diferida; el publicador es otra pieza.
        self.assertEqual(
            list(informe),
            ["modelo", "particiones", "validacion", "prueba", "servicio", "salida"],
        )
        self.assertEqual(informe["servicio"]["materializacion"], "diferida")
        self.assertEqual(informe["servicio"][riesgo.DISPONIBLE_DESDE], "no evidenciado")
        self.assertEqual(informe["salida"]["archivos_escritos"], 0)


@unittest.skipUnless(TIENE_SKLEARN, MOTIVO_SKLEARN)
class PruebaCliEnSeco(BaseModelo):
    """``--seco`` calcula el lote, no conecta y no vuelca puntajes por fila."""

    def ejecutar(self, *argumentos: str, entorno: dict[str, str] | None = None):
        return soporte.ejecutar_publicador(
            *argumentos, cwd=self.temporal, entorno=entorno
        )

    def test_seco_resume_sin_conectar_ni_escribir(self) -> None:
        proceso = self.ejecutar("--datos", str(self.ruta), "--seco")
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        resumen = json.loads(proceso.stdout)
        self.assertEqual(resumen["modo"], "seco")
        self.assertEqual(resumen["puntajes_lote"], 16)
        self.assertEqual(resumen["modelo"], MODELO)
        self.assertEqual(resumen["particion"], PARTICION)
        self.assertRegex(resumen["version_modelo"], PATRON_VERSION)
        self.assertEqual(resumen["escrituras"], 0)
        self.assertIsNone(resumen["puntajes_insertados"])
        self.assertIsNone(resumen["evidencias_registradas"])
        self.assertIsNone(resumen["alertas_con_lectura"])
        self.assertNotIn("BAG-", proceso.stdout)
        self.assertNotIn("margenes", proceso.stdout)
        self.assertNotIn(str(self.ruta), proceso.stdout)
        # El modo seco no necesita DSN: no hay conexión.
        self.assertEqual(
            sorted(p.name for p in self.temporal.iterdir()),
            ["ml_features.csv"],
        )


class PruebaCliSinBase(unittest.TestCase):
    """Errores de entorno saneados; no requieren scikit-learn ni base."""

    def setUp(self) -> None:
        _exigir_publicador(self)
        self.temporal = Path(tempfile.mkdtemp(prefix="publicar-cli-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)

    def ejecutar(self, *argumentos: str, entorno: dict[str, str] | None = None):
        return soporte.ejecutar_publicador(
            *argumentos, cwd=self.temporal, entorno=entorno
        )

    def test_sin_dsn_falla_saneado_antes_de_entrenar(self) -> None:
        proceso = self.ejecutar(entorno={VARIABLE_DSN: ""})
        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertIn(VARIABLE_DSN, proceso.stderr)
        self.assertIn("error", proceso.stderr)
        self.assertNotIn("postgres://", proceso.stderr)
        self.assertNotIn("Traceback", proceso.stderr)

    def test_el_dsn_no_se_acepta_por_argv(self) -> None:
        proceso = self.ejecutar(
            "--dsn",
            "postgresql://lote:secreto@127.0.0.1:5432/base",
            entorno={VARIABLE_DSN: ""},
        )
        self.assertNotEqual(proceso.returncode, 0)
        self.assertEqual(proceso.stdout, "")
        self.assertNotIn("secreto", proceso.stderr)
        self.assertIn("--dsn", proceso.stderr)

    @unittest.skipIf(TIENE_PSYCOPG, "este caso mide el entorno sin psycopg 3")
    def test_sin_psycopg_el_error_es_explicito_y_saneado(self) -> None:
        proceso = self.ejecutar(
            entorno={VARIABLE_DSN: "host=127.0.0.1 port=1 dbname=no_existe user=lote"}
        )
        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("psycopg", proceso.stderr)
        self.assertNotIn("127.0.0.1", proceso.stderr)
        self.assertNotIn("Traceback", proceso.stderr)

    @unittest.skipUnless(TIENE_PSYCOPG, MOTIVO_PSYCOPG)
    def test_el_error_de_conexion_no_revela_el_dsn(self) -> None:
        dsn = "host=127.0.0.1 port=1 dbname=no_existe user=lote_offline"
        proceso = self.ejecutar(entorno={VARIABLE_DSN: dsn})
        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("no se pudo conectar", proceso.stderr)
        self.assertNotIn("127.0.0.1", proceso.stderr)
        self.assertNotIn("lote_offline", proceso.stderr)
        self.assertNotIn("Traceback", proceso.stderr)


# ---------------------------------------------------------------------------
# Publicación real contra el Postgres desechable
# ---------------------------------------------------------------------------
@unittest.skipUnless(TIENE_PSYCOPG, MOTIVO_PSYCOPG)
class PruebaPublicacionDb(unittest.TestCase):
    """Doble corrida, evidencia en dos transacciones y lector acotado."""

    pg: soporte.PostgresLocal = None  # type: ignore[assignment]

    @classmethod
    def setUpClass(cls) -> None:
        if not soporte.RUTA_PUBLICAR.is_file():
            raise unittest.SkipTest(f"falta el publicador {soporte.RUTA_PUBLICAR}")
        try:
            cls.pg = soporte.PostgresLocal()
            cls.pg.iniciar()
        except unittest.SkipTest:
            raise
        except Exception as error:  # base no disponible
            raise unittest.SkipTest(f"base desechable no disponible: {error}") from error
        try:
            _preparar(cls.pg)
        except Exception as error:
            cls.pg.detener()
            raise unittest.SkipTest(f"base desechable no preparada: {error}") from error

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.pg is not None:
            cls.pg.detener()

    # -- utilidades -------------------------------------------------------
    def setUp(self) -> None:
        _exigir_publicador(self)

    def conexion(self):
        import psycopg

        return psycopg.connect(self.pg.dsn(), connect_timeout=10)

    def ejecutar(self, sql: str) -> None:
        resultado = self.pg.psql(sql)
        self.assertEqual(resultado.codigo, 0, resultado.error)

    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def sembrar(self, filas) -> None:
        self.ejecutar(soporte.sql_insertar("vuelo", COLUMNAS_VUELO, _vuelos_de(filas)))
        self.ejecutar(
            soporte.sql_insertar("equipaje", COLUMNAS_EQUIPAJE, _equipajes_de(filas))
        )

    def sembrar_lote(self, prefijo: int):
        filas = _filas(prefijo)
        self.sembrar(filas)
        return filas, _lote(filas)

    def observado_en(self, equipaje_id: str) -> str:
        return self.escalar(
            "select to_char(observado_en at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
            "from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {soporte.literal(equipaje_id)}"
        )

    def crear_alerta(
        self,
        equipaje_id: str,
        vuelo_id: str,
        fecha_expr: str,
        *,
        caso_id: str,
        alerta_id: str,
        aeropuerto: str = "SCL",
    ) -> None:
        """Caso y alerta sintéticos con la misma ``fecha_alerta_utc`` (FK de 003)."""
        nodo = f"{aeropuerto}01"
        objetivo = f"{aeropuerto}06"
        self.ejecutar(
            f"""
            begin;
            insert into public.caso_busqueda (
                caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
                tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso)
            values (
                {soporte.literal(caso_id)}, {soporte.literal(equipaje_id)},
                {soporte.literal(vuelo_id)}, {fecha_expr},
                {soporte.literal(aeropuerto)}, 'ENTREGA_NO_CONFIRMADA',
                {soporte.literal(nodo)}, {soporte.literal(objetivo)}, 'ABIERTO');
            insert into public.alerta (
                alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc,
                aeropuerto, tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo,
                prioridad, estado_alerta, origen_alerta)
            values (
                {soporte.literal(alerta_id)}, {soporte.literal(caso_id)},
                {soporte.literal(equipaje_id)}, {soporte.literal(vuelo_id)},
                {fecha_expr}, {soporte.literal(aeropuerto)},
                'ENTREGA_NO_CONFIRMADA', {soporte.literal(nodo)},
                {soporte.literal(objetivo)}, 'ALTA', 'PENDIENTE_REVISION',
                'PRUEBA');
            commit;
            """
        )

    def leer(self, alerta_id: str, claims_valor: dict):
        lineas = [
            "\\set VERBOSITY verbose",
            "begin;",
            soporte.sql_claims(claims_valor),
            "set local role api_app;",
            "select coalesce(public.riesgo_publicado_alerta("
            f"{soporte.literal(alerta_id)})::text, 'NULL');",
            "rollback;",
        ]
        resultado = self.pg.psql("\n".join(lineas))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        # psql imprime el resultado de cada sentencia: `set_config` devuelve los
        # claims y el lector, la variante o el marcador NULL.
        lineas_salida = [linea for linea in resultado.salida.splitlines() if linea.strip()]
        ultima = lineas_salida[-1] if lineas_salida else "NULL"
        return None if ultima == "NULL" else json.loads(ultima)

    # -- doble corrida e idempotencia -------------------------------------
    def test_doble_corrida_no_duplica_ni_reescribe(self) -> None:
        filas, lote = self.sembrar_lote(1)
        with self.conexion() as conexion:
            primero = publicar.publicar(conexion, lote)
        self.assertEqual(primero.modo, "publicacion")
        self.assertEqual(primero.puntajes_lote, 16)
        self.assertEqual(primero.puntajes_insertados, 16)
        self.assertEqual(primero.puntajes_existentes, 0)
        self.assertEqual(primero.evidencias_registradas, 16)
        self.assertEqual(primero.evidencias_existentes, 0)
        self.assertIsInstance(primero.alertas_con_lectura, int)
        self.assertEqual(primero.escrituras, 2)

        with self.conexion() as conexion:
            segundo = publicar.publicar(conexion, lote)
        self.assertEqual(segundo.puntajes_insertados, 0)
        self.assertEqual(segundo.puntajes_existentes, 16)
        self.assertEqual(segundo.evidencias_registradas, 0)
        self.assertEqual(segundo.evidencias_existentes, 16)
        self.assertEqual(segundo.puntajes_lote, 16)
        # Nada nuevo que leer: la cuenta de alertas legibles no cambia.
        self.assertEqual(
            segundo.alertas_con_lectura, primero.alertas_con_lectura
        )

        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                "where equipaje_id like 'BAG-91%'"
            ),
            "16",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                "where equipaje_id like 'BAG-91%'"
            ),
            "16",
        )
        # Append-only: ninguna corrida reescribe la evidencia ya registrada.
        for sentencia in (
            "update public.puntaje_riesgo set puntaje = 0 where equipaje_id like 'BAG-91%';",
            "delete from public.puntaje_riesgo where equipaje_id like 'BAG-91%';",
            "update public.publicacion_puntaje_riesgo set observado_en = now() "
            "where equipaje_id like 'BAG-91%';",
            "delete from public.publicacion_puntaje_riesgo where equipaje_id like 'BAG-91%';",
        ):
            with self.subTest(sentencia=sentencia):
                resultado = self.pg.psql(
                    "\\set VERBOSITY verbose\nbegin;\n" + sentencia + "\nrollback;"
                )
                self.assertNotEqual(resultado.codigo, 0)
                self.assertIn(SQLSTATE_CHECK, resultado.error)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                "where equipaje_id like 'BAG-91%'"
            ),
            "16",
        )
        # El lote trae 48 filas: solo 16 son de la partición de prueba.
        self.assertEqual(len(filas), 48)

    # -- solo la partición de prueba --------------------------------------
    def test_no_publica_maletas_fuera_de_la_particion_de_prueba(self) -> None:
        filas, lote = self.sembrar_lote(2)
        with self.conexion() as conexion:
            resumen = publicar.publicar(conexion, lote)
        self.assertEqual(resumen.puntajes_insertados, 16)
        for particion in ("entrenamiento", "validacion"):
            ids = [fila["equipaje_id"] for fila in filas if fila["particion"] == particion]
            self.assertTrue(ids)
            with self.subTest(particion=particion):
                self.assertEqual(
                    self.escalar(
                        "select count(*) from public.puntaje_riesgo where equipaje_id in ("
                        + ", ".join(soporte.literal(i) for i in ids)
                        + ")"
                    ),
                    "0",
                )
        self.assertEqual(
            self.escalar(
                "select count(distinct particion) from public.puntaje_riesgo "
                "where equipaje_id like 'BAG-92%'"
            ),
            "1",
        )
        # El corte de cada fila es el de su propia fila del CSV.
        corte = self.escalar(
            "select to_char(corte_utc at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') from public.puntaje_riesgo "
            "where equipaje_id = "
            + soporte.literal(filas[-1]["equipaje_id"])
        )
        self.assertEqual(
            corte,
            _iso(datetime.fromisoformat(filas[-1]["fecha_corte_utc"])),
        )
        # Metadatos y procedencia held-out que exige 005.
        self.assertEqual(
            self.escalar(
                "select modelo || '|' || procedencia || '|' || particion || '|' || "
                "version_modelo from public.puntaje_riesgo where equipaje_id = "
                + soporte.literal(filas[-1]["equipaje_id"])
            ),
            f"{MODELO}|{PROCEDENCIA}|{PARTICION}|sk-prueba-1",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo where equipaje_id like 'BAG-92%' "
                "and (disponible_desde is null or txid_insercion is null)"
            ),
            "0",
        )

    # -- evidencia: una por puntaje y solo tras el COMMIT -----------------
    def test_la_evidencia_se_registra_una_vez_por_puntaje_y_tras_el_commit(self) -> None:
        _, lote = self.sembrar_lote(3)
        with self.conexion() as conexion:
            publicar.publicar(conexion, lote)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                "where equipaje_id like 'BAG-93%'"
            ),
            "16",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                "where equipaje_id like 'BAG-93%'"
            ),
            "16",
        )
        # La evidencia copia exactamente la inserción observada y llega después
        # de la disponibilidad registrada.
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo p "
                "join public.publicacion_puntaje_riesgo pb using (equipaje_id, vuelo_id) "
                "where p.equipaje_id like 'BAG-93%' "
                "and pb.txid_insercion_puntaje = p.txid_insercion "
                "and pb.observado_en >= p.disponible_desde"
            ),
            "16",
        )
        # Control negativo de la regla dura: en la misma transacción, la
        # evidencia se rechaza y no deja fila.
        equipaje_id, vuelo_id = "BAG-939901", "VUE-9399"
        self.ejecutar(
            soporte.sql_insertar("vuelo", COLUMNAS_VUELO, _vuelos_de([
                {"vuelo_id": vuelo_id}
            ]))
        )
        self.ejecutar(
            soporte.sql_insertar("equipaje", COLUMNAS_EQUIPAJE, _equipajes_de([
                {"equipaje_id": equipaje_id, "vuelo_id": vuelo_id,
                 "anticipacion_checkin_min": "90", "peso_kg": "12.0"}
            ]))
        )
        resultado = self.pg.psql(
            "\\set VERBOSITY verbose\nbegin;\n"
            "insert into public.puntaje_riesgo (equipaje_id, vuelo_id, puntaje, umbral, "
            "modelo, version_modelo, procedencia, particion, corte_utc) values ("
            f"{soporte.literal(equipaje_id)}, {soporte.literal(vuelo_id)}, 0.5, 0.1, "
            f"{soporte.literal(MODELO)}, 'sk-prueba-1', {soporte.literal(PROCEDENCIA)}, "
            f"{soporte.literal(PARTICION)}, '2026-09-01T12:00:00Z');\n"
            "insert into public.publicacion_puntaje_riesgo (equipaje_id, vuelo_id) values ("
            f"{soporte.literal(equipaje_id)}, {soporte.literal(vuelo_id)});\n"
            "commit;\n"
        )
        self.assertNotEqual(resultado.codigo, 0)
        self.assertIn(SQLSTATE_CHECK, resultado.error)
        self.assertIn("misma transacción", resultado.error)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {soporte.literal(equipaje_id)}"
            ),
            "0",
        )

    # -- lector acotado ---------------------------------------------------
    def test_el_lector_solo_publica_lo_observado_antes_de_la_alerta(self) -> None:
        filas, lote = self.sembrar_lote(4)
        with self.conexion() as conexion:
            publicar.publicar(conexion, lote)
        prueba = [f for f in filas if f["particion"] == PARTICION]
        fila = prueba[0]
        observado = self.observado_en(fila["equipaje_id"])
        self.assertTrue(observado)
        margen = next(
            p.puntaje for p in lote.puntajes if p.equipaje_id == fila["equipaje_id"]
        )
        self.crear_alerta(
            fila["equipaje_id"],
            fila["vuelo_id"],
            f"(select observado_en from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {soporte.literal(fila['equipaje_id'])})",
            caso_id="CAS-9401",
            alerta_id="ALT-94001",
        )
        variante = self.leer(
            "ALT-94001", soporte.claims(soporte.OPERADOR, "SCL")
        )
        self.assertEqual(
            variante,
            {
                "disponible": True,
                "puntaje": margen,
                "umbral": UMBRAL,
                "supera_umbral": margen >= UMBRAL,
                "modelo": MODELO,
                "corte_utc": _iso(datetime.fromisoformat(fila["fecha_corte_utc"])),
            },
        )
        # La misma pareja, con una alerta anterior a la observación (y ya
        # visible al corte): sigue sin puntaje, sin distinguir el motivo.
        self.crear_alerta(
            fila["equipaje_id"],
            fila["vuelo_id"],
            f"(select observado_en - interval '1 minute' "
            f"from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {soporte.literal(fila['equipaje_id'])})",
            caso_id="CAS-9402",
            alerta_id="ALT-94002",
        )
        self.assertIsNone(self.leer("ALT-94002", soporte.claims(soporte.OPERADOR, "SCL")))
        # Y un rol sin acceso al detalle nunca recibe el puntaje.
        self.assertIsNone(self.leer("ALT-94001", soporte.claims("presentador", "SCL")))

    def test_las_alertas_historicas_de_la_semilla_siguen_sin_puntaje(self) -> None:
        alertas = self.pg.filas(
            "select alerta_id || '|' || aeropuerto from public.alerta "
            "where alerta_id not like 'ALT-9%' order by alerta_id"
        )
        self.assertEqual(len(alertas), 30)
        for linea in alertas:
            alerta_id, aeropuerto = linea.split("|")
            with self.subTest(alerta_id=alerta_id):
                self.assertIsNone(
                    self.leer(alerta_id, soporte.claims(soporte.OPERADOR, aeropuerto))
                )

    def test_el_resumen_cuenta_las_alertas_que_podrian_leer(self) -> None:
        filas, lote = self.sembrar_lote(5)
        with self.conexion() as conexion:
            primero = publicar.publicar(conexion, lote)
        legibles_antes = primero.alertas_con_lectura
        self.assertIsInstance(legibles_antes, int)
        prueba = [f for f in filas if f["particion"] == PARTICION]
        fila = prueba[0]
        self.crear_alerta(
            fila["equipaje_id"],
            fila["vuelo_id"],
            f"(select observado_en from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {soporte.literal(fila['equipaje_id'])})",
            caso_id="CAS-9501",
            alerta_id="ALT-95001",
        )
        with self.conexion() as conexion:
            segundo = publicar.publicar(conexion, lote)
        self.assertEqual(segundo.puntajes_insertados, 0)
        self.assertEqual(segundo.evidencias_registradas, 0)
        # Una alerta más (la sintética, con fecha igual a la observación) puede
        # leer su puntaje; el resto de la base no cambió.
        self.assertEqual(segundo.alertas_con_lectura, legibles_antes + 1)
        self.assertIsNotNone(
            self.leer("ALT-95001", soporte.claims(soporte.OPERADOR, "SCL"))
        )

    # -- límite honesto de este árbol -------------------------------------
    @unittest.skipIf(TIENE_SKLEARN, "este caso mide el entorno sin scikit-learn")
    def test_sin_el_entorno_del_lote_el_error_es_explicito(self) -> None:
        filas = _filas(6)
        self.sembrar(filas)
        temporal = Path(tempfile.mkdtemp(prefix="publicar-entorno-"))
        self.addCleanup(shutil.rmtree, temporal, True)
        ruta = soporte.escribir_csv(temporal / "ml_features.csv", filas)
        proceso = soporte.ejecutar_publicador(
            "--datos", str(ruta), cwd=ruta.parent,
            entorno={VARIABLE_DSN: self.pg.dsn()},
        )
        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("scikit-learn", proceso.stderr)
        self.assertNotIn("Traceback", proceso.stderr)
        self.assertNotIn("127.0.0.1", proceso.stderr)


def _preparar(pg: soporte.PostgresLocal) -> None:
    """001 → roles de Supabase → 002, 003, 005 y 007 → fixtures históricos."""
    resultado = pg.aplicar("001_esquema.sql")
    if resultado.codigo != 0:
        raise soporte.ErrorPostgres(f"001: {resultado.error.strip()}")
    privilegios = pg.simular_privilegios_supabase()
    if privilegios.codigo != 0:
        raise soporte.ErrorPostgres(f"roles de Supabase: {privilegios.error.strip()}")
    for nombre in soporte.MIGRACIONES_PUBLICAR[1:]:
        resultado = pg.aplicar(nombre)
        if resultado.codigo != 0:
            raise soporte.ErrorPostgres(f"{nombre}: {resultado.error.strip()}")

    columnas_alerta, alertas = soporte.leer_csv(
        soporte.DIR_DATOS / "agentes" / "alertas.csv"
    )
    columnas_caso, casos = soporte.leer_csv(
        soporte.DIR_DATOS / "busqueda" / "casos_busqueda.csv"
    )
    columnas_nodo, nodos = soporte.leer_csv(
        soporte.DIR_DATOS / "busqueda" / "nodos.csv"
    )
    columnas_equipaje, equipajes = soporte.leer_csv(
        soporte.DIR_DATOS / "base" / "equipajes.csv"
    )
    columnas_vuelo, vuelos = soporte.leer_csv(
        soporte.DIR_DATOS / "base" / "vuelos.csv"
    )
    casos_ids = {alerta["caso_id"] for alerta in alertas}
    equipajes_ids = {alerta["equipaje_id"] for alerta in alertas}
    vuelos_ids = {alerta["vuelo_id"] for alerta in alertas}
    fixture = "\n".join(
        [
            soporte.sql_insertar(
                "vuelo", columnas_vuelo,
                [vuelo for vuelo in vuelos if vuelo["vuelo_id"] in vuelos_ids],
            ),
            soporte.sql_insertar(
                "equipaje", columnas_equipaje,
                [e for e in equipajes if e["equipaje_id"] in equipajes_ids],
            ),
            soporte.sql_insertar("nodo", columnas_nodo, nodos),
            soporte.sql_insertar(
                "caso_busqueda", columnas_caso,
                [caso for caso in casos if caso["caso_id"] in casos_ids],
            ),
            soporte.sql_insertar("alerta", columnas_alerta, alertas),
        ]
    )
    resultado = pg.psql(fixture)
    if resultado.codigo != 0:
        raise soporte.ErrorPostgres(f"fixtures históricos: {resultado.error.strip()}")


if __name__ == "__main__":
    unittest.main()
