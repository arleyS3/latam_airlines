#!/usr/bin/env python3
"""El cargador explícito de la auditoría del modelo (T4 · S1).

El publicador offline **no** escribe en la base viva del API (``api/ml/publicar.py``
se niega con código ``3`` cuando el destino es ``DATABASE_URL``), y
``GET /api/v1/modelo/metricas`` responde ``404 NO_ENCONTRADO`` mientras la
auditoría ``public.metricas_modelo`` esté vacía: ese ``404`` es el contrato
documentado de la ruta, no un hueco. Lo que faltaba era el **camino de
publicación**: un artefacto portable que salga del lote y un comando explícito
que lo aplique al despliegue. Este módulo lo prueba de punta a punta, en ese
orden, sobre el Postgres 16 desechable de :mod:`soporte` y **sin** ninguna base
real:

1. **Antes del cargador, el ``404``.** La base del despliegue está sembrada, con
   ``012_metricas_modelo.sql`` aplicada y sin ninguna fila de auditoría: la ruta
   responde ``404 NO_ENCONTRADO`` con el sobre de error de §4.3.
2. **El artefacto sale del lote.** ``publicar.metricas_del_lote`` (los conteos
   **observados** en el almacén del lote) se escribe con
   ``publicar.exportar_artefacto`` como JSON portable: solo agregados del lote,
   sin puntajes por fila, sin el instante del servidor y sin la bandera
   ``puntajes_legibles`` (la calcula el despliegue, no el lote).
3. **El cargador es lo que cambia el estado.** ``api/ml/cargar_metricas.py``
   valida el artefacto completo y lo aplica al despliegue en **una** transacción
   con ``ON CONFLICT DO NOTHING``. Después, la misma ruta responde ``200`` con
   las métricas del lote; en medio no cambia ningún comportamiento de la ruta.
4. **Es idempotente y dice cuál es la publicación vigente.** La segunda corrida
   informa ``insertados: 0`` y no reescribe ``calculado_en``; con dos lotes
   cargados, ``metricas_modelo_ultimas()`` sirve el **último cargado**, y el
   resumen del cargador nombra esa publicación.
5. **Falla cerrado.** Un artefacto fuera de contrato sale con código ``2`` y no
   deja ninguna fila; sin ``METRICAS_MODELO_DSN`` el cargador **no** adivina el
   destino con ``DATABASE_URL`` (código ``3``, mensaje saneado) y no escribe.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_cargar_metricas.py" -v

Las pruebas de la ruta se omiten con motivo explícito si el intérprete no tiene
``fastapi``/``httpx``. Si Docker o la imagen ``postgres:16-alpine`` no están
disponibles, la clase se omite con motivo explícito. Nunca se contacta Supabase
ni ninguna base viva.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator

DIRECTORIO_PRUEBAS = Path(__file__).resolve().parent
DIRECTORIO_ML = DIRECTORIO_PRUEBAS.parents[1] / "ml"
RAIZ_PRUEBAS = DIRECTORIO_PRUEBAS.parent
RAIZ_API = RAIZ_PRUEBAS.parent
for ruta in (DIRECTORIO_ML, DIRECTORIO_PRUEBAS, RAIZ_API):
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


def _cargar(nombre: str, ruta: Path) -> ModuleType:
    """Carga un módulo de apoyo commiteado sin copiarlo ni instalarlo."""

    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    if especificacion is None or especificacion.loader is None:  # pragma: no cover
        raise ImportError(f"no se pudo cargar {ruta}")
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


try:
    from fastapi.testclient import TestClient  # noqa: E402

    #: Arnés HTTP commiteado de ``modelo_http``: app real, tokens firmados y
    #: nada de red. Se importa **de solo lectura**; la base es la de
    #: :mod:`soporte`.
    LECTOR = _cargar("cargar_metricas_http", RAIZ_PRUEBAS / "modelo_http" / "soporte.py")
except Exception as _error_lector:  # noqa: BLE001 - la omisión explica el motivo
    TestClient = None  # type: ignore[assignment,misc]
    LECTOR = None  # type: ignore[assignment]
    _ERROR_LECTOR = (
        "requiere un intérprete con fastapi y httpx (por ejemplo api/.venv): "
        f"{_error_lector}"
    )
else:
    _ERROR_LECTOR = ""

try:  # el cargador y el arnés hablan con Postgres por psycopg 3
    import psycopg  # noqa: E402,F401

    _ERROR_PSYCOPG = ""
except Exception as _error_psycopg:  # noqa: BLE001 - la omisión explica el motivo
    _ERROR_PSYCOPG = (
        "requiere un intérprete con psycopg 3 (api/.venv); api/ml/.venv tiene "
        f"el entorno del lote y no el controlador: {_error_psycopg}"
    )

#: Ruta publicada por ``app/routers/modelo.py`` bajo el prefijo ``/api/v1``.
RUTA = "/api/v1/modelo/metricas"
RECURSO = "modelo.metricas"
MODELO = "SVM-RBF-C0.1"
PARTICION = "prueba"
UMBRAL = -0.4

#: Cargador explícito del artefacto portable (la pieza que esta unidad agrega).
RUTA_CARGAR_METRICAS = DIRECTORIO_ML / "cargar_metricas.py"

#: Variables de entorno de los tres DSN (nunca se pasan por ``argv``).
VARIABLE_DSN = "METRICAS_MODELO_DSN"
VARIABLE_DSN_LOTE = "PUNTAJE_RIESGO_DSN"
VARIABLE_DSN_API = "DATABASE_URL"

#: Migración que crea la auditoría y su única lectura acotada.
MIGRACION_METRICAS = "012_metricas_modelo.sql"
#: Base del despliegue: aquí aplica el cargador y aquí lee la ruta.
BASE_DESPLIEGUE = "latam_despliegue"

#: Marca del artefacto portable que emite ``publicar.py --exportar-destino``.
FORMATO_ARTEFACTO = "metricas_modelo/1"
#: Claves exactas del artefacto, en su orden. Ni ``calculado_en`` (lo fija el
#: servidor del despliegue) ni ``puntajes_legibles`` (lo calcula el despliegue).
CLAVES_ARTEFACTO = [
    "formato",
    "modelo",
    "version_modelo",
    "umbral",
    "particion",
    "filas_entrenamiento",
    "filas_validacion",
    "filas_prueba",
    "f2_validacion",
    "ap_validacion",
    "puntajes_publicados",
    "evidencias_registradas",
]
#: Forma de ``calculado_en`` en el contrato (§4.2).
PATRON_INSTANTE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

SUJETO = "99999999-9999-4999-8999-999999999999"
#: Claim del rol que lee la auditoría del modelo (§8).
CABECERA_ROL = "operador"
CABECERA_AEROPUERTO = "SCL"

#: Corte de las predictivas del lote: en el pasado, para que una alerta emitida
#: hoy pueda leer el puntaje (``007`` exige ``corte_utc <= fecha_alerta_utc``).
CORTE = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=2)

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

#: Mensaje único del cargador cuando falta el DSN explícito del despliegue.
MENSAJE_SIN_DSN = (
    f"error: falta {VARIABLE_DSN}: exporte el DSN del despliegue que recibe la "
    "auditoría; nunca se acepta por argumentos, nunca se imprime y no se toma "
    f"de {VARIABLE_DSN_API}.\n"
)
#: Mensaje único del cargador cuando el destino no tiene la migración ``012``.
MENSAJE_SIN_TABLA = (
    "error: el destino no tiene public.metricas_modelo: aplique "
    "012_metricas_modelo.sql antes de cargar el artefacto.\n"
)


def ejecutar_cargador(
    *argumentos: str, cwd: Path, entorno: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Lanza ``api/ml/cargar_metricas.py`` como proceso aparte.

    El entorno del proceso de pruebas se limpia de los tres DSN del camino
    (``METRICAS_MODELO_DSN``, ``PUNTAJE_RIESGO_DSN`` y ``DATABASE_URL``) para que
    ninguna corrida herede un destino por accidente; ``entorno`` agrega solo lo
    que la prueba declara.
    """

    limpio = {
        clave: valor
        for clave, valor in os.environ.items()
        if clave not in (VARIABLE_DSN, VARIABLE_DSN_LOTE, VARIABLE_DSN_API)
    }
    return subprocess.run(
        [sys.executable, str(RUTA_CARGAR_METRICAS), *argumentos],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env={**limpio, **(entorno or {})},
    )


