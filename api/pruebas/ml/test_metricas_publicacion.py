#!/usr/bin/env python3
"""El publicador offline deja servible la auditoría de métricas del modelo (T6).

Cubre el hueco que ``test_publicar.py`` no tocaba: **nadie había afirmado** que
``api/ml/publicar.py --metricas``, corrido contra un esquema real, produzca la
fila que ``GET /api/v1/modelo/metricas`` sirve. Este módulo lo prueba de punta a
punta sobre el Postgres 16 desechable de :mod:`soporte` (mismo arnés, mismo
contenedor efímero, puerto solo en loopback) y **sin** ninguna base real:

1. **Estado vacío documentado.** Con ``012_metricas_modelo.sql`` aplicada y
   ninguna fila publicada, la ruta responde ``404 NO_ENCONTRADO`` con el sobre
   de error de §4.3: la migración instalada no inventa métricas. Ese ``404`` es
   el contrato publicado y esta prueba lo fija, no lo «arregla».
2. **Publicar es lo que cambia el estado.** Tras sembrar las maletas de la
   partición de prueba, el camino del publicador (puntaje → evidencia →
   auditoría, cada paso en su transacción) deja una fila de auditoría que la
   ruta publica con ``200`` y los números del lote: mismas particiones, mismo
   umbral, mismo F2/AP y los conteos **observados** en el almacén. Repetir la
   corrida no duplica ni reescribe (mismo ``calculado_en``).
3. **La guarda del destino: no se reutiliza la conexión del API.** La
   publicación escribe con un rol confiable y la CLI se niega cuando el destino
   de ``PUNTAJE_RIESGO_DSN`` **es la misma conexión** que la del API
   (``DATABASE_URL``): mismo host normalizado, puerto, base y usuario —el
   accidente de ``export PUNTAJE_RIESGO_DSN="$DATABASE_URL"``—. La **misma base
   con otro rol sí se permite**: es el flujo de ``api/datos/APLICACION.md`` §3.3,
   porque la separación de privilegios es por rol y porque el lector del API lee
   ``public.metricas_modelo`` de esa misma base. Un destino que no se puede
   identificar con esos cuatro campos (``service=``, host ausente o múltiple,
   base o usuario ausentes) se rechaza en vez de servir de permiso. Sin
   ``DATABASE_URL`` declarada la guarda queda **inerte**: por eso el paso de
   despliegue la exporta. En todos los casos el rechazo es código ``3``, mensaje
   saneado y cero escrituras, antes de abrir ningún socket.

Dos mitades, dos intérpretes, igual que ``test_publicar.py``:

- la lectura HTTP necesita ``fastapi``, ``httpx`` y el arnés de tokens de
  ``api/.venv``; sin ese entorno las pruebas de la ruta se **omiten** con motivo
  explícito (las de la guarda solo necesitan ``psycopg``);
- el publicador se ejercita con su ``Lote`` en memoria, nunca con
  ``scikit-learn``: lo que se prueba aquí es el paso de publicación, no el
  ajuste del modelo.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_metricas*.py" -v

Si Docker o la imagen ``postgres:16-alpine`` no están disponibles, la clase se
omite con motivo explícito. Nunca se contacta Supabase ni ninguna base viva.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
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
    #: nada de red. Se importa **de solo lectura**, como hace esa carpeta con
    #: ``publicar``; la base sigue siendo la de :mod:`soporte`.
    LECTOR = _cargar(
        "metricas_publicacion_http", RAIZ_PRUEBAS / "modelo_http" / "soporte.py"
    )
except Exception as _error_lector:  # noqa: BLE001 - la omisión explica el motivo
    TestClient = None  # type: ignore[assignment,misc]
    LECTOR = None  # type: ignore[assignment]
    _ERROR_LECTOR = (
        "requiere un intérprete con fastapi y httpx (por ejemplo api/.venv): "
        f"{_error_lector}"
    )
else:
    _ERROR_LECTOR = ""

#: Ruta publicada por ``app/routers/modelo.py`` bajo el prefijo ``/api/v1``.
RUTA = "/api/v1/modelo/metricas"
RECURSO = "modelo.metricas"
MODELO = "SVM-RBF-C0.1"
PARTICION = "prueba"
UMBRAL = -0.4

#: Variables de entorno de los dos DSN (nunca se pasan por ``argv``).
VARIABLE_DSN = "PUNTAJE_RIESGO_DSN"
VARIABLE_DSN_API = "DATABASE_URL"

#: Migración que crea la auditoría y su única lectura acotada.
MIGRACION_METRICAS = "012_metricas_modelo.sql"
#: Base del mismo contenedor que se queda **sin** publicar (estado vacío).
BASE_SIN_PUBLICACION = "latam_metricas_vacia"
#: Base del mismo contenedor donde la CLI publica de verdad: misma base, otro rol.
BASE_CLI = "latam_metricas_cli"

#: Variables de libpq que la guarda consulta (``identidad_destino``). Las pruebas
#: que lanzan la CLI fijan o retiran este entorno: la guarda no debe depender del
#: shell del operador.
VARIABLES_LIBPQ = (
    "PGHOST",
    "PGPORT",
    "PGDATABASE",
    "PGUSER",
    "PGSERVICE",
    "PGSERVICEFILE",
)

#: ``scikit-learn`` y ``pandas`` solo existen en el entorno del lote: la corrida
#: real de la CLI (código ``0``) se prueba ahí, y se omite donde no está.
TIENE_SKLEARN = importlib.util.find_spec("sklearn") is not None
MOTIVO_SKLEARN = "requiere el entorno api/ml/.venv (scikit-learn y pandas)"

SUJETO = "99999999-9999-4999-8999-999999999999"
#: Forma de ``calculado_en`` en el contrato (§4.2).
PATRON_INSTANTE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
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


def _exigir_publicador(test: unittest.TestCase) -> None:
    if _ERROR_PUBLICADOR:
        test.fail(_ERROR_PUBLICADOR)


def _afirmar_migracion(resultado: Any, nombre: str, base: str) -> None:
    if resultado.codigo != 0:
        raise soporte.ErrorPostgres(
            f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
        )


def _preparar(pg: soporte.PostgresLocal, base: str) -> None:
    """``001`` → roles de Supabase → ``002``, ``003``, ``005``, ``007`` → ``012``.

    Sin fixtures: el escenario lo siembra cada prueba. Los roles son del
    clúster (idempotentes); los privilegios por defecto son de la base, así que
    la secuencia se repite para cada base del contenedor.
    """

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


class PruebaMetricasPublicadasDb(unittest.TestCase):
    """Publicar la auditoría deja de dar ``404``; la guarda protege la base viva."""

    pg: soporte.PostgresLocal = None  # type: ignore[assignment]
    CLAVES: Any = None

    @classmethod
    def setUpClass(cls) -> None:
        if publicar is None:
            raise unittest.SkipTest(_ERROR_PUBLICADOR)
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
            _preparar(cls.pg, soporte.BASE_POSTGRES)
            creada = cls.pg.crear_base(BASE_SIN_PUBLICACION)
            if creada.codigo != 0:
                raise soporte.ErrorPostgres(
                    f"no se creó {BASE_SIN_PUBLICACION}: {creada.error.strip()}"
                )
            _preparar(cls.pg, BASE_SIN_PUBLICACION)
            creada = cls.pg.crear_base(BASE_CLI)
            if creada.codigo != 0:
                raise soporte.ErrorPostgres(
                    f"no se creó {BASE_CLI}: {creada.error.strip()}"
                )
            _preparar(cls.pg, BASE_CLI)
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
        _exigir_publicador(self)

    def conexion(self):
        import psycopg

        return psycopg.connect(self.pg.dsn(), connect_timeout=10)

    def ejecutar(self, sql: str, base: str | None = None) -> None:
        resultado = self.pg.psql(sql, base=base or soporte.BASE_POSTGRES)
        self.assertEqual(resultado.codigo, 0, resultado.error)

    def escalar(self, sql: str, base: str | None = None) -> str:
        return self.pg.escalar(sql, base=base or soporte.BASE_POSTGRES)

    def conteos(self, base: str | None = None) -> tuple[str, str, str]:
        """Conteos de las tres tablas del escritor, para probar «nada escrito»."""

        return (
            self.escalar("select count(*) from public.puntaje_riesgo", base=base),
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo", base=base
            ),
            self.escalar("select count(*) from public.metricas_modelo", base=base),
        )

    # -- escenario: 16 maletas de la partición de prueba en 4 vuelos ------
    def puntajes(self, prefijo: str, maletas: int = 16, vuelos: int = 4):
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

    def sembrar(self, puntajes) -> None:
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
                        "cantidad_equipajes": "16",
                    }
                    for vuelo_id in vuelos
                ],
            )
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
            )
        )

    def sembrar_filas(self, filas, base: str | None = None) -> None:
        """Vuelos y maletas de filas del CSV sintético (claves foráneas).

        Es lo que necesita la corrida real de la CLI: el lote lo calcula ella
        desde el CSV, así que los padres tienen que existir en la base destino.
        """

        vuelos = sorted({fila["vuelo_id"] for fila in filas})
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
                        "cantidad_equipajes": str(len(filas)),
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
                        "equipaje_id": fila["equipaje_id"],
                        "vuelo_id": fila["vuelo_id"],
                        "fecha_checkin_utc": "2026-09-01T07:00:00Z",
                        "anticipacion_checkin_min": fila["anticipacion_checkin_min"],
                        "peso_kg": fila["peso_kg"],
                        "tipo_equipaje": "Regular",
                    }
                    for fila in filas
                ],
            ),
            base=base,
        )

    def crear_alerta(self, equipaje_id: str, vuelo_id: str) -> None:
        """Alerta sintética emitida **después** de la observación del puntaje.

        Es el caso que ``007`` autoriza: par exacto, corte anterior a la alerta y
        observación anterior a la alerta. Los nodos, el caso y la alerta se
        crean con la misma fecha del servidor y son los únicos de esta base.
        """

        self.ejecutar(
            f"""
            begin;
            insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m)
            values ('SCL01', 'SCL', 'Zona de prueba', 0, 0),
                   ('SCL06', 'SCL', 'Zona de prueba', 10, 10);
            insert into public.caso_busqueda (
                caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
                tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso)
            values (
                'CAS-M0001', {soporte.literal(equipaje_id)},
                {soporte.literal(vuelo_id)}, now(), 'SCL',
                'ENTREGA_NO_CONFIRMADA', 'SCL01', 'SCL06', 'ABIERTO');
            insert into public.alerta (
                alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc,
                aeropuerto, tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo,
                prioridad, estado_alerta, origen_alerta)
            values (
                'ALT-90001', 'CAS-M0001', {soporte.literal(equipaje_id)},
                {soporte.literal(vuelo_id)}, now(), 'SCL',
                'ENTREGA_NO_CONFIRMADA', 'SCL01', 'SCL06', 'ALTA',
                'PENDIENTE_REVISION', 'PRUEBA');
            commit;
            """
        )

    # -- camino del publicador, el mismo de ``main --metricas`` -----------
    def publicar_lote(self, lote):
        """Puntaje, evidencia y auditoría, cada paso en su transacción."""

        with self.conexion() as conexion:
            resumen = publicar.publicar(conexion, lote)
            auditoria = publicar.metricas_del_lote(conexion, lote)
            registrada = publicar.registrar_metricas(conexion, auditoria)
        return resumen, auditoria, registrada

    # -- lector HTTP: app real, token firmado, base desechable ------------
    def cabecera(self) -> dict[str, str]:
        return LECTOR.cabecera(
            LECTOR.token(self.CLAVES, sub=SUJETO, rol="operador", aeropuerto="SCL")
        )

    @contextmanager
    def cliente(self, base: str | None = None) -> Iterator[Any]:
        """App real con ``DATABASE_URL`` apuntando a la base indicada."""

        previo = os.environ.get(VARIABLE_DSN_API)
        os.environ[VARIABLE_DSN_API] = self.pg.dsn(
            soporte.USUARIO_API, base=base or soporte.BASE_POSTGRES
        )
        try:
            app = LECTOR.crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop(VARIABLE_DSN_API, None)
            else:
                os.environ[VARIABLE_DSN_API] = previo

    def afirmar_sobre_de_exito(self, respuesta: Any) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(list(sobre["datos"]), CLAVES_DATOS)
        return sobre["datos"]

    # -- estado vacío: la migración instalada no inventa métricas ---------
    @unittest.skipUnless(LECTOR is not None, _ERROR_LECTOR)
    def test_sin_lote_publicado_la_ruta_documenta_el_404(self) -> None:
        # ``012`` está aplicada y la tabla está vacía: el 404 (y no un 503, que
        # es lo que publica una migración ausente) prueba que lo único que falta
        # es publicar.
        self.assertEqual(
            self.escalar(
                "select to_regprocedure('public.metricas_modelo_ultimas()') "
                "is not null",
                base=BASE_SIN_PUBLICACION,
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.metricas_modelo",
                base=BASE_SIN_PUBLICACION,
            ),
            "0",
        )

        with self.cliente(BASE_SIN_PUBLICACION) as cliente:
            respuesta = cliente.get(RUTA, headers=self.cabecera())

        self.assertEqual(respuesta.status_code, 404, respuesta.text)
        sobre = respuesta.json()
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], "NO_ENCONTRADO")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})

    # -- publicar es lo que cambia el estado ------------------------------
    @unittest.skipUnless(LECTOR is not None, _ERROR_LECTOR)
    def test_el_publicador_registra_el_lote_y_la_ruta_lo_sirve(self) -> None:
        puntajes = self.puntajes("71")
        lote = self.lote(puntajes, version="sk-metricas-1")
        self.sembrar(puntajes)

        resumen, auditoria, registrada = self.publicar_lote(lote)
        self.assertEqual(resumen.puntajes_insertados, 16)
        self.assertEqual(resumen.evidencias_registradas, 16)
        self.assertEqual(auditoria.puntajes_publicados, 16)
        self.assertEqual(auditoria.evidencias_registradas, 16)
        self.assertTrue(registrada)

        with self.cliente() as cliente:
            respuesta = cliente.get(RUTA, headers=self.cabecera())

        datos = self.afirmar_sobre_de_exito(respuesta)
        self.assertEqual(datos["modelo"], MODELO)
        self.assertEqual(datos["version_modelo"], "sk-metricas-1")
        self.assertEqual(datos["particion"], PARTICION)
        self.assertAlmostEqual(datos["umbral"], UMBRAL, places=6)
        self.assertEqual(datos["filas_entrenamiento"], 48)
        self.assertEqual(datos["filas_validacion"], 16)
        self.assertEqual(datos["filas_prueba"], 16)
        self.assertAlmostEqual(datos["f2_validacion"], 0.712345, places=6)
        self.assertAlmostEqual(datos["ap_validacion"], 0.54321, places=6)
        # Los conteos son los observados en el almacén al cerrar la publicación.
        self.assertEqual(datos["puntajes_publicados"], 16)
        self.assertEqual(datos["evidencias_registradas"], 16)
        self.assertRegex(datos["calculado_en"], PATRON_INSTANTE)
        # Publicar puntajes no fabrica disponibilidad: sin alerta que los lea,
        # la bandera es falsa.
        self.assertIs(datos["puntajes_legibles"], False)
        calculado_en = datos["calculado_en"]

        # Una alerta posterior a la observación es lo que hace legible el par.
        fila = puntajes[0]
        self.crear_alerta(fila.equipaje_id, fila.vuelo_id)
        with self.cliente() as cliente:
            respuesta = cliente.get(RUTA, headers=self.cabecera())
        self.assertIs(self.afirmar_sobre_de_exito(respuesta)["puntajes_legibles"], True)

        # Repetir la corrida no duplica ni reescribe la auditoría publicada.
        with self.conexion() as conexion:
            segundo = publicar.publicar(conexion, lote)
            otra = publicar.metricas_del_lote(conexion, lote)
            registrada_otra = publicar.registrar_metricas(conexion, otra)
        self.assertEqual(segundo.puntajes_insertados, 0)
        self.assertEqual(segundo.evidencias_registradas, 0)
        self.assertFalse(registrada_otra)
        with self.cliente() as cliente:
            respuesta = cliente.get(RUTA, headers=self.cabecera())
        self.assertEqual(
            self.afirmar_sobre_de_exito(respuesta)["calculado_en"], calculado_en
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.metricas_modelo "
                "where version_modelo = 'sk-metricas-1'"
            ),
            "1",
        )

    # -- guarda del destino: nunca la conexión del API --------------------
    def test_la_guardia_rechaza_la_conexion_del_api(self) -> None:
        antes = self.conteos()
        temporal = Path(tempfile.mkdtemp(prefix="metricas-guardia-"))
        self.addCleanup(shutil.rmtree, temporal, True)
        dsn = self.pg.dsn()

        proceso = soporte.ejecutar_publicador(
            cwd=temporal,
            entorno={VARIABLE_DSN: dsn, VARIABLE_DSN_API: dsn},
            quitar=VARIABLES_LIBPQ,
        )

        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("es la conexión del API", proceso.stderr)
        self.assertIn("no se escribió nada", proceso.stderr)
        # Saneado: ni el DSN, ni el host, ni el rol del lote viajan al error.
        self.assertNotIn("Traceback", proceso.stderr)
        self.assertNotIn("127.0.0.1", proceso.stderr)
        self.assertNotIn(soporte.USUARIO_LOTE, proceso.stderr)
        self.assertEqual(self.conteos(), antes)

    @unittest.skipUnless(TIENE_SKLEARN, MOTIVO_SKLEARN)
    def test_la_cli_publica_en_la_misma_base_con_otro_rol(self) -> None:
        """El flujo documentado en ``APLICACION.md`` §3.3: misma base, otro rol.

        Es la prueba que una guarda convertida en no-op **no** puede pasar: exige
        código ``0`` y los conteos insertados, no la ausencia de un rechazo. El
        destino y la conexión del API comparten host, puerto y base, y difieren
        solo en el usuario (rol confiable frente a ``api_app``).
        """

        filas = soporte.filas_sinteticas()
        prueba = [fila for fila in filas if fila["particion"] == PARTICION]
        self.sembrar_filas(prueba, base=BASE_CLI)
        temporal = Path(tempfile.mkdtemp(prefix="metricas-cli-"))
        self.addCleanup(shutil.rmtree, temporal, True)
        ruta = soporte.escribir_csv(temporal / "ml_features.csv", filas)

        proceso = soporte.ejecutar_publicador(
            "--datos",
            str(ruta),
            "--metricas",
            cwd=temporal,
            entorno={
                VARIABLE_DSN: self.pg.dsn(base=BASE_CLI),
                VARIABLE_DSN_API: self.pg.dsn(soporte.USUARIO_API, base=BASE_CLI),
            },
            quitar=VARIABLES_LIBPQ,
        )

        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        resumen = json.loads(proceso.stdout)
        self.assertEqual(resumen["modo"], "publicacion")
        self.assertEqual(resumen["modelo"], MODELO)
        self.assertEqual(resumen["puntajes_lote"], len(prueba))
        self.assertEqual(resumen["puntajes_insertados"], len(prueba))
        self.assertEqual(resumen["evidencias_registradas"], len(prueba))
        self.assertIs(resumen["metricas_registradas"], True)
        self.assertEqual(
            self.conteos(base=BASE_CLI),
            (str(len(prueba)), str(len(prueba)), "1"),
        )

    def test_el_error_de_publicacion_se_sanea_con_el_dsn(self) -> None:
        """Un fallo del motor a mitad de corrida no deja ver host, puerto ni clave."""

        dsn = (
            "host=192.0.2.10 port=6543 dbname=latam_api user=api_login "
            "password=s3cr3t-real"
        )
        lote = publicar.Lote(
            modelo=MODELO, version_modelo="v-saneada-1", umbral=0.5, puntajes=()
        )

        with self.assertRaises(publicar.ErrorPublicacion) as capturado:
            publicar.publicar(_ConexionQueFalla(), lote, dsn=dsn)

        mensaje = str(capturado.exception)
        for valor in ("192.0.2.10", "6543", "latam_api", "api_login", "s3cr3t-real"):
            self.assertNotIn(valor, mensaje)


class _ConexionQueFalla:
    """Conexión mínima que falla al abrir la transacción, con el DSN en el error.

    Reproduce el caso que el saneado debe cubrir: un fallo **a mitad de corrida**
    que trae host, puerto, base y contraseña en el texto del motor.
    """

    MENSAJE = (
        "connection failed: host=192.0.2.10 port=6543 dbname=latam_api "
        "user=api_login password=s3cr3t-real"
    )

    def transaction(self):
        import psycopg

        raise psycopg.OperationalError(self.MENSAJE)


class PruebaGuardiaDestino(unittest.TestCase):
    """La guarda como función pura: formas del destino, socket y saneado.

    Sin Docker y sin base: compara cadenas de conexión y observa el proceso de
    la CLI. La prueba de que la guarda **no** es un no-op está en
    ``PruebaMetricasPublicadasDb.test_la_cli_publica_en_la_misma_base_con_otro_rol``
    (código ``0`` y conteos reales); aquí se fija el catálogo de formas.
    """

    API = "host=127.0.0.1 port=6543 dbname=latam_api user=api_login password=s3cr3t"

    def setUp(self) -> None:
        if publicar is None:
            self.fail(_ERROR_PUBLICADOR)
        self.temporal = Path(tempfile.mkdtemp(prefix="guardia-destino-"))
        self.addCleanup(shutil.rmtree, self.temporal, True)

    def exigir(self, destino: str, api: str) -> None:
        publicar.exigir_destino_separado(destino, {VARIABLE_DSN_API: api})

    def test_la_misma_conexion_se_rechaza_en_cualquier_forma(self) -> None:
        # Mismo destino escrito de todas las formas que un operador puede teclear.
        formas = (
            self.API,
            "host=127.0.0.1 port=6543 dbname=latam_api user=api_login",
            "host=localhost port=6543 dbname=latam_api user=api_login",
            "host=::1 port=6543 dbname=latam_api user=api_login",
            "host=[::1] port=6543 dbname=latam_api user=api_login",
            "postgresql://api_login:s3cr3t@127.0.0.1:6543/latam_api",
            "POSTGRESQL://api_login@LOCALHOST:6543/LATAM_API",
            "dbname=latam_api user=api_login host=127.0.0.1 port=6543",
        )
        for destino in formas:
            with self.subTest(destino=destino):
                with self.assertRaises(publicar.ErrorPublicacion) as capturado:
                    self.exigir(destino, self.API)
                self.assertIn("es la conexión del API", str(capturado.exception))

    def test_un_destino_indeterminado_no_es_un_permiso(self) -> None:
        # Ni el destino ni la conexión del API pueden quedar sin identificar.
        destinos = (
            "dbname=latam_api user=lote_offline",
            "host=127.0.0.1 user=lote_offline",
            "host=127.0.0.1 dbname=latam_api",
            "service=produccion",
            "host=127.0.0.1,10.0.0.7 port=6543 dbname=latam_api user=lote_offline",
            "no es un dsn",
            "",
        )
        for destino in destinos:
            with self.subTest(destino=destino):
                with self.assertRaises(publicar.ErrorPublicacion) as capturado:
                    self.exigir(destino, self.API)
                self.assertIn("no se puede comprobar", str(capturado.exception))
        with self.subTest(caso="conexión del API indeterminada"):
            with self.assertRaises(publicar.ErrorPublicacion) as capturado:
                self.exigir(
                    "host=127.0.0.1 port=6543 dbname=latam_api user=lote_offline",
                    "service=api",
                )
            self.assertIn("no se puede comprobar", str(capturado.exception))

    def test_un_valor_multiple_o_un_host_ambiguo_no_es_un_permiso(self) -> None:
        """Ningún campo con dos valores, ni un host que libpq resuelve de otra forma.

        Cada caso declara el fragmento que el motivo debe nombrar: un rechazo que
        no explica qué campo lo volvió indeterminado no sirve al operador.
        """

        casos = (
            (
                "varios puertos",
                "host=127.0.0.1 port=6543,6544 dbname=latam_api user=api_login",
                {},
                "port",
            ),
            (
                "host y hostaddr distintos",
                "host=db.example hostaddr=127.0.0.1 port=6543 dbname=latam_api "
                "user=api_login",
                {},
                "hostaddr",
            ),
            (
                "host numérico con ceros a la izquierda",
                "host=127.000.000.001 port=6543 dbname=latam_api user=api_login",
                {},
                "numérico",
            ),
            (
                "puerto omitido con PGPORT",
                "host=127.0.0.1 dbname=latam_api user=api_login",
                {"PGPORT": "57539"},
                "PGPORT",
            ),
            (
                "puerto omitido con PGSERVICE",
                "host=127.0.0.1 dbname=latam_api user=api_login",
                {"PGSERVICE": "produccion"},
                "PGSERVICE",
            ),
            (
                "host omitido con PGHOST",
                "port=6543 dbname=latam_api user=api_login",
                {"PGHOST": "127.0.0.1"},
                "PGHOST",
            ),
            (
                "base omitida con PGDATABASE",
                "host=127.0.0.1 port=6543 user=api_login",
                {"PGDATABASE": "latam_api"},
                "PGDATABASE",
            ),
            (
                "usuario omitido con PGUSER",
                "host=127.0.0.1 port=6543 dbname=latam_api",
                {"PGUSER": "api_login"},
                "PGUSER",
            ),
        )
        for nombre, destino, extra, motivo in casos:
            with self.subTest(caso=nombre):
                with self.assertRaises(publicar.ErrorPublicacion) as capturado:
                    publicar.exigir_destino_separado(
                        destino, {VARIABLE_DSN_API: self.API, **extra}
                    )
                mensaje = str(capturado.exception)
                self.assertIn("no se puede comprobar", mensaje)
                self.assertIn(motivo, mensaje)
                self.assertIn("no se escribió nada", mensaje)

    def test_un_host_que_es_el_mismo_servidor_se_rechaza(self) -> None:
        """Formas decidibles sin DNS: punto final del dominio y IPv4 de loopback.

        ``localhost.`` y ``127.0.0.1.`` llevan el punto final del dominio raíz y
        designan la misma máquina que ``localhost``: se comparan como el mismo
        destino, así que el rechazo es el de «misma conexión» y no el de
        «indeterminado». ``127.000.000.001`` **no** se adivina (en libc el cero a
        la izquierda es octal): es indeterminado.
        """

        for destino in (
            "host=localhost. port=6543 dbname=latam_api user=api_login",
            "host=127.0.0.1. port=6543 dbname=latam_api user=api_login",
        ):
            with self.subTest(destino=destino):
                with self.assertRaises(publicar.ErrorPublicacion) as capturado:
                    self.exigir(destino, self.API)
                self.assertIn("es la conexión del API", str(capturado.exception))

    def test_la_misma_base_con_otro_rol_se_permite(self) -> None:
        # El flujo documentado: una **conexión** propia, no una base propia.
        permitidos = (
            "host=127.0.0.1 port=6543 dbname=latam_api user=lote_offline",
            "postgresql://lote_offline:s3cr3t@127.0.0.1:6543/latam_api",
            "host=localhost port=6543 dbname=latam_api user=lote_offline",
        )
        for destino in permitidos:
            with self.subTest(destino=destino):
                self.assertIsNone(self.exigir(destino, self.API))
        # Otra base del mismo servidor: conexión distinta, permitida.
        self.assertIsNone(
            self.exigir(
                "host=127.0.0.1 port=6543 dbname=otra_base user=api_login", self.API
            )
        )
        # Puerto omitido en los dos lados: el valor por omisión de libpq es el
        # mismo y lo que separa las conexiones es el rol.
        api_sin_puerto = "host=127.0.0.1 dbname=latam_api user=api_login"
        self.assertIsNone(
            self.exigir(
                "host=127.0.0.1 dbname=latam_api user=lote_offline", api_sin_puerto
            )
        )
        # Sin ``DATABASE_URL`` la guarda queda inerte (documentado en el paso de
        # despliegue): no hay conexión del API con la que comparar.
        self.assertIsNone(publicar.exigir_destino_separado(self.API, {}))

    def test_el_rechazo_no_filtra_la_conexion(self) -> None:
        dsn = (
            "host=192.0.2.10 port=6543 dbname=latam_api user=api_login "
            "password=s3cr3t-real"
        )
        proceso = soporte.ejecutar_publicador(
            cwd=self.temporal,
            entorno={VARIABLE_DSN: dsn, VARIABLE_DSN_API: dsn},
            quitar=VARIABLES_LIBPQ,
        )
        self.assertEqual(proceso.returncode, 3, proceso.stderr)
        self.assertEqual(proceso.stdout, "")
        self.assertIn("es la conexión del API", proceso.stderr)
        for valor in (
            "192.0.2.10",
            "6543",
            "latam_api",
            "api_login",
            "s3cr3t-real",
            "Traceback",
            "psycopg",
        ):
            self.assertNotIn(valor, proceso.stderr)

    def test_el_rechazo_no_abre_ningun_socket(self) -> None:
        """El rechazo ocurre antes de conectar; el control sí abre el socket."""

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as servidor:
            servidor.bind(("127.0.0.1", 0))
            servidor.listen(1)
            servidor.settimeout(2)
            puerto = servidor.getsockname()[1]
            destino = f"host=127.0.0.1 port={puerto} dbname=latam_api user=api_login"

            rechazo = soporte.ejecutar_publicador(
                cwd=self.temporal,
                entorno={VARIABLE_DSN: destino, VARIABLE_DSN_API: destino},
                quitar=VARIABLES_LIBPQ,
            )
            self.assertEqual(rechazo.returncode, 3, rechazo.stderr)
            self.assertIn("es la conexión del API", rechazo.stderr)
            with self.assertRaises(socket.timeout):
                servidor.accept()

            # Control: con **otra** conexión del API la guarda deja pasar y el
            # proceso abre el socket de verdad (aquí no hay Postgres detrás).
            api = f"host=127.0.0.1 port={puerto} dbname=otra_api user=api_login"
            proceso = subprocess.Popen(
                [sys.executable, str(soporte.RUTA_PUBLICAR)],
                cwd=str(self.temporal),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={
                    **{
                        clave: valor
                        for clave, valor in os.environ.items()
                        if clave not in VARIABLES_LIBPQ
                    },
                    VARIABLE_DSN: destino,
                    VARIABLE_DSN_API: api,
                },
            )
            conexion, _ = servidor.accept()
            conexion.close()
            salida, error = proceso.communicate(timeout=120)
            self.assertNotEqual(proceso.returncode, 0)
            self.assertEqual(salida, "")
            self.assertNotIn("Traceback", error)


if __name__ == "__main__":
    unittest.main()
