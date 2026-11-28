#!/usr/bin/env python3
"""Publicación viva del puntaje de la simulación (S2 · T3).

Prueba de **integración** del trabajo periódico ``api/ml/publicar_simulacion.py``
contra el Postgres 16 desechable de :mod:`soporte`: fixtures con la forma que
fabrica el generador, el modelo SVM real del lote, persistencia en
``public.puntaje_riesgo``/``public.publicacion_puntaje_riesgo``, evidencia de
publicación con instante del servidor y lectura por el panel de operadores
(``public.riesgo_publicado_alerta`` de ``007``).

Contrato que fijan las pruebas:

- El trabajo es **one-shot**, acotado por ``--limite`` y fuera del proceso web:
  recorre candidatos del generador sin puntaje, publica el margen real del
  modelo y su evidencia en una transacción posterior. Un segundo disparo no
  duplica ni reescribe nada.
- La entrada son solo filas observadas al corte (salida programada − 20 min):
  un escaneo posterior al corte existe en la base y **no** cambia el puntaje.
  ``interno.verdad_simulacion`` no participa: una etiqueta de verdad presente no
  altera el margen.
- Las maletas sin escaneo al corte (``NO_ELEGIBLE``) y las que aún no alcanzan
  el corte no consumen el límite ni bloquean a las elegibles; con
  ``--limite 1`` hay progreso estable en cada corrida.
- La alerta solo muestra el puntaje si su marca es posterior o igual a la
  observación real: una alerta ``ALTA`` anterior a la publicación sigue en
  ``disponible: false`` (no se retrofecha), mientras una ``MEDIA`` posterior se
  lee con ``disponible: true`` y las claves de §5.4.
- El DSN sale **solo** de ``PUNTAJE_SIMULACION_DSN``: no hay bandera, no se lee
  ``DATABASE_URL`` como respaldo y el rol del API es rechazado por la base con
  un error saneado (sin DSN ni credenciales en el mensaje).

Ejecución (entorno del lote, con ``scikit-learn`` y ``psycopg``)::

    api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

import soporte

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]
RAIZ_API = RAIZ_PRUEBAS.parent
DIR_ML = RAIZ_API / "ml"
RUTA_JOBO = DIR_ML / "publicar_simulacion.py"

if str(DIR_ML) not in sys.path:
    sys.path.insert(0, str(DIR_ML))

VARIABLE_DSN = "PUNTAJE_SIMULACION_DSN"
VARIABLE_DSN_API = "DATABASE_URL"
MODELO = "SVM-RBF-C0.1"
PROCEDENCIA_VIVA = "SIMULACION_VIVO"
PARTICION_VIVA = "vivo"

#: Cadena real del instalador sin ``008_cron``/``014`` (exigen pg_cron, que la
#: imagen local no trae) más la migración viva ``019``.
MIGRACIONES = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
    "004_simulacion.sql",
    "005_puntaje_riesgo.sql",
    "006_consultas.sql",
    "007_publicacion_riesgo.sql",
    "009_consulta_fuente_opcional.sql",
    "010_generador.sql",
    "011_decision_alerta.sql",
    "012_metricas_modelo.sql",
    "013_perfil_vuelo.sql",
    "015_detector_alertas.sql",
    "016_nombre_zona.sql",
    "017_documento_conocimiento.sql",
    "019_riesgo_simulacion.sql",
)

TIENE_ENTORNO = (
    importlib.util.find_spec("sklearn") is not None
    and importlib.util.find_spec("psycopg") is not None
    and importlib.util.find_spec("pandas") is not None
)
MOTIVO_ENTORNO = "requiere el entorno api/ml/.venv (scikit-learn, pandas y psycopg)"

OPERADOR = {"sub": "99999999-9999-4999-8999-999999999999",
            "app_metadata": {"rol": "operador", "aeropuerto": "SCL"}}
PASAJERO = {"sub": "99999999-9999-4999-8999-999999999999",
            "app_metadata": {"rol": "pasajero", "aeropuerto": "SCL"}}

_reloj_sql = (
    "(select g.reloj_utc from public.generador_estado g "
    "where g.simulacion_id = 'SIM-RIESGO')"
)


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _sql_relojes() -> str:
    inicio = "date_bin('5 minutes', now(), '2000-01-01T00:00:00Z')"
    return f"""
    begin;
    insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) values
        ('SCL01', 'SCL', 'Check-in', 10.00, 10.00),
        ('SCL02', 'SCL', 'Faja de entrega', 40.00, 25.00),
        ('LIM01', 'LIM', 'Check-in', 12.00, 12.00),
        ('LIM02', 'LIM', 'Faja de entrega', 44.00, 28.00);
    insert into public.simulacion (
        simulacion_id, paso, estado, reloj_utc, inicio_utc, fin_utc)
    values (
        'SIM-RIESGO', 0, 'EN_CURSO', {inicio}, {inicio} - interval '1 hour',
        {inicio} + interval '6 hours');
    insert into public.generador_estado (
        simulacion_id, ancla_utc, reloj_utc, paso)
    values ('SIM-RIESGO', {inicio} - interval '1 hour', {inicio}, 1);
    commit;
    """


def _sql_vuelo(vuelo_id: str, *, cantidad: int = 4) -> str:
    fecha = f"(({_reloj_sql}) at time zone 'UTC')::date"
    # Salida diez minutos antes del reloj: el corte (salida - 20 min) ya pasó.
    salida = f"({_reloj_sql} - interval '10 minutes')"
    return f"""
    insert into public.vuelo (
        vuelo_id, fecha_operacion, origen, destino, salida_programada_utc,
        salida_real_utc, llegada_programada_utc, llegada_real_utc,
        retraso_salida_min, retraso_llegada_min, cantidad_equipajes,
        origen_generacion)
    values (
        {_literal(vuelo_id)}, {fecha}, 'SCL', 'LIM', {salida}, {salida},
        {salida} + interval '2 hours', {salida} + interval '2 hours',
        0, 0, {cantidad}, 'GENERADOR');
    """


def _sql_equipaje(equipaje_id: str, vuelo_id: str) -> str:
    return f"""
    insert into public.equipaje (
        equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min,
        peso_kg, tipo_equipaje, origen_generacion)
    values (
        {_literal(equipaje_id)}, {_literal(vuelo_id)},
        {_reloj_sql} - interval '100 minutes', 90, 23.50, 'Regular',
        'GENERADOR');
    """


def _sql_escaneo(
    evento_id: str,
    equipaje_id: str,
    vuelo_id: str,
    *,
    tipo: str = "CHECKIN",
    minutos: int = -90,
    nodo: str = "SCL01",
) -> str:
    return f"""
    insert into public.evento_escaneo (
        evento_id, equipaje_id, vuelo_id, nodo_id, aeropuerto, tipo_evento,
        fecha_hora_utc, tecnologia, resultado_lectura, origen_generacion)
    values (
        {_literal(evento_id)}, {_literal(equipaje_id)}, {_literal(vuelo_id)},
        {_literal(nodo)}, 'SCL', {_literal(tipo)},
        {_reloj_sql} + interval '{minutos} minutes', 'QR', 'CONFIRMADO',
        'GENERADOR');
    """


def _sql_alerta(
    caso_id: str,
    alerta_id: str,
    equipaje_id: str,
    vuelo_id: str,
    fecha_expr: str,
    *,
    prioridad: str = "MEDIA",
    tipo_alerta: str = "ENTREGA_NO_CONFIRMADA",
) -> str:
    return f"""
    begin;
    insert into public.caso_busqueda (
        caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso,
        origen_generacion)
    values (
        {_literal(caso_id)}, {_literal(equipaje_id)}, {_literal(vuelo_id)},
        {fecha_expr}, 'SCL', {_literal(tipo_alerta)}, 'SCL01', 'SCL02',
        'ABIERTO', 'GENERADOR');
    insert into public.alerta (
        alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, prioridad,
        estado_alerta, origen_alerta, origen_generacion)
    values (
        {_literal(alerta_id)}, {_literal(caso_id)}, {_literal(equipaje_id)},
        {_literal(vuelo_id)}, {fecha_expr}, 'SCL', {_literal(tipo_alerta)},
        'SCL01', 'SCL02', {_literal(prioridad)}, 'PENDIENTE_REVISION',
        'DETECTOR', 'GENERADOR');
    commit;
    """


_ERROR = ""


def _exigir(test: unittest.TestCase) -> None:
    if _ERROR:
        test.fail(_ERROR)


def _afirmar(resultado, nombre: str, base: str) -> None:
    if resultado.codigo != 0:
        raise soporte.ErrorPostgres(
            f"{nombre} en {base}: {resultado.error.strip()}"
        )


class PruebaPublicacionVivaDb(unittest.TestCase):
    """Extremo a extremo contra Postgres desechable, con el modelo real."""

    pg: soporte.PostgresLocal = None  # type: ignore[assignment]
    _contador = 0
    _alertas = 0

    # -- ciclo de vida ----------------------------------------------------
    @classmethod
    def setUpClass(cls) -> None:
        global _ERROR
        if not TIENE_ENTORNO:
            raise unittest.SkipTest(MOTIVO_ENTORNO)
        if not RUTA_JOBO.is_file():
            _ERROR = f"falta el trabajo {RUTA_JOBO}"
            return
        try:
            cls.pg = soporte.PostgresLocal()
            cls.pg.iniciar()
        except unittest.SkipTest:
            raise
        except Exception as error:  # base no disponible
            raise unittest.SkipTest(f"base desechable no disponible: {error}") from error
        try:
            cls._preparar(soporte.BASE_POSTGRES)
        except Exception as error:
            cls.pg.detener()
            _ERROR = f"base desechable no preparada: {error}"
            return
        import publicar_simulacion

        cls.job = publicar_simulacion

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.pg is not None:
            cls.pg.detener()

    @classmethod
    def _preparar(cls, base: str) -> None:
        _afirmar(
            cls.pg.aplicar(MIGRACIONES[0], base=base), MIGRACIONES[0], base
        )
        roles = cls.pg.crear_rol_api()
        if roles.codigo != 0:
            raise soporte.ErrorPostgres(f"rol del API: {roles.error.strip()}")
        privilegios = cls.pg.simular_privilegios_supabase(base=base)
        if privilegios.codigo != 0:
            raise soporte.ErrorPostgres(
                f"roles de Supabase: {privilegios.error.strip()}"
            )
        for nombre in MIGRACIONES[1:]:
            _afirmar(cls.pg.aplicar(nombre, base=base), nombre, base)
        relojes = cls.pg.psql(_sql_relojes(), base=base)
        if relojes.codigo != 0:
            raise soporte.ErrorPostgres(f"relojes: {relojes.error.strip()}")

    def setUp(self) -> None:
        _exigir(self)
        self._entorno_previo = os.environ.get(VARIABLE_DSN)
        self._api_previo = os.environ.get(VARIABLE_DSN_API)
        os.environ[VARIABLE_DSN] = self.pg.dsn()
        os.environ.pop(VARIABLE_DSN_API, None)

    def tearDown(self) -> None:
        if self._entorno_previo is None:
            os.environ.pop(VARIABLE_DSN, None)
        else:
            os.environ[VARIABLE_DSN] = self._entorno_previo
        if self._api_previo is not None:
            os.environ[VARIABLE_DSN_API] = self._api_previo

    # -- utilidades -------------------------------------------------------
    def conexion(self):
        import psycopg

        return psycopg.connect(self.pg.dsn(), connect_timeout=10)

    def ejecutar(self, sql: str) -> None:
        resultado = self.pg.psql(sql)
        self.assertEqual(resultado.codigo, 0, resultado.error)

    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def _ids(self):
        type(self)._contador += 1
        n = type(self)._contador
        return {
            "vuelo": f"VUE-9{900000000 + n:010d}",
            "equipaje": f"BAG-9{900000000000 + n:012d}",
            "evento": f"EVT-9{9000000000000 + n:013d}",
            "segundo_evento": f"EVT-9{9000000000000 + 500000 + n:013d}",
        }

    def sembrar(
        self,
        *,
        con_escaneo: bool = True,
        escaneo_posterior: bool = False,
        verdad: bool = False,
    ) -> dict:
        ids = self._ids()
        self.ejecutar(_sql_vuelo(ids["vuelo"]))
        self.ejecutar(_sql_equipaje(ids["equipaje"], ids["vuelo"]))
        if con_escaneo:
            self.ejecutar(
                _sql_escaneo(ids["evento"], ids["equipaje"], ids["vuelo"])
            )
        if escaneo_posterior:
            # Lectura confirmada **después** del corte: existe en la base y no
            # debe entrar en la proyección del modelo.
            self.ejecutar(
                _sql_escaneo(
                    ids["segundo_evento"],
                    ids["equipaje"],
                    ids["vuelo"],
                    tipo="CLASIFICACION_ORIGEN",
                    minutos=-10,
                    nodo="SCL02",
                )
            )
        if verdad:
            self.ejecutar(
                "insert into interno.verdad_simulacion "
                "(equipaje_id, verdad, generado_en) values ("
                f"{_literal(ids['equipaje'])}, "
                "'{\"fuente\": \"GENERADOR\", \"incidencia\": "
                "{\"tipo\": \"EXTRAVIO\"}}'::jsonb, now());"
            )
        return ids

    def _datos_observados(self, equipaje_id: str) -> dict:
        """Entrada del modelo con **solo** hechos observados al corte."""
        import psycopg

        with psycopg.connect(self.pg.dsn(), connect_timeout=10) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "select e.equipaje_id, e.vuelo_id, e.fecha_checkin_utc, "
                    "e.peso_kg, e.tipo_equipaje, v.salida_programada_utc, "
                    "v.fecha_operacion, v.cantidad_equipajes "
                    "from public.equipaje e "
                    "join public.vuelo v on v.vuelo_id = e.vuelo_id "
                    "where e.equipaje_id = %s",
                    (equipaje_id,),
                )
                fila = cursor.fetchone()
                (
                    equipaje_id,
                    vuelo_id,
                    checkin,
                    peso,
                    tipo,
                    salida,
                    operacion,
                    cantidad,
                ) = fila
                corte = salida - timedelta(minutes=20)
                cursor.execute(
                    "select tipo_evento, fecha_hora_utc "
                    "from public.evento_escaneo "
                    "where equipaje_id = %s and resultado_lectura = 'CONFIRMADO' "
                    "and fecha_hora_utc <= %s "
                    "order by fecha_hora_utc, evento_id",
                    (equipaje_id, corte),
                )
                escaneos = [
                    {
                        "tipo_evento": tipo_evento,
                        "resultado_lectura": "CONFIRMADO",
                        "fecha_hora_utc": fecha.isoformat(),
                    }
                    for tipo_evento, fecha in cursor.fetchall()
                ]
                cursor.execute(
                    "select reloj_utc from public.generador_estado "
                    "where simulacion_id = 'SIM-RIESGO'"
                )
                reloj = cursor.fetchone()[0]
        return {
            "equipaje": {
                "equipaje_id": equipaje_id,
                "vuelo_id": vuelo_id,
                "fecha_checkin_utc": checkin.isoformat(),
                "peso_kg": float(peso),
                "tipo_equipaje": tipo,
            },
            "vuelo": {
                "vuelo_id": vuelo_id,
                "salida_programada_utc": salida.isoformat(),
                "fecha_operacion": operacion.isoformat(),
                "cantidad_equipajes": cantidad,
            },
            "escaneos": escaneos,
            "corte_utc": corte,
            "reloj_utc": reloj,
        }

    def _esperado(self, datos: dict, escaneos=None):
        import inferir_simulacion

        return inferir_simulacion.puntuar_equipaje(
            datos["equipaje"],
            datos["vuelo"],
            datos["escaneos"] if escaneos is None else escaneos,
            ahora_utc=datos["reloj_utc"].isoformat(),
        )

    def _drenar_cola(self) -> None:
        """Publica lo que quede elegible para que el límite sea determinista."""
        codigo, resumen, error = self.correr("--limite", "500")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(resumen["errores"], 0)

    def correr(self, *argumentos: str) -> tuple[int, dict, str]:
        salida = io.StringIO()
        error = io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(error):
            codigo = self.job.main(list(argumentos))
        texto = salida.getvalue().strip()
        resumen = json.loads(texto) if texto else {}
        return codigo, resumen, error.getvalue()

    def correr_proceso(self, entorno: dict | None = None):
        heredado = dict(os.environ)
        if entorno is not None:
            heredado.update(entorno)
        return subprocess.run(
            [sys.executable, str(RUTA_JOBO), "--limite", "20"],
            cwd=str(RAIZ_API.parent),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            env=heredado,
        )

    def observar(self, equipaje_id: str) -> dict:
        fila = self.escalar(
            "select procedencia || '|' || particion || '|' || modelo || '|' || "
            "version_modelo || '|' || puntaje::text || '|' || umbral::text || '|' || "
            "to_char(corte_utc at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') "
            "from public.puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)}"
        )
        self.assertNotEqual(fila, "")
        procedencia, particion, modelo, version, puntaje, umbral, corte = fila.split("|")
        return {
            "procedencia": procedencia,
            "particion": particion,
            "modelo": modelo,
            "version_modelo": version,
            "puntaje": float(puntaje),
            "umbral": float(umbral),
            "corte_utc": corte,
        }

    def crear_alerta(
        self,
        equipaje_id: str,
        vuelo_id: str,
        fecha_expr: str,
        *,
        prioridad: str = "MEDIA",
        tipo_alerta: str = "ENTREGA_NO_CONFIRMADA",
    ) -> str:
        type(self)._alertas += 1
        n = type(self)._alertas
        self.ejecutar(
            _sql_alerta(
                f"CAS-{90000 + n}",
                f"ALT-{90000 + n}",
                equipaje_id,
                vuelo_id,
                fecha_expr,
                prioridad=prioridad,
                tipo_alerta=tipo_alerta,
            )
        )
        return f"ALT-{90000 + n}"

    def leer(self, alerta_id: str, claims_valor: dict, corte: str | None = None):
        lineas = [
            "\\set VERBOSITY verbose",
            "begin;",
            soporte.sql_claims(claims_valor),
        ]
        if corte is not None:
            lineas.append(
                "do $corte$ begin perform set_config('request.corte_utc', "
                f"$valor${corte}$valor$, true); end $corte$;"
            )
        lineas += [
            "set local role api_app;",
            "select coalesce(public.riesgo_publicado_alerta("
            f"{_literal(alerta_id)})::text, 'NULL');",
            "rollback;",
        ]
        resultado = self.pg.psql("\n".join(lineas))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        texto = resultado.salida.splitlines()[-1]
        return None if texto == "NULL" else json.loads(texto)

    # -- integración extremo a extremo ------------------------------------
    def test_integracion_generador_modelo_base_y_panel(self):
        ids = self.sembrar()
        datos = self._datos_observados(ids["equipaje"])
        esperado = self._esperado(datos)
        self.assertEqual(esperado.estado, "PUNTAJE")

        proceso = self.correr_proceso()
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        resumen = json.loads(proceso.stdout)
        self.assertEqual(resumen["modo"], "publicacion_simulacion")
        self.assertGreaterEqual(resumen["puntajes_publicados"], 1)
        self.assertGreaterEqual(resumen["evidencias_registradas"], 1)

        fila = self.observar(ids["equipaje"])
        self.assertEqual(fila["procedencia"], PROCEDENCIA_VIVA)
        self.assertEqual(fila["particion"], PARTICION_VIVA)
        self.assertEqual(fila["modelo"], MODELO)
        self.assertEqual(fila["version_modelo"], esperado.version_modelo)
        self.assertAlmostEqual(fila["puntaje"], esperado.puntaje, places=12)
        self.assertAlmostEqual(fila["umbral"], esperado.umbral, places=12)
        self.assertEqual(
            fila["corte_utc"],
            esperado.corte_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        evidencia = self.escalar(
            "select (pb.observado_en >= p.disponible_desde)::text || '|' || "
            "(pb.observado_en <= now())::text || '|' || "
            "(pb.observado_en >= p.corte_utc)::text || '|' || "
            "(pb.txid_insercion_puntaje = p.txid_insercion)::text "
            "from public.puntaje_riesgo p "
            "join public.publicacion_puntaje_riesgo pb "
            "on pb.equipaje_id = p.equipaje_id and pb.vuelo_id = p.vuelo_id "
            f"where p.equipaje_id = {_literal(ids['equipaje'])}"
        )
        self.assertEqual(evidencia, "true|true|true|true")

        # La alerta MEDIA posterior a la observación muestra el puntaje al
        # operador por la función que ya usa el panel.
        alerta = self.crear_alerta(ids["equipaje"], ids["vuelo"], "now()")
        variante = self.leer(alerta, OPERADOR)
        self.assertIsNotNone(variante)
        self.assertEqual(
            set(variante),
            {"disponible", "puntaje", "umbral", "supera_umbral", "modelo", "corte_utc"},
        )
        self.assertEqual(variante["disponible"], True)
        self.assertAlmostEqual(variante["puntaje"], esperado.puntaje, places=12)
        self.assertAlmostEqual(variante["umbral"], esperado.umbral, places=12)
        self.assertEqual(
            variante["supera_umbral"], esperado.puntaje >= esperado.umbral
        )
        self.assertEqual(variante["corte_utc"], fila["corte_utc"])
        self.assertIsNone(self.leer(alerta, PASAJERO))

    def test_no_se_filtran_escaneos_posteriores_al_corte(self):
        ids = self.sembrar(escaneo_posterior=True)
        # Lo que el trabajo ve es la salida del selector: solo lecturas en o
        # antes del corte. El escaneo posterior existe en la base y no aparece.
        import psycopg

        with psycopg.connect(self.pg.dsn(), connect_timeout=10) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "select corte_utc, equipaje, vuelo, escaneos "
                    "from public.candidatos_puntaje_simulacion(20) "
                    "where equipaje_id = %s",
                    (ids["equipaje"],),
                )
                corte, equipaje, vuelo, escaneos = cursor.fetchone()
        self.assertEqual(len(escaneos), 1)
        self.assertEqual(escaneos[0]["tipo_evento"], "CHECKIN")
        self.assertLessEqual(
            datetime.fromisoformat(escaneos[0]["fecha_hora_utc"]), corte
        )
        esperado = self._esperado(
            {
                "equipaje": equipaje,
                "vuelo": vuelo,
                "escaneos": escaneos,
                "corte_utc": corte,
                "reloj_utc": self._reloj(),
            }
        )
        codigo, resumen, error = self.correr("--limite", "20")
        self.assertEqual(codigo, 0, error)
        self.assertGreaterEqual(resumen["puntajes_publicados"], 1)
        fila = self.observar(ids["equipaje"])
        self.assertAlmostEqual(fila["puntaje"], esperado.puntaje, places=12)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.evento_escaneo "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            "2",
        )

    def _reloj(self):
        import psycopg

        with psycopg.connect(self.pg.dsn(), connect_timeout=10) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "select reloj_utc from public.generador_estado "
                    "where simulacion_id = 'SIM-RIESGO'"
                )
                return cursor.fetchone()[0]

    def _falla_de_proyeccion(self, malos: set[str]):
        """Sustituye el modelo solo para los equipajes indicados.

        Simula un defecto de datos **de fila** (el caso que puede estrellar el
        avance): el selector los ofrece porque la base los considera elegibles,
        pero la proyección del modelo no puede construir sus características.
        """
        original = self.job.inferencia.puntuar_equipaje

        def falla(equipaje, vuelo, escaneos, *, ahora_utc, contexto=None):
            if equipaje["equipaje_id"] in malos:
                raise self.job.inferencia.ErrorProyeccion("defecto de fila simulado")
            return original(
                equipaje, vuelo, escaneos, ahora_utc=ahora_utc, contexto=contexto
            )

        return mock.patch.object(
            self.job.inferencia, "puntuar_equipaje", side_effect=falla
        )

    def test_una_fila_defectuosa_no_estrella_el_avance(self):
        # El límite se llena con filas que fallan en la proyección; la buena
        # queda detrás. El avance debe llegar a ella en la corrida siguiente.
        self._drenar_cola()
        malos = {self.sembrar()["equipaje"] for _ in range(3)}
        bueno = self.sembrar()["equipaje"]
        with self._falla_de_proyeccion(malos):
            codigo, primero, error = self.correr("--limite", "3")
            self.assertEqual(codigo, 2, error)
            self.assertEqual(primero["errores"], 3)
            self.assertEqual(primero["cuarentenados"], 3)
            self.assertEqual(primero["puntajes_publicados"], 0)
            # La fila defectuosa no se marca como puntuada: la cuarentena es
            # estado operativo, no una fila de puntaje.
            for equipaje_id in malos:
                self.assertEqual(
                    self.escalar(
                        "select count(*) from public.puntaje_riesgo "
                        f"where equipaje_id = {_literal(equipaje_id)}"
                    ),
                    "0",
                )
                self.assertEqual(
                    self.escalar(
                        "select count(*) || '|' || min(intentos) "
                        "from public.puntaje_simulacion_cuarentena "
                        f"where equipaje_id = {_literal(equipaje_id)}"
                    ),
                    "1|1",
                )
            codigo, segundo, error = self.correr("--limite", "3")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(segundo["errores"], 0)
        self.assertEqual(segundo["cuarentenados"], 0)
        self.assertGreaterEqual(segundo["puntajes_publicados"], 1)
        self.assertEqual(self.observar(bueno)["procedencia"], PROCEDENCIA_VIVA)

    def test_la_cuarentena_se_revisa_y_se_libera_al_puntuar(self):
        self._drenar_cola()
        malo = self.sembrar()["equipaje"]
        self.sembrar()  # una buena detrás: no debe quedar bloqueada
        malos = {malo}
        with self._falla_de_proyeccion(malos):
            codigo, primero, error = self.correr("--limite", "20")
            self.assertEqual(codigo, 2, error)
            self.assertEqual(primero["cuarentenados"], 1)
            self.assertEqual(
                self.escalar(
                    "select intentos || '|' || "
                    "(reintentar_desde > now())::text "
                    "from public.puntaje_simulacion_cuarentena "
                    f"where equipaje_id = {_literal(malo)}"
                ),
                "1|true",
            )
            # Vence la espera: la fila vuelve a ser candidata y falla de nuevo.
            self.ejecutar(
                "update public.puntaje_simulacion_cuarentena "
                "set reintentar_desde = now() - interval '1 second', "
                "ultimo_intento_en = now() - interval '2 seconds' "
                f"where equipaje_id = {_literal(malo)}"
            )
            codigo, segundo, error = self.correr("--limite", "20")
            self.assertEqual(codigo, 2, error)
            self.assertEqual(segundo["errores"], 1)
            self.assertEqual(segundo["cuarentenados"], 1)
            self.assertEqual(
                self.escalar(
                    "select intentos || '|' || "
                    "(reintentar_desde > now())::text "
                    "from public.puntaje_simulacion_cuarentena "
                    f"where equipaje_id = {_literal(malo)}"
                ),
                "2|true",
            )
        # El defecto se corrige: vence la espera otra vez y ahora sí se puntúa;
        # el publicador borra la cuarentena.
        self.ejecutar(
            "update public.puntaje_simulacion_cuarentena "
            "set reintentar_desde = now() - interval '1 second', "
            "ultimo_intento_en = now() - interval '2 seconds' "
            f"where equipaje_id = {_literal(malo)}"
        )
        codigo, tercero, error = self.correr("--limite", "20")
        self.assertEqual(codigo, 0, error)
        self.assertGreaterEqual(tercero["puntajes_publicados"], 1)
        self.assertEqual(self.observar(malo)["procedencia"], PROCEDENCIA_VIVA)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {_literal(malo)}"
            ),
            "0",
        )

    def test_un_fallo_ajeno_no_se_cuarentena(self):
        self._drenar_cola()
        ids = self.sembrar()
        original = self.job.inferencia.puntuar_equipaje

        def revienta(*_argumentos, **_opciones):
            raise RuntimeError("fallo de infraestructura simulado")

        with mock.patch.object(
            self.job.inferencia, "puntuar_equipaje", side_effect=revienta
        ):
            with self.assertRaises(RuntimeError):
                self.correr("--limite", "20")
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            "0",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            "0",
        )
        # Y el rol del API no deja cuarentenas: la guarda de seguridad aborta.
        dsn_api = self.pg.dsn(usuario="api_login")
        proceso = self.correr_proceso(
            entorno={VARIABLE_DSN: dsn_api, VARIABLE_DSN_API: dsn_api}
        )
        self.assertEqual(proceso.returncode, 3)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            "0",
        )
        # Restaura la función original (el patch ya salió) y drena la fila.
        self.assertEqual(original.__name__, "puntuar_equipaje")
        self._drenar_cola()

    def test_la_verdad_interna_no_es_un_predictor(self):
        ids = self.sembrar(verdad=True)
        datos = self._datos_observados(ids["equipaje"])
        esperado = self._esperado(datos)
        codigo, resumen, error = self.correr("--limite", "20")
        self.assertEqual(codigo, 0, error)
        fila = self.observar(ids["equipaje"])
        self.assertAlmostEqual(fila["puntaje"], esperado.puntaje, places=12)

    def test_una_alerta_anterior_a_la_publicacion_no_se_retrofechan(self):
        ids = self.sembrar()
        codigo, _, error = self.correr("--limite", "20")
        self.assertEqual(codigo, 0, error)
        # ALTA emitida antes de que existiera la evidencia observada.
        alerta = self.crear_alerta(
            ids["equipaje"],
            ids["vuelo"],
            "(select pb.observado_en - interval '1 second' "
            "from public.publicacion_puntaje_riesgo pb "
            f"where pb.equipaje_id = {_literal(ids['equipaje'])})",
            prioridad="ALTA",
        )
        self.assertIsNone(self.leer(alerta, OPERADOR))
        # Una alerta del mismo par posterior a la observación sí se lee (otra
        # regla: 015 permite una alerta generada por maleta y regla).
        visible = self.crear_alerta(
            ids["equipaje"],
            ids["vuelo"],
            "now()",
            tipo_alerta="CARGA_SIN_ESCANEO",
        )
        self.assertIsNotNone(self.leer(visible, OPERADOR))

    def test_doble_corrida_y_limite_son_idempotentes_y_acotados(self):
        self._drenar_cola()
        ids = self.sembrar()
        codigo, primero, error = self.correr("--limite", "1")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(primero["puntajes_publicados"], 1)
        segundo_id = self.sembrar()
        codigo, segundo, error = self.correr("--limite", "1")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(segundo["puntajes_publicados"], 1)
        # Las dos corridas puntuaron una maleta cada una, sin duplicar.
        for equipaje_id in (ids["equipaje"], segundo_id["equipaje"]):
            self.assertEqual(
                self.escalar(
                    "select count(*) from public.puntaje_riesgo "
                    f"where equipaje_id = {_literal(equipaje_id)}"
                ),
                "1",
            )
        disponible = self.escalar(
            "select to_char(disponible_desde at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
            "from public.puntaje_riesgo "
            f"where equipaje_id = {_literal(ids['equipaje'])}"
        )
        codigo, repetido, error = self.correr("--limite", "20")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(repetido["puntajes_publicados"], 0)
        self.assertEqual(repetido["evidencias_registradas"], 0)
        self.assertEqual(
            self.escalar(
                "select to_char(disponible_desde at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
                "from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            disponible,
        )

    def test_no_elegibles_no_bloquean_el_avance(self):
        # Una maleta sin escaneo al corte no es candidata (NO_ELEGIBLE
        # terminal): no consume el límite y la elegible se publica.
        self._drenar_cola()
        self.sembrar(con_escaneo=False)
        ids = self.sembrar()
        codigo, resumen, error = self.correr("--limite", "1")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(resumen["puntajes_publicados"], 1)
        self.assertEqual(self.observar(ids["equipaje"])["procedencia"], PROCEDENCIA_VIVA)

    def test_el_rol_del_api_falla_cerrado_sin_filtrar_credenciales(self):
        ids = self.sembrar()
        dsn_api = self.pg.dsn(usuario="api_login")
        proceso = self.correr_proceso(
            entorno={VARIABLE_DSN: dsn_api, VARIABLE_DSN_API: dsn_api}
        )
        self.assertEqual(proceso.returncode, 3)
        self.assertNotIn(dsn_api, proceso.stderr)
        self.assertNotIn(self.pg.dsn(), proceso.stderr)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            "0",
        )
        # No hay respaldo silencioso: sin la variable propia se falla antes de
        # conectar aunque DATABASE_URL exista.
        proceso = self.correr_proceso(
            entorno={VARIABLE_DSN: "", VARIABLE_DSN_API: dsn_api}
        )
        self.assertEqual(proceso.returncode, 3)
        self.assertIn(VARIABLE_DSN, proceso.stderr)
        self.assertNotIn(dsn_api, proceso.stderr)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(ids['equipaje'])}"
            ),
            "0",
        )

    def test_el_plan_en_seco_no_conecta_ni_escribe(self):
        codigo, resumen, error = self.correr("--seco")
        self.assertEqual(codigo, 0, error)
        self.assertEqual(resumen["modo"], "seco")
        self.assertEqual(resumen["modelo"], MODELO)
        self.assertIn("umbral", resumen)


class PruebaCliSinBase(unittest.TestCase):
    """Guarda de entorno: sin DSN propio no hay conexión ni escritura."""

    def test_sin_dsn_falla_saneado_y_no_lee_la_conexion_del_api(self):
        if not TIENE_ENTORNO:
            raise unittest.SkipTest(MOTIVO_ENTORNO)
        if not RUTA_JOBO.is_file():
            self.fail(f"falta el trabajo {RUTA_JOBO}")
        centinela = "host=10.255.255.1 dbname=api user=api_app"
        heredado = {k: v for k, v in os.environ.items() if k != VARIABLE_DSN}
        heredado[VARIABLE_DSN_API] = centinela
        proceso = subprocess.run(
            [sys.executable, str(RUTA_JOBO), "--limite", "1"],
            cwd=str(RAIZ_API.parent),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=heredado,
        )
        self.assertEqual(proceso.returncode, 3)
        self.assertIn(VARIABLE_DSN, proceso.stderr)
        self.assertNotIn(centinela, proceso.stderr)
        self.assertNotIn("api_app", proceso.stderr)
        self.assertEqual(proceso.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