def _afirmar_migracion(resultado: Any, nombre: str, base: str) -> None:
    if resultado.codigo != 0:
        raise soporte.ErrorPostgres(
            f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
        )


def _preparar(pg: soporte.PostgresLocal, base: str) -> None:
    """``001`` → roles de Supabase → ``002``, ``003``, ``005``, ``007`` → ``012``."""

    _afirmar_migracion(
        pg.aplicar(soporte.MIGRACIONES_PUBLICAR[0], base=base),
        soporte.MIGRACIONES_PUBLICAR[0],
        base,
    )
    roles = pg.crear_rol_api()
    if roles.codigo != 0:
        raise soporte.ErrorPostgres(f"rol de acceso: {roles.error.strip()}")
    privilegios = pg.simular_privilegios_supabase(base=base)
    if privilegios.codigo != 0:
        raise soporte.ErrorPostgres(f"roles de Supabase: {privilegios.error.strip()}")
    for nombre in soporte.MIGRACIONES_PUBLICAR[1:] + (MIGRACION_METRICAS,):
        _afirmar_migracion(pg.aplicar(nombre, base=base), nombre, base)


class PruebaCargaDeMetricasDb(unittest.TestCase):
    """El artefacto portable cierra el hueco: ``404`` antes, métricas después."""

    pg: soporte.PostgresLocal = None  # type: ignore[assignment]
    CLAVES: Any = None
    _correlativo = 0

    @classmethod
    def setUpClass(cls) -> None:
        if publicar is None:
            raise unittest.SkipTest(_ERROR_PUBLICADOR)
        if _ERROR_PSYCOPG:
            raise unittest.SkipTest(_ERROR_PSYCOPG)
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
            # El almacén del lote es el del publicador: base desechable separada
            # de la del despliegue, que es justo lo que su guarda exige.
            _preparar(cls.pg, soporte.BASE_POSTGRES)
        except Exception as error:
            cls.pg.detener()
            raise unittest.SkipTest(f"base desechable no preparada: {error}") from error
        if LECTOR is not None:
            cls.CLAVES = LECTOR.autenticacion.Claves()

    @classmethod
    def tearDownClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        if cls.pg is not None:
            cls.pg.detener()

    # -- utilidades -------------------------------------------------------
    def setUp(self) -> None:
        if publicar is None:
            self.fail(_ERROR_PUBLICADOR)
        if not RUTA_CARGAR_METRICAS.is_file():
            self.fail(
                f"falta el cargador {RUTA_CARGAR_METRICAS}: sin él no hay camino "
                "de publicación y la ruta sigue en 404 en un despliegue fresco"
            )
        self.temporal = Path(tempfile.mkdtemp(prefix="metricas-carga-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)

    def base_nueva(self) -> str:
        """Base del despliegue, sembrada y preparada, única por prueba."""

        type(self)._correlativo += 1
        base = f"{BASE_DESPLIEGUE}_{type(self)._correlativo}"
        creada = self.pg.crear_base(base)
        if creada.codigo != 0:
            self.fail(f"no se creó {base}: {creada.error.strip()}")
        _preparar(self.pg, base)
        return base

    def conexion(self, base: str | None = None, usuario: str | None = None):
        import psycopg

        return psycopg.connect(
            self.pg.dsn(usuario or soporte.USUARIO_LOTE, base=base or soporte.BASE_POSTGRES),
            connect_timeout=10,
        )

    def ejecutar(self, sql: str, base: str | None = None) -> None:
        resultado = self.pg.psql(sql, base=base or soporte.BASE_POSTGRES)
        self.assertEqual(resultado.codigo, 0, resultado.error)

    def escalar(self, sql: str, base: str | None = None) -> str:
        return self.pg.escalar(sql, base=base or soporte.BASE_POSTGRES)

    def auditorias(self, base: str) -> str:
        return self.escalar("select count(*) from public.metricas_modelo", base=base)

    # -- escenario: 8 maletas de la partición de prueba en 2 vuelos -------
    def puntajes(self, prefijo: str, maletas: int = 8, vuelos: int = 2):
        """Puntajes sintéticos de ``prueba`` con ids que respetan el esquema."""

        margenes = [-1.5 + 0.05 * indice for indice in range(maletas)]
        return tuple(
            publicar.Puntaje(
                equipaje_id=f"BAG-{prefijo}{indice + 1:04d}",
                vuelo_id=f"VUE-{prefijo}{indice // (maletas // vuelos):02d}",
                corte_utc=CORTE,
                puntaje=round(margenes[indice], 6),
                particion=PARTICION,
            )
            for indice in range(maletas)
        )

    def lote(self, puntajes, *, version: str, umbral: float = UMBRAL):
        """Lote con el informe que la auditoría exige (particiones, F2 y AP)."""

        return publicar.Lote(
            modelo=MODELO,
            version_modelo=version,
            umbral=umbral,
            puntajes=puntajes,
            filas_entrenamiento=48,
            filas_validacion=16,
            filas_prueba=len(puntajes),
            f2_validacion=0.712345,
            ap_validacion=0.54321,
        )

    def sembrar(self, puntajes, base: str) -> None:
        """Vuelos y maletas de los que cuelgan los puntajes (claves foráneas)."""

        vuelos = sorted({puntaje.vuelo_id for puntaje in puntajes})
        self.ejecutar(
            soporte.sql_insertar(
                "vuelo",
                COLUMNAS_VUELO,
                [
                    {
                        "vuelo_id": vuelo_id,
                        "fecha_operacion": "2026-09-01",
                        "origen": "SCL",
                        "destino": "LIM",
                        "salida_programada_utc": "2026-09-01T10:00:00Z",
                        "salida_real_utc": "2026-09-01T10:05:00Z",
                        "llegada_programada_utc": "2026-09-01T15:00:00Z",
                        "llegada_real_utc": "2026-09-01T15:05:00Z",
                        "retraso_salida_min": "5",
                        "retraso_llegada_min": "5",
                        "cantidad_equipajes": str(len(puntajes)),
                    }
                    for vuelo_id in vuelos
                ],
            ),
            base=base,
        )
        self.ejecutar(
            soporte.sql_insertar(
                "equipaje",
                COLUMNAS_EQUIPAJE,
                [
                    {
                        "equipaje_id": puntaje.equipaje_id,
                        "vuelo_id": puntaje.vuelo_id,
                        "fecha_checkin_utc": "2026-09-01T07:00:00Z",
                        "anticipacion_checkin_min": "90",
                        "peso_kg": "12.00",
                        "tipo_equipaje": "Regular",
                    }
                    for puntaje in puntajes
                ],
            ),
            base=base,
        )

    # -- el artefacto sale del lote, nunca de la base viva ----------------
    def producir_artefacto(self, *, version: str, prefijo: str) -> Path:
        """Publica en el almacén del lote y exporta el artefacto portable.

        Usa el mismo camino que ``main --metricas --exportar-destino``: puntaje,
        evidencia y auditoría, cada paso en su transacción, y después la
        exportación. El artefacto se escribe fuera del árbol de trabajo.
        """

        puntajes = self.puntajes(prefijo)
        lote = self.lote(puntajes, version=version)
        self.sembrar(puntajes, soporte.BASE_POSTGRES)
        with self.conexion() as conexion:
            publicar.publicar(conexion, lote)
            auditoria = publicar.metricas_del_lote(conexion, lote)
            self.assertTrue(publicar.registrar_metricas(conexion, auditoria))
        destino = self.temporal / f"metricas-{version}.json"
        publicar.exportar_artefacto(auditoria, destino)
        return destino

    # -- lector HTTP: app real, token firmado, base desechable ------------
    def cabecera(self) -> dict[str, str]:
        return LECTOR.cabecera(
            LECTOR.token(
                self.CLAVES,
                sub=SUJETO,
                rol=CABECERA_ROL,
                aeropuerto=CABECERA_AEROPUERTO,
            )
        )

    @contextmanager
    def cliente(self, base: str) -> Iterator[Any]:
        """App real con ``DATABASE_URL`` apuntando a la base indicada."""

        with self.cliente_dsn(self.pg.dsn(soporte.USUARIO_API, base=base)) as cliente:
            yield cliente

    @contextmanager
    def cliente_dsn(self, dsn: str) -> Iterator[Any]:
        previo = os.environ.get(VARIABLE_DSN_API)
        os.environ[VARIABLE_DSN_API] = dsn
        try:
            app = LECTOR.crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop(VARIABLE_DSN_API, None)
            else:
                os.environ[VARIABLE_DSN_API] = previo

    def afirmar_datos(self, respuesta: Any) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        return sobre["datos"]

    def afirmar_404(self, respuesta: Any) -> None:
        self.assertEqual(respuesta.status_code, 404, respuesta.text)
        sobre = respuesta.json()
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], "NO_ENCONTRADO")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})

    # -- 1. antes del cargador: el 404 documentado ------------------------
    @unittest.skipUnless(LECTOR is not None, _ERROR_LECTOR)
    def test_antes_del_cargador_la_ruta_documenta_el_404(self) -> None:
        base = self.base_nueva()
        puntajes = self.puntajes("61")
        self.sembrar(puntajes, base)
        # La migración está instalada y la auditoría está vacía: lo que falta es
        # publicar, no instalar (un 503 sería lo otro).
        self.assertEqual(
            self.escalar(
                "select to_regprocedure('public.metricas_modelo_ultimas()') "
                "is not null",
                base=base,
            ),
            "t",
        )
        self.assertEqual(self.auditorias(base), "0")

        with self.cliente(base) as cliente:
            respuesta = cliente.get(RUTA, headers=self.cabecera())

        self.afirmar_404(respuesta)

    # -- 2. el cargador es lo que cambia el estado ------------------------
    @unittest.skipUnless(LECTOR is not None, _ERROR_LECTOR)
    def test_el_cargador_aplica_el_artefacto_y_la_ruta_lo_sirve(self) -> None:
        base = self.base_nueva()
        artefacto = self.producir_artefacto(version="sk-carga-1", prefijo="62")
        with self.cliente(base) as cliente:
            self.afirmar_404(cliente.get(RUTA, headers=self.cabecera()))

        # El plan no escribe: valida el artefacto y publica el resumen.
        plan = ejecutar_cargador(
            "--datos", str(artefacto), "--seco", cwd=self.temporal
        )
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertEqual(plan.stderr, "")
        resumen_plan = json.loads(plan.stdout)
        self.assertEqual(resumen_plan["modo"], "seco")
        self.assertEqual(resumen_plan["insertados"], None)
        self.assertEqual(resumen_plan["existentes"], None)
        self.assertEqual(resumen_plan["escrituras"], 0)
        self.assertEqual(self.auditorias(base), "0")

        carga = ejecutar_cargador(
            "--datos",
            str(artefacto),
            cwd=self.temporal,
            entorno={VARIABLE_DSN: self.pg.dsn(base=base)},
        )
        self.assertEqual(carga.returncode, 0, carga.stderr)
        self.assertEqual(carga.stderr, "")

        resumen = json.loads(carga.stdout)
        self.assertEqual(list(resumen), CLAVES_RESUMEN)
        self.assertEqual(resumen["modo"], "carga")
        self.assertEqual(resumen["archivo"], str(artefacto))
        self.assertEqual(resumen["formato"], FORMATO_ARTEFACTO)
        self.assertEqual(resumen["modelo"], MODELO)
        self.assertEqual(resumen["version_modelo"], "sk-carga-1")
        self.assertEqual(resumen["particion"], PARTICION)
        self.assertAlmostEqual(resumen["umbral"], UMBRAL, places=6)
        self.assertEqual(resumen["filas_entrenamiento"], 48)
        self.assertEqual(resumen["filas_validacion"], 16)
        self.assertEqual(resumen["filas_prueba"], 8)
        self.assertAlmostEqual(resumen["f2_validacion"], 0.712345, places=6)
        self.assertAlmostEqual(resumen["ap_validacion"], 0.54321, places=6)
        self.assertEqual(resumen["puntajes_publicados"], 8)
        self.assertEqual(resumen["evidencias_registradas"], 8)
        self.assertEqual(resumen["insertados"], 1)
        self.assertEqual(resumen["existentes"], 0)
        self.assertEqual(resumen["escrituras"], 1)
        self.assertEqual(resumen["destino"], "public.metricas_modelo")
        self.assertIs(resumen["es_la_publicacion_vigente"], True)
        self.assertEqual(resumen["vigente"]["version_modelo"], "sk-carga-1")
        self.assertRegex(resumen["vigente"]["calculado_en"], PATRON_INSTANTE)

        with self.cliente(base) as cliente:
            respuesta = cliente.get(RUTA, headers=self.cabecera())

        datos = self.afirmar_datos(respuesta)
        self.assertEqual(list(datos), CLAVES_DATOS)
        self.assertEqual(datos["modelo"], MODELO)
        self.assertEqual(datos["version_modelo"], "sk-carga-1")
        self.assertEqual(datos["particion"], PARTICION)
        self.assertAlmostEqual(datos["umbral"], UMBRAL, places=6)
        self.assertEqual(datos["filas_entrenamiento"], 48)
        self.assertEqual(datos["filas_validacion"], 16)
        self.assertEqual(datos["filas_prueba"], 8)
        self.assertAlmostEqual(datos["f2_validacion"], 0.712345, places=6)
        self.assertAlmostEqual(datos["ap_validacion"], 0.54321, places=6)
        self.assertEqual(datos["puntajes_publicados"], 8)
        self.assertEqual(datos["evidencias_registradas"], 8)
        self.assertEqual(datos["calculado_en"], resumen["vigente"]["calculado_en"])
        # El lote se publicó en su propio almacén; este despliegue no tiene
        # puntajes, así que la bandera del sistema sigue en falso.
        self.assertIs(datos["puntajes_legibles"], False)
        # Una lectura autorizada sí publica validador (el 404 de arriba, no).
        self.assertIsNotNone(respuesta.headers.get("etag"))

    # -- 3. idempotencia: repetir no cambia el estado ---------------------
    @unittest.skipUnless(LECTOR is not None, _ERROR_LECTOR)
    def test_repetir_la_carga_no_cambia_el_estado(self) -> None:
        base = self.base_nueva()
        artefacto = self.producir_artefacto(version="sk-carga-2", prefijo="63")
        entorno = {VARIABLE_DSN: self.pg.dsn(base=base)}

        primera = ejecutar_cargador(
            "--datos", str(artefacto), cwd=self.temporal, entorno=entorno
        )
        self.assertEqual(primera.returncode, 0, primera.stderr)
        with self.cliente(base) as cliente:
            calculado_en = self.afirmar_datos(
                cliente.get(RUTA, headers=self.cabecera())
            )["calculado_en"]

        segunda = ejecutar_cargador(
            "--datos", str(artefacto), cwd=self.temporal, entorno=entorno
        )
        self.assertEqual(segunda.returncode, 0, segunda.stderr)
        resumen = json.loads(segunda.stdout)
        self.assertEqual(resumen["insertados"], 0)
        self.assertEqual(resumen["existentes"], 1)
        self.assertEqual(resumen["escrituras"], 0)
        # La fila existente conserva su instante: el cargador no la reescribe.
        self.assertEqual(resumen["vigente"]["calculado_en"], calculado_en)

        self.assertEqual(self.auditorias(base), "1")
        with self.cliente(base) as cliente:
            datos = self.afirmar_datos(cliente.get(RUTA, headers=self.cabecera()))
        self.assertEqual(datos["calculado_en"], calculado_en)
        self.assertEqual(datos["version_modelo"], "sk-carga-2")

    # -- 4. la publicación vigente es la última cargada -------------------
    @unittest.skipUnless(LECTOR is not None, _ERROR_LECTOR)
    def test_la_publicacion_vigente_es_la_ultima_cargada(self) -> None:
        base = self.base_nueva()
        primera = self.producir_artefacto(version="sk-carga-3", prefijo="64")
        segunda = self.producir_artefacto(version="sk-carga-4", prefijo="65")
        entorno = {VARIABLE_DSN: self.pg.dsn(base=base)}

        for artefacto, version in ((primera, "sk-carga-3"), (segunda, "sk-carga-4")):
            carga = ejecutar_cargador(
                "--datos", str(artefacto), cwd=self.temporal, entorno=entorno
            )
            self.assertEqual(carga.returncode, 0, carga.stderr)
            resumen = json.loads(carga.stdout)
            self.assertEqual(resumen["insertados"], 1)
            self.assertIs(resumen["es_la_publicacion_vigente"], True)
            self.assertEqual(resumen["vigente"]["version_modelo"], version)

        self.assertEqual(self.auditorias(base), "2")
        with self.cliente(base) as cliente:
            datos = self.afirmar_datos(cliente.get(RUTA, headers=self.cabecera()))
        self.assertEqual(datos["version_modelo"], "sk-carga-4")
        self.assertAlmostEqual(datos["umbral"], UMBRAL, places=6)

        # Volver a cargar el lote anterior no lo vuelve a fechar: no escribe y
        # el resumen dice sin ambigüedad cuál sigue siendo la publicación.
        tercera = ejecutar_cargador(
            "--datos", str(primera), cwd=self.temporal, entorno=entorno
        )
        self.assertEqual(tercera.returncode, 0, tercera.stderr)
        resumen = json.loads(tercera.stdout)
        self.assertEqual(resumen["insertados"], 0)
        self.assertEqual(resumen["existentes"], 1)
        self.assertEqual(resumen["escrituras"], 0)
        self.assertIs(resumen["es_la_publicacion_vigente"], False)
        self.assertEqual(resumen["vigente"]["version_modelo"], "sk-carga-4")
        with self.cliente(base) as cliente:
            datos = self.afirmar_datos(cliente.get(RUTA, headers=self.cabecera()))
        self.assertEqual(datos["version_modelo"], "sk-carga-4")

    # -- 5. el artefacto portable no lleva datos por fila ------------------
    def test_el_artefacto_lleva_agregados_y_ningun_dato_por_fila(self) -> None:
        artefacto = self.producir_artefacto(version="sk-carga-5", prefijo="66")
        contenido = json.loads(artefacto.read_text(encoding="utf-8"))
        self.assertEqual(list(contenido), CLAVES_ARTEFACTO)
        self.assertEqual(contenido["formato"], FORMATO_ARTEFACTO)
        self.assertEqual(contenido["modelo"], MODELO)
        self.assertEqual(contenido["particion"], PARTICION)
        self.assertEqual(contenido["filas_prueba"], 8)
        self.assertEqual(contenido["puntajes_publicados"], 8)
        self.assertEqual(contenido["evidencias_registradas"], 8)
        # Ni el instante ni la bandera del sistema: los pone el despliegue.
        self.assertNotIn("calculado_en", contenido)
        self.assertNotIn("puntajes_legibles", contenido)
        # Ni una sola fila del almacén: solo agregados del lote.
        texto = artefacto.read_text(encoding="utf-8")
        self.assertNotIn("BAG-", texto)
        self.assertNotIn("VUE-", texto)

    # -- 6. falla cerrado con un artefacto fuera de contrato --------------
    def test_un_artefacto_fuera_de_contrato_no_escribe_nada(self) -> None:
        base = self.base_nueva()
        artefacto = self.producir_artefacto(version="sk-carga-6", prefijo="67")
        contenido = json.loads(artefacto.read_text(encoding="utf-8"))
        contenido["evidencias_registradas"] = 9
        roto = self.temporal / "metricas-roto.json"
        roto.write_text(json.dumps(contenido, ensure_ascii=False, indent=2), "utf-8")

        proceso = ejecutar_cargador(
            "--datos",
            str(roto),
            cwd=self.temporal,
            entorno={VARIABLE_DSN: self.pg.dsn(base=base)},
        )

        self.assertEqual(proceso.returncode, 2, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertEqual(
            proceso.stderr,
            "error: evidencias_registradas (9) no puede superar "
            "puntajes_publicados (8): 012 no admite esa fila.\n",
        )
        self.assertEqual(self.auditorias(base), "0")

    def test_un_artefacto_con_claves_de_mas_no_es_cargable(self) -> None:
        base = self.base_nueva()
        artefacto = self.producir_artefacto(version="sk-carga-7", prefijo="68")
        contenido = json.loads(artefacto.read_text(encoding="utf-8"))
        contenido["puntajes_legibles"] = True
        roto = self.temporal / "metricas-claves.json"
        roto.write_text(json.dumps(contenido, ensure_ascii=False, indent=2), "utf-8")

        proceso = ejecutar_cargador(
            "--datos",
            str(roto),
            cwd=self.temporal,
            entorno={VARIABLE_DSN: self.pg.dsn(base=base)},
        )

        self.assertEqual(proceso.returncode, 2, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertEqual(
            proceso.stderr,
            "error: el artefacto declara claves fuera del contrato: "
            "puntajes_legibles.\n",
        )
        self.assertEqual(self.auditorias(base), "0")

    # -- 7. sin DSN explícito el cargador no adivina el destino ----------
    def test_sin_dsn_explicito_el_cargador_no_toma_la_base_del_api(self) -> None:
        base = self.base_nueva()
        artefacto = self.producir_artefacto(version="sk-carga-8", prefijo="69")

        # ``DATABASE_URL`` está declarada, como en un despliegue; el cargador no
        # la usa: el destino de la carga se declara siempre.
        proceso = ejecutar_cargador(
            "--datos",
            str(artefacto),
            cwd=self.temporal,
            entorno={VARIABLE_DSN_API: self.pg.dsn(soporte.USUARIO_API, base=base)},
        )

        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertEqual(proceso.stderr, MENSAJE_SIN_DSN)
        self.assertNotIn("127.0.0.1", proceso.stderr)
        self.assertEqual(self.auditorias(base), "0")

    def test_sin_la_migracion_el_cargador_lo_dice_y_no_escribe(self) -> None:
        artefacto = self.producir_artefacto(version="sk-carga-9", prefijo="70")
        # Base sin ``012``: el cargador la nombra como despliegue, no como un
        # artefacto inválido.
        sin_tabla = f"{BASE_DESPLIEGUE}_sin_012"
        creada = self.pg.crear_base(sin_tabla)
        self.assertEqual(creada.codigo, 0, creada.error)
        _afirmar_migracion(
            self.pg.aplicar(soporte.MIGRACIONES_PUBLICAR[0], base=sin_tabla),
            soporte.MIGRACIONES_PUBLICAR[0],
            sin_tabla,
        )

        proceso = ejecutar_cargador(
            "--datos",
            str(artefacto),
            cwd=self.temporal,
            entorno={VARIABLE_DSN: self.pg.dsn(base=sin_tabla)},
        )

        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertEqual(proceso.stderr, MENSAJE_SIN_TABLA)


#: Claves exactas del resumen del cargador, en su orden.
CLAVES_RESUMEN = [
    "modo",
    "archivo",
    "formato",
    "modelo",
    "version_modelo",
    "umbral",
    "particion",
    "filas_entrenamiento",
    "filas_validacion",
    "filas_prueba",
    "f2_validacion",
    "ap_validacion",
    "puntajes_publicados",
    "evidencias_registradas",
    "insertados",
    "existentes",
    "escrituras",
    "destino",
    "vigente",
    "es_la_publicacion_vigente",
    "alcance",
]

#: Claves exactas del ``datos`` del contrato (§4.4), en su orden.
CLAVES_DATOS = [
    "modelo",
    "version_modelo",
    "umbral",
    "particion",
    "filas_entrenamiento",
    "filas_validacion",
    "filas_prueba",
    "f2_validacion",
    "ap_validacion",
    "puntajes_publicados",
    "evidencias_registradas",
    "calculado_en",
    "puntajes_legibles",
]


class PruebaExportacionDelPublicador(unittest.TestCase):
    """El público del artefacto: guardas del destino y plan sin escrituras.

    No necesita base: ``exportar_artefacto`` es puro y ``--seco`` no conecta.
    """

    def setUp(self) -> None:
        if publicar is None:
            self.fail(_ERROR_PUBLICADOR)
        self.temporal = Path(tempfile.mkdtemp(prefix="metricas-exportacion-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)

    def metricas(self) -> Any:
        return publicar.Metricas(
            modelo=MODELO,
            version_modelo="sk-exporta-1",
            umbral=UMBRAL,
            particion=PARTICION,
            filas_entrenamiento=48,
            filas_validacion=16,
            filas_prueba=8,
            f2_validacion=0.712345,
            ap_validacion=0.54321,
            puntajes_publicados=8,
            evidencias_registradas=8,
        )

    def test_el_exportador_escribe_el_contrato_y_no_sobrescribe_sin_forzar(
        self,
    ) -> None:
        destino = self.temporal / "metricas.json"
        escrito = publicar.exportar_artefacto(self.metricas(), destino)
        self.assertEqual(escrito, destino)
        self.assertEqual(
            list(json.loads(destino.read_text(encoding="utf-8"))), CLAVES_ARTEFACTO
        )
        # Un artefacto existente no se pisa sin la bandera explícita.
        with self.assertRaises(publicar.ErrorArtefacto):
            publicar.exportar_artefacto(self.metricas(), destino)
        publicar.exportar_artefacto(self.metricas(), destino, forzar=True)

    def test_el_exportador_no_escribe_dentro_de_datasets(self) -> None:
        dentro = soporte.DIR_DATOS / "derivados" / "metricas_modelo.json"
        with self.assertRaises(publicar.ErrorArtefacto):
            publicar.validar_destino_artefacto(dentro)
        self.assertFalse(dentro.exists())

    def test_el_plan_en_seco_no_escribe_el_artefacto(self) -> None:
        destino = self.temporal / "plan.json"
        proceso = soporte.ejecutar_publicador(
            "--seco", "--exportar-destino", str(destino), cwd=self.temporal
        )
        self.assertEqual(proceso.returncode, 2, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertEqual(
            proceso.stderr,
            "error | --exportar-destino exige una publicación real: el plan "
            "--seco no tiene los conteos observados que el artefacto declara\n",
        )
        self.assertFalse(destino.exists())


if __name__ == "__main__":
    unittest.main()
