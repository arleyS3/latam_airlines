#!/usr/bin/env python3
"""Pruebas del registro de operadores y del despacho de alertas (S8 · T30).

Cubren las reglas verificables de la unidad, con la base desechable de
``pg_local.py`` y el planificador real de ``pg_cron``:

- ``public.operador``: columnas, catálogo de aeropuerto, tope entre 1 y 20,
  ``creado_en`` del servidor, RLS activa y **sin** políticas, sin privilegios para
  ``api_app`` ni para ``anon``/``authenticated``, y el rol confiable conserva los
  suyos.
- ``public.registrar_operador(...)``: idempotente, conserva la capacidad pactada,
  retira con ``activo = false`` sin borrar y **nunca** inserta a quien no es
  operador; exige identidad confiable.
- ``public.asignar_alertas(...)``: respeta el tope de cada operador y el
  parámetro que lo sustituye, informa las omitidas por capacidad, es determinista
  para la misma entrada, nunca cruza aeropuertos, deja la cola libre cuando no
  hay operadores, no reasigna lo ya asignado y libera cupo cuando una alerta sale
  de ``PENDIENTE_REVISION``.
- La política de lectura de ``alerta``: el operador ve su cola libre y lo suyo,
  nunca lo de un compañero; el presentador sigue viendo todo y el pasajero nada.
- La agenda: la migración no agenda nada por sí sola, ``latam-asignar-alertas``
  queda con nombre, agenda UTC de cinco minutos desfasada del generador, comando
  y identidad confiable; repetir la activación no duplica y **convive** con
  ``latam-avanzar-simulacion``.

Ejecución::

    python3 -m unittest discover -s api/pruebas/asignacion_db -v

La base es un Postgres 16/17 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas de base se omiten con motivo explícito y las de
contrato de archivos siguen corriendo.
"""

from __future__ import annotations

import csv
import json
import re
import unittest
from pathlib import Path

from pg_local import BASE, MIGRACION_ASIGNACION, MIGRACIONES_PREVIAS, PostgresLocal

RAIZ = Path(__file__).resolve().parents[3]
RAIZ_API = Path(__file__).resolve().parents[2]
RUTA_MIGRACION = RAIZ_API / "migraciones" / MIGRACION_ASIGNACION
RUTA_DOC = RAIZ_API / "datos" / "USUARIOS.md"
DIR_DATOS = RAIZ / "datasets"

TRABAJO = "latam-asignar-alertas"
TRABAJO_GENERADOR = "latam-avanzar-simulacion"
AGENDA = "1-59/5 * * * *"
AGENDA_GENERADOR = "*/5 * * * *"
COMANDO = "select public.asignar_alertas()"
SIM = "SIM-PILOTO-2026"

OPERADOR_A = "aaaaaaaa-1111-4111-8111-111111111111"
OPERADOR_B = "bbbbbbbb-1111-4111-8111-111111111111"
OPERADOR_C = "cccccccc-1111-4111-8111-111111111111"
PASAJERO = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

# Después de la última alerta del CSV: toda la tabla al corte.
CORTE_TODOS = "2027-01-01T00:00:00Z"
# Antes de la primera alerta del CSV: nada al corte.
CORTE_ANTES = "2026-07-01T00:00:00Z"

SQLSTATE_PERMISO = "42501"
SQLSTATE_ARGUMENTO = "22023"
SQLSTATE_SIN_CRON = "LAT06"
SQLSTATE_INTEGRIDAD = "LAT07"

SQL_ROLES = """
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'api_login') then
        create role api_login login;
    end if;
end
$$;
grant api_login to postgres;
"""

#: Simulación mínima para poder activar la agenda del generador: la activación
#: de `008` exige la fila, no la usa para despachar.
SQL_SIMULACION = f"""
insert into public.simulacion
    (simulacion_id, paso, estado, reloj_utc, inicio_utc, fin_utc)
values
    ('{SIM}', 0, 'EN_CURSO', '2026-07-01T00:00:00Z',
     '2026-07-01T00:00:00Z', '2026-07-02T00:00:00Z');
"""


# -- CSV reales, en solo lectura --------------------------------------------


def _leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


ALERTAS_COLUMNAS, ALERTAS = _leer_csv("agentes", "alertas.csv")
CASOS_COLUMNAS, CASOS = _leer_csv("busqueda", "casos_busqueda.csv")
EQUIPAJES_COLUMNAS, EQUIPAJES = _leer_csv("base", "equipajes.csv")
VUELOS_COLUMNAS, VUELOS = _leer_csv("base", "vuelos.csv")
NODOS_COLUMNAS, NODOS = _leer_csv("busqueda", "nodos.csv")


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(_literal(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def _carga_desde_csv() -> str:
    """Inserta las filas mínimas para las 30 alertas del CSV real (§7.2)."""
    casos_ids = {fila["caso_id"] for fila in ALERTAS}
    equipajes_ids = {fila["equipaje_id"] for fila in ALERTAS}
    vuelos_ids = {fila["vuelo_id"] for fila in ALERTAS}
    nodos_ids = {fila["ultimo_nodo_confirmado"] for fila in ALERTAS} | {
        fila["nodo_objetivo"] for fila in ALERTAS
    }
    partes = [
        _insertar("vuelo", VUELOS_COLUMNAS,
                  [f for f in VUELOS if f["vuelo_id"] in vuelos_ids]),
        _insertar("equipaje", EQUIPAJES_COLUMNAS,
                  [f for f in EQUIPAJES if f["equipaje_id"] in equipajes_ids]),
        _insertar("nodo", NODOS_COLUMNAS,
                  [f for f in NODOS if f["nodo_id"] in nodos_ids]),
        _insertar("caso_busqueda", CASOS_COLUMNAS,
                  [f for f in CASOS if f["caso_id"] in casos_ids]),
        _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
    ]
    return "\n".join(["begin;", *partes, "commit;"])


# -- utilidades SQL ----------------------------------------------------------


def claims_sql(claims: dict | None) -> str:
    carga = "" if claims is None else json.dumps(
        claims, separators=(",", ":"), ensure_ascii=False
    )
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def corte_sql(corte: str) -> str:
    return (
        "do $corte$ begin perform set_config('request.corte_utc', "
        f"$valor${corte}$valor$, true); end $corte$;"
    )


def claims(sub: str, rol: str, aeropuerto: str | None = None) -> dict:
    app_metadata = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return {"sub": sub, "app_metadata": app_metadata}


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


# -- base desechable --------------------------------------------------------

pg = PostgresLocal()
_error_preparacion: str = ""
_omitida_base: str = ""


def setUpModule() -> None:  # noqa: N802 (nombre que exige unittest)
    global _error_preparacion, _omitida_base
    if not RUTA_MIGRACION.is_file():
        _error_preparacion = f"falta la migración {RUTA_MIGRACION}"
        return
    try:
        pg.iniciar()
        extension = pg.psql("create extension if not exists pg_cron;")
        if extension.codigo != 0:
            raise RuntimeError(
                "la imagen local no pudo crear pg_cron: " f"{extension.error.strip()}"
            )

        roles = pg.psql(SQL_ROLES, usuario="supabase_admin")
        if roles.codigo != 0:
            raise RuntimeError(f"la preparación de roles falló: {roles.error.strip()}")

        aplicadas = pg.aplicar_migraciones(("001_esquema.sql",))
        for nombre, resultado in aplicadas.items():
            if resultado.codigo != 0:
                raise RuntimeError(
                    f"la migración {nombre} falló: {resultado.error.strip()}"
                )
        # `api_app` lo crea 001; la sesión de la prueba necesita poder cambiar a
        # ese rol para leer bajo la política real.
        miembro = pg.psql("grant api_app to postgres;")
        if miembro.codigo != 0:
            raise RuntimeError(f"no se pudo entrar como api_app: {miembro.error.strip()}")

        aplicadas = pg.aplicar_migraciones(MIGRACIONES_PREVIAS[1:])
        for nombre, resultado in aplicadas.items():
            if resultado.codigo != 0:
                raise RuntimeError(
                    f"la migración {nombre} falló: {resultado.error.strip()}"
                )

        cargada = pg.psql(_carga_desde_csv())
        if cargada.codigo != 0:
            raise RuntimeError(f"la carga de la semilla falló: {cargada.error.strip()}")

        unidad = pg.aplicar_migraciones((MIGRACION_ASIGNACION,))
        if unidad[MIGRACION_ASIGNACION].codigo != 0:
            raise RuntimeError(
                f"la migración {MIGRACION_ASIGNACION} falló: "
                f"{unidad[MIGRACION_ASIGNACION].error.strip()}"
            )

        # La migración no agenda nada: la agenda solo existe tras la activación
        # explícita, y las pruebas la limpian en cada `setUp`.
        if pg.escalar("select count(*) from cron.job;") != "0":
            raise RuntimeError("la migración dejó trabajos agendados sin activación")
    except unittest.SkipTest as omitida:
        _omitida_base = str(omitida) or "sin Docker o sin la imagen local"
        pg.detener()
    except Exception as error:  # noqa: BLE001 - se reporta como fallo, no como error
        _error_preparacion = f"no se pudo preparar la base desechable: {error}"
        pg.detener()


def tearDownModule() -> None:  # noqa: N802
    pg.detener()


class AsignacionBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable con pg_cron real."""

    pg = pg

    def setUp(self) -> None:
        if _omitida_base:
            self.skipTest(_omitida_base)
        if _error_preparacion:
            self.fail(_error_preparacion)
        self.limpiar_agenda()
        self.reiniciar_cola()

    # -- agenda ----------------------------------------------------------
    def trabajos(self) -> list[str]:
        return self.pg.filas("select jobname from cron.job order by jobname;")

    def limpiar_agenda(self) -> None:
        """Desagenda los dos trabajos para que no corran durante las pruebas."""
        for nombre in (TRABAJO, TRABAJO_GENERADOR):
            self.pg.psql(f"select cron.unschedule('{nombre}');")

    # -- estado de la cola ------------------------------------------------
    def reiniciar_cola(self) -> None:
        """Cola limpia: sin alertas asignadas, todas pendientes y sin operadores."""
        resultado = self.pg.psql(
            "delete from public.operador;\n"
            "update public.alerta set estado_alerta = 'PENDIENTE_REVISION';\n"
            "update public.alerta set asignada_a = null, asignada_en = null;"
        )
        if resultado.codigo != 0:
            raise RuntimeError(f"no se pudo reiniciar la cola: {resultado.error.strip()}")

    def psql_ok(self, sql: str, usuario: str = "postgres") -> str:
        resultado = self.pg.psql(sql, usuario=usuario)
        if resultado.codigo != 0:
            self.fail(f"la sentencia debía aceptarse: {resultado.error.strip()}")
        return resultado.salida

    def rechazo(self, sql: str, usuario: str = "postgres") -> str:
        resultado = self.pg.psql(
            "\\set VERBOSITY verbose\n" + sql, usuario=usuario
        )
        self.assertNotEqual(
            resultado.codigo, 0, "la sentencia debía rechazarse y se aceptó"
        )
        return resultado.error

    def escalar(self, sql: str, usuario: str = "postgres") -> str:
        return self.pg.escalar(sql, usuario=usuario)

    def filas(self, sql: str, usuario: str = "postgres") -> list[str]:
        return self.pg.filas(sql, usuario=usuario)

    # -- registro y despacho ----------------------------------------------
    def registrar(self, sub: str, aeropuerto: str) -> str:
        return self.escalar(
            f"select public.registrar_operador('{sub}'::uuid, '{aeropuerto}');"
        )

    def capacidad(self, sub: str, valor: int) -> None:
        self.psql_ok(
            f"update public.operador set capacidad = {int(valor)} "
            f"where sub = '{sub}'::uuid;"
        )

    def despachar(self, tope: int | None = None) -> dict:
        argumento = "" if tope is None else str(int(tope))
        return json.loads(self.psql_ok(f"select public.asignar_alertas({argumento})::text;"))

    def asignadas(self, aeropuerto: str | None = None) -> dict[str, str]:
        filtro = "" if aeropuerto is None else f" and aeropuerto = '{aeropuerto}'"
        pares = self.filas(
            "select alerta_id, asignada_a from public.alerta "
            f"where asignada_a is not null{filtro} order by alerta_id;"
        )
        return dict(par.split("|", 1) for par in pares)

    def por_operador(self, sub: str) -> int:
        return int(self.escalar(
            "select count(*) from public.alerta "
            f"where asignada_a = '{sub}'::uuid "
            "and estado_alerta = 'PENDIENTE_REVISION';"
        ))

    def cola(self, aeropuerto: str) -> list[str]:
        return self.filas(
            "select alerta_id from public.alerta "
            f"where aeropuerto = '{aeropuerto}' "
            "and asignada_a is null "
            "and estado_alerta = 'PENDIENTE_REVISION' "
            "order by (prioridad = 'ALTA') desc, fecha_alerta_utc, alerta_id;"
        )

    def pendientes(self) -> int:
        return int(self.escalar(
            "select count(*) from public.alerta "
            "where asignada_a is null and estado_alerta = 'PENDIENTE_REVISION';"
        ))

    # -- lectura por rol --------------------------------------------------
    def visibles(self, claims_jwt: dict | None, *sentencias: str,
                 corte: str = CORTE_TODOS) -> list[str]:
        lineas = ["begin;", claims_sql(claims_jwt), corte_sql(corte),
                  "set local role api_app;", *sentencias, "rollback;"]
        salida = self.pg.consulta("\n".join(lineas))
        return [linea for linea in salida.splitlines() if linea != ""]

    def visibles_contar(self, claims_jwt: dict | None, corte: str = CORTE_TODOS) -> int:
        return int(self.visibles(
            claims_jwt, "select count(*) from public.alerta;", corte=corte
        )[0])

    def rechazo_como_api(self, claims_jwt: dict | None, sentencia: str) -> str:
        """Ejecuta una sentencia como ``api_app`` esperando que el motor la niegue."""
        lineas = ["begin;", claims_sql(claims_jwt), corte_sql(CORTE_TODOS),
                  "set local role api_app;", sentencia, "rollback;"]
        resultado = self.pg.psql("\\set VERBOSITY verbose\n" + "\n".join(lineas))
        self.assertNotEqual(
            resultado.codigo, 0, "la sentencia debía rechazarse y se aceptó"
        )
        return resultado.error


# ---------------------------------------------------------------------------
# Registro de operadores
# ---------------------------------------------------------------------------
class PruebasRegistro(AsignacionBase):
    def test_la_tabla_tiene_las_columnas_y_los_topes_pactados(self):
        columnas = self.escalar(
            "select string_agg(column_name, ',' order by ordinal_position) "
            "from information_schema.columns "
            "where table_schema = 'public' and table_name = 'operador';"
        )
        self.assertEqual(columnas, "sub,aeropuerto,activo,capacidad,creado_en")
        self.assertEqual(
            self.escalar(
                "select data_type from information_schema.columns "
                "where table_schema='public' and table_name='operador' "
                "and column_name='sub';"
            ),
            "uuid",
        )
        self.assertEqual(
            self.escalar(
                "select column_default from information_schema.columns "
                "where table_schema='public' and table_name='operador' "
                "and column_name='capacidad';"
            ),
            "5",
        )
        self.assertEqual(
            self.escalar(
                "select column_default from information_schema.columns "
                "where table_schema='public' and table_name='operador' "
                "and column_name='activo';"
            ),
            "true",
        )

        self.assertEqual(self.registrar(OPERADOR_A, "SCL"), "creado")
        for valor in ("'EZE'", "null"):
            with self.subTest(aeropuerto=valor):
                error = self.rechazo(
                    "insert into public.operador (sub, aeropuerto) values "
                    f"('{OPERADOR_B}'::uuid, {valor});"
                )
                self.assertEqual(sqlstate(error), "23502" if valor == "null" else "23514")
        for capacidad in (0, 21):
            with self.subTest(capacidad=capacidad):
                error = self.rechazo(
                    f"update public.operador set capacidad = {capacidad} "
                    f"where sub = '{OPERADOR_A}'::uuid;"
                )
                self.assertEqual(sqlstate(error), "23514")
        error = self.rechazo(
            "insert into public.operador (sub, aeropuerto) values "
            f"('{OPERADOR_A}'::uuid, 'LIM');"
        )
        self.assertEqual(sqlstate(error), "23505")

    def test_creado_en_lo_fija_el_servidor_y_no_se_reescribe(self):
        self.psql_ok(
            "insert into public.operador (sub, aeropuerto, creado_en) values "
            f"('{OPERADOR_A}'::uuid, 'SCL', '1999-01-01T00:00:00Z');"
        )
        creado = self.escalar(
            f"select creado_en from public.operador where sub = '{OPERADOR_A}'::uuid;"
        )
        self.assertNotIn("1999", creado)
        self.psql_ok(
            "update public.operador set creado_en = '1999-01-01T00:00:00Z' "
            f"where sub = '{OPERADOR_A}'::uuid;"
        )
        self.assertEqual(
            self.escalar(
                f"select creado_en from public.operador "
                f"where sub = '{OPERADOR_A}'::uuid;"
            ),
            creado,
        )

    def test_registrar_es_idempotente_y_conserva_la_capacidad(self):
        self.assertEqual(self.registrar(OPERADOR_A, "SCL"), "creado")
        self.capacidad(OPERADOR_A, 9)
        creado = self.escalar(
            f"select creado_en from public.operador where sub = '{OPERADOR_A}'::uuid;"
        )
        self.assertEqual(self.registrar(OPERADOR_A, "SCL"), "sin_cambios")
        self.assertEqual(
            self.escalar(
                f"select capacidad from public.operador where sub = '{OPERADOR_A}'::uuid;"
            ),
            "9",
        )
        self.assertEqual(
            self.escalar(
                f"select creado_en from public.operador where sub = '{OPERADOR_A}'::uuid;"
            ),
            creado,
        )
        self.assertEqual(self.registrar(OPERADOR_A, "LIM"), "actualizado")
        self.assertEqual(
            self.filas(
                f"select aeropuerto, capacidad from public.operador "
                f"where sub = '{OPERADOR_A}'::uuid;"
            ),
            ["LIM|9"],
        )
        self.assertEqual(
            self.escalar("select count(*) from public.operador;"), "1"
        )

    def test_retirar_no_borra_y_nunca_inserta(self):
        self.assertEqual(self.registrar(OPERADOR_A, "SCL"), "creado")
        self.assertEqual(
            self.escalar(
                "select public.registrar_operador("
                f"'{OPERADOR_A}'::uuid, null, false);"
            ),
            "desactivado",
        )
        self.assertEqual(
            self.filas("select activo, aeropuerto from public.operador;"),
            ["f|SCL"],
        )
        self.assertEqual(
            self.escalar(
                "select public.registrar_operador("
                f"'{OPERADOR_A}'::uuid, null, false);"
            ),
            "sin_cambios",
        )
        # Un pasajero no registrado no se inserta por la vía de retirar.
        self.assertEqual(
            self.escalar(
                "select public.registrar_operador("
                f"'{PASAJERO}'::uuid, null, false);"
            ),
            "sin_cambios",
        )
        self.assertEqual(
            self.escalar("select count(*) from public.operador;"), "1"
        )
        # Reactivar vuelve a dejarlo disponible.
        self.assertEqual(self.registrar(OPERADOR_A, "SCL"), "actualizado")
        self.assertEqual(self.filas("select activo from public.operador;"), ["t"])

    def test_un_operador_activo_exige_aeropuerto_del_catalogo(self):
        error = self.rechazo(
            "select public.registrar_operador("
            f"'{OPERADOR_A}'::uuid, 'EZE', true);"
        )
        self.assertEqual(sqlstate(error), SQLSTATE_ARGUMENTO)
        error = self.rechazo(
            "select public.registrar_operador("
            f"'{OPERADOR_A}'::uuid, null, true);"
        )
        self.assertEqual(sqlstate(error), SQLSTATE_ARGUMENTO)
        self.assertEqual(self.escalar("select count(*) from public.operador;"), "0")

    def test_rls_activa_sin_politicas_y_sin_privilegios_para_el_api(self):
        self.assertEqual(
            self.escalar(
                "select relrowsecurity::text from pg_class "
                "where oid = 'public.operador'::regclass;"
            ),
            "true",
        )
        self.assertEqual(
            self.escalar("select count(*) from pg_policies where tablename = 'operador';"),
            "0",
        )
        for rol in ("api_app", "anon", "authenticated"):
            with self.subTest(rol=rol):
                self.assertEqual(
                    self.escalar(
                        "select has_table_privilege("
                        f"'{rol}', 'public.operador', 'SELECT')::text;"
                    ),
                    "false",
                )
        # El rol confiable conserva lo que el proyecto le concede por defecto:
        # las funciones `security definer` no necesitan privilegio de tabla.
        self.assertEqual(
            self.escalar(
                "select has_table_privilege("
                "'service_role', 'public.operador', 'SELECT')::text;"
            ),
            "true",
        )
        error = self.rechazo("select count(*) from public.operador;", usuario="api_login")
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)

        # Tampoco por la puerta de las funciones: el API no registra ni despacha.
        for firma in (
            "public.registrar_operador(uuid, text, boolean)",
            "public.asignar_alertas(integer)",
            "public.activar_cron_asignacion()",
        ):
            with self.subTest(firma=firma):
                self.assertEqual(
                    self.escalar(
                        f"select has_function_privilege('api_app', '{firma}', 'EXECUTE')::text;"
                    ),
                    "false",
                )
                self.assertEqual(
                    self.escalar(
                        f"select has_function_privilege('anon', '{firma}', 'EXECUTE')::text;"
                    ),
                    "false",
                )
                self.assertEqual(
                    self.escalar(
                        "select has_function_privilege("
                        f"'service_role', '{firma}', 'EXECUTE')::text;"
                    ),
                    "true",
                )

    def test_el_registro_exige_identidad_confiable(self):
        self.psql_ok(
            "grant execute on function public.registrar_operador(uuid, text, boolean) "
            "to api_login;"
        )
        error = self.rechazo(
            "select public.registrar_operador("
            f"'{OPERADOR_A}'::uuid, 'SCL', true);",
            usuario="api_login",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(self.escalar("select count(*) from public.operador;"), "0")


# ---------------------------------------------------------------------------
# Despacho automático
# ---------------------------------------------------------------------------
class PruebasDespacho(AsignacionBase):
    def test_reparte_la_cola_con_el_tope_de_cada_operador(self):
        self.registrar(OPERADOR_A, "SCL")
        self.registrar(OPERADOR_B, "SCL")
        self.capacidad(OPERADOR_A, 3)
        self.capacidad(OPERADOR_B, 2)
        cola_scl = len(self.cola("SCL"))

        resultado = self.despachar()

        self.assertEqual(resultado["assigned"], 5)
        self.assertEqual(self.por_operador(OPERADOR_A), 3)
        self.assertEqual(self.por_operador(OPERADOR_B), 2)
        self.assertEqual(resultado["skipped_by_capacity"], cola_scl - 5)
        self.assertEqual(resultado["unassigned"], self.pendientes())
        self.assertLessEqual(resultado["unassigned"], 30)

    def test_el_parametro_sustituye_la_capacidad_pactada(self):
        self.registrar(OPERADOR_A, "SCL")
        self.registrar(OPERADOR_B, "SCL")
        self.capacidad(OPERADOR_A, 20)
        self.capacidad(OPERADOR_B, 20)

        resultado = self.despachar(1)

        self.assertEqual(resultado["assigned"], 2)
        self.assertEqual(self.por_operador(OPERADOR_A), 1)
        self.assertEqual(self.por_operador(OPERADOR_B), 1)

    def test_prioriza_alta_aunque_sea_la_mas_reciente(self):
        # La semilla tiene SCL solo MEDIA y LIM solo ALTA: para probar que la
        # prioridad manda sobre la antigüedad se marca como ALTA la alerta más
        # reciente de SCL (cambiar `prioridad` no toca los campos copiados del
        # caso ni la FK compuesta). Con tope 1, el despacho debe elegir esa.
        reciente = self.filas(
            "select alerta_id from public.alerta where aeropuerto = 'SCL' "
            "order by fecha_alerta_utc desc, alerta_id desc limit 1;"
        )[0]
        self.psql_ok(
            f"update public.alerta set prioridad = 'ALTA' where alerta_id = '{reciente}';"
        )
        self.registrar(OPERADOR_A, "SCL")

        self.despachar(1)

        self.assertEqual(set(self.asignadas("SCL")), {reciente})

    def test_ordena_la_cola_por_prioridad_fecha_y_alerta(self):
        self.registrar(OPERADOR_A, "LIM")
        cola = self.cola("LIM")

        self.despachar(4)

        self.assertEqual(set(self.asignadas("LIM")), set(cola[:4]))
        prioridades = self.filas(
            "select prioridad from public.alerta "
            "where aeropuerto = 'LIM' and asignada_a is not null "
            "order by (prioridad = 'ALTA') desc, fecha_alerta_utc, alerta_id;"
        )
        rangos = [0 if prioridad == "ALTA" else 1 for prioridad in prioridades]
        self.assertEqual(rangos, sorted(rangos))
        self.assertIn("ALTA", prioridades)

    def test_es_determinista_para_la_misma_entrada(self):
        self.registrar(OPERADOR_A, "SCL")
        self.registrar(OPERADOR_B, "SCL")
        self.registrar(OPERADOR_C, "LIM")

        primera = self.despachar()
        mapa_primera = self.asignadas()
        self.assertEqual(primera["assigned"], 15)

        self.psql_ok("update public.alerta set asignada_a = null, asignada_en = null;")
        segunda = self.despachar()

        self.assertEqual(segunda, primera)
        self.assertEqual(self.asignadas(), mapa_primera)

    def test_nunca_cruza_aeropuertos(self):
        self.registrar(OPERADOR_A, "SCL")

        self.despachar(5)

        self.assertEqual(self.asignadas("LIM"), {})
        self.assertEqual(self.por_operador(OPERADOR_A), len(self.asignadas("SCL")))
        self.assertEqual(len(self.asignadas("SCL")), 5)

    def test_sin_operadores_la_cola_queda_libre(self):
        pendientes_antes = self.pendientes()

        resultado = self.despachar()

        self.assertEqual(resultado["assigned"], 0)
        self.assertEqual(resultado["skipped_by_capacity"], 0)
        self.assertEqual(resultado["unassigned"], pendientes_antes)
        self.assertEqual(self.asignadas(), {})

    def test_solo_cuentan_los_operadores_activos(self):
        self.registrar(OPERADOR_A, "SCL")
        self.psql_ok(
            f"update public.operador set activo = false where sub = '{OPERADOR_A}'::uuid;"
        )

        resultado = self.despachar()

        self.assertEqual(resultado["assigned"], 0)
        self.assertEqual(self.asignadas(), {})

    def test_no_reasigna_lo_ya_asignado(self):
        self.registrar(OPERADOR_A, "SCL")
        self.registrar(OPERADOR_B, "SCL")
        self.despachar(2)
        mapa = self.asignadas()

        segunda = self.despachar(2)

        self.assertEqual(segunda["assigned"], 0)
        self.assertEqual(self.asignadas(), mapa)

    def test_libera_cupo_cuando_la_alerta_sale_de_pendiente(self):
        self.registrar(OPERADOR_A, "SCL")
        self.despachar(1)
        self.assertEqual(self.por_operador(OPERADOR_A), 1)
        self.assertEqual(len(self.asignadas("SCL")), 1)

        # La decisión humana (011) mueve la alerta fuera de PENDIENTE_REVISION;
        # aquí basta el cambio de estado para verificar que el cupo se libera.
        self.psql_ok(
            "update public.alerta set estado_alerta = 'CONFIRMADA' "
            f"where asignada_a = '{OPERADOR_A}'::uuid;"
        )
        self.assertEqual(self.por_operador(OPERADOR_A), 0)

        resultado = self.despachar(1)

        self.assertEqual(resultado["assigned"], 1)
        self.assertEqual(self.por_operador(OPERADOR_A), 1)
        self.assertEqual(len(self.asignadas("SCL")), 2)

    def test_un_tope_agotado_informa_las_omitidas(self):
        self.registrar(OPERADOR_A, "SCL")
        cola_scl = len(self.cola("SCL"))
        pendientes_antes = self.pendientes()

        resultado = self.despachar(2)

        self.assertEqual(resultado["assigned"], 2)
        self.assertEqual(resultado["skipped_by_capacity"], cola_scl - 2)
        self.assertEqual(resultado["unassigned"], pendientes_antes - 2)

    def test_el_tope_fuera_de_rango_se_rechaza(self):
        self.registrar(OPERADOR_A, "SCL")
        for valor in (0, 21, -1):
            with self.subTest(tope=valor):
                error = self.rechazo(f"select public.asignar_alertas({valor});")
                self.assertEqual(sqlstate(error), SQLSTATE_ARGUMENTO)
        self.assertEqual(self.asignadas(), {})

    def test_el_despacho_exige_identidad_confiable(self):
        self.registrar(OPERADOR_A, "SCL")
        self.psql_ok(
            "grant execute on function public.asignar_alertas(integer) to api_login;"
        )
        error = self.rechazo("select public.asignar_alertas();", usuario="api_login")
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(self.asignadas(), {})


# ---------------------------------------------------------------------------
# Lectura por rol
# ---------------------------------------------------------------------------
class PruebasPolitica(AsignacionBase):
    def _repartir(self) -> tuple[dict[str, str], int, int]:
        self.registrar(OPERADOR_A, "SCL")
        self.registrar(OPERADOR_B, "SCL")
        self.despachar(2)
        mapa = self.asignadas()
        mias_a = {alerta for alerta, sub in mapa.items() if sub == OPERADOR_A}
        mias_b = {alerta for alerta, sub in mapa.items() if sub == OPERADOR_B}
        self.assertEqual(len(mias_a), 2)
        self.assertEqual(len(mias_b), 2)
        return mapa, len(mias_a), len(mias_b)

    def test_el_operador_ve_su_cola_libre_y_solo_lo_suyo(self):
        _mapa, mias_a, _ = self._repartir()
        libres = int(self.escalar(
            "select count(*) from public.alerta "
            "where aeropuerto = 'SCL' and asignada_a is null;"
        ))
        self.assertEqual(
            self.visibles_contar(claims(OPERADOR_A, "operador", "SCL")),
            libres + mias_a,
        )
        self.assertEqual(
            self.visibles_contar(claims(OPERADOR_B, "operador", "SCL")),
            libres + 2,
        )
        # El índice de la cola no cambia la visibilidad de otro aeropuerto.
        self.assertEqual(
            self.visibles_contar(claims(OPERADOR_C, "operador", "LIM")),
            int(self.escalar(
                "select count(*) from public.alerta "
                "where aeropuerto = 'LIM' and asignada_a is null;"
            )),
        )

    def test_el_operador_no_ve_lo_asignado_a_un_companero(self):
        mapa, _, _ = self._repartir()
        ajeno = sorted(alerta for alerta, sub in mapa.items() if sub == OPERADOR_B)[0]
        lineas = self.visibles(
            claims(OPERADOR_A, "operador", "SCL"),
            f"select count(*) from public.alerta where alerta_id = '{ajeno}';",
        )
        self.assertEqual(lineas[0], "0")
        propio = sorted(alerta for alerta, sub in mapa.items() if sub == OPERADOR_A)[0]
        lineas = self.visibles(
            claims(OPERADOR_A, "operador", "SCL"),
            f"select count(*) from public.alerta where alerta_id = '{propio}';",
        )
        self.assertEqual(lineas[0], "1")

    def test_el_presentador_sigue_viendo_todo(self):
        self._repartir()
        total = int(self.escalar("select count(*) from public.alerta;"))
        self.assertEqual(
            self.visibles_contar(claims(PRESENTADOR, "presentador")), total
        )

    def test_el_pasajero_sigue_sin_ver_ninguna(self):
        self._repartir()
        self.assertEqual(self.visibles_contar(claims(PASAJERO, "pasajero")), 0)

    def test_sin_claims_falla_cerrado(self):
        self._repartir()
        self.assertEqual(self.visibles_contar(None), 0)

    def test_el_corte_sigue_recortando_la_ventana(self):
        self._repartir()
        self.assertEqual(
            self.visibles_contar(claims(OPERADOR_A, "operador", "SCL"),
                                 corte=CORTE_ANTES),
            0,
        )

    def test_el_api_no_lee_las_columnas_internas(self):
        self.registrar(OPERADOR_A, "SCL")
        for sentencia in (
            "select asignada_a from public.alerta limit 1;",
            "select asignada_en from public.alerta limit 1;",
        ):
            with self.subTest(sentencia=sentencia):
                error = self.rechazo_como_api(
                    claims(OPERADOR_A, "operador", "SCL"), sentencia
                )
                self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)

    def test_la_politica_de_lectura_sigue_siendo_una_sola(self):
        politicas = self.filas(
            "select policyname from pg_policies "
            "where schemaname = 'public' and tablename = 'alerta';"
        )
        self.assertEqual(politicas, ["alerta_lectura_por_rol"])


# ---------------------------------------------------------------------------
# Agenda: el segundo trabajo de pg_cron
# ---------------------------------------------------------------------------
class PruebasAgenda(AsignacionBase):
    def tearDown(self) -> None:
        self.limpiar_agenda()
        self.pg.psql(f"delete from public.simulacion where simulacion_id = '{SIM}';")

    def trabajo(self, nombre: str = TRABAJO) -> dict:
        filas = self.filas(
            "select jobname, schedule, command, username, database, active::text "
            f"from cron.job where jobname = '{nombre}';"
        )
        self.assertEqual(len(filas), 1, f"se esperaba un solo {nombre}: {filas}")
        nombre, agenda, comando, usuario, base, activo = filas[0].split("|", 5)
        return {
            "jobname": nombre,
            "agenda": agenda,
            "comando": comando,
            "usuario": usuario,
            "base": base,
            "activo": activo,
        }

    def simular_reloj(self) -> None:
        self.psql_ok(SQL_SIMULACION)

    def test_la_migracion_no_agenda_nada_por_si_sola(self):
        # La migración se aplicó en `setUpModule` sin agendar nada: la agenda
        # solo existe después de la activación explícita.
        self.assertEqual(self.trabajos(), [])
        self.psql_ok("select public.activar_cron_asignacion();")
        self.assertEqual(self.trabajos(), [TRABAJO])

    def test_el_trabajo_queda_con_nombre_agenda_y_comando(self):
        self.psql_ok("select public.activar_cron_asignacion();")
        trabajo = self.trabajo()

        self.assertEqual(trabajo["jobname"], TRABAJO)
        self.assertEqual(trabajo["agenda"], AGENDA)
        self.assertEqual(trabajo["comando"], COMANDO)
        self.assertEqual(trabajo["base"], BASE)
        self.assertEqual(trabajo["activo"], "true")
        self.assertNotIn(
            trabajo["usuario"], {"api_app", "authenticator", "anon", "authenticated"}
        )
        self.assertEqual(
            self.escalar(
                f"select public.cron_identidad_confiable('{trabajo['usuario']}')::text;"
            ),
            "true",
        )
        # El desfase respecto del generador es lo que documenta el orden real.
        self.assertNotEqual(trabajo["agenda"], AGENDA_GENERADOR)

    def test_repetir_la_activacion_no_duplica_el_trabajo(self):
        primera = json.loads(self.psql_ok("select public.activar_cron_asignacion()::text;"))
        segunda = json.loads(self.psql_ok("select public.activar_cron_asignacion()::text;"))

        self.assertEqual(self.trabajos(), [TRABAJO])
        self.assertEqual(primera["jobid"], segunda["jobid"])
        self.assertFalse(segunda["creado"])
        self.assertTrue(segunda["activo"])

    def test_convive_con_el_trabajo_del_generador(self):
        self.simular_reloj()
        generador = json.loads(self.psql_ok("select public.activar_cron_simulacion()::text;"))
        despacho = json.loads(self.psql_ok("select public.activar_cron_asignacion()::text;"))

        self.assertNotEqual(generador["trabajo"], despacho["trabajo"])
        self.assertNotEqual(generador["jobid"], despacho["jobid"])
        self.assertEqual(self.trabajos(), [TRABAJO, TRABAJO_GENERADOR])
        self.assertEqual(self.trabajo(TRABAJO_GENERADOR)["agenda"], AGENDA_GENERADOR)
        self.assertEqual(self.trabajo(TRABAJO)["agenda"], AGENDA)

        # Volver a activar los dos no agrega ni pisa ninguno.
        self.psql_ok("select public.activar_cron_simulacion();")
        self.psql_ok("select public.activar_cron_asignacion();")
        self.assertEqual(self.trabajos(), [TRABAJO, TRABAJO_GENERADOR])

    def test_el_comando_agendado_despacha_de_verdad(self):
        self.registrar(OPERADOR_A, "SCL")
        self.psql_ok("select public.activar_cron_asignacion();")
        comando = self.trabajo()["comando"]

        resultado = json.loads(self.psql_ok(comando + ";"))

        self.assertGreater(resultado["assigned"], 0)
        self.assertEqual(self.por_operador(OPERADOR_A), resultado["assigned"])
        self.assertEqual(len(self.asignadas("SCL")), resultado["assigned"])

    def test_el_login_del_api_no_activa_la_agenda(self):
        error = self.rechazo(
            "select public.activar_cron_asignacion();", usuario="api_login"
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(self.trabajos(), [])

        # Defensa en profundidad: con EXECUTE concedido, la guarda sigue cerrando.
        self.psql_ok(
            "grant execute on function public.activar_cron_asignacion() to api_login;"
        )
        error = self.rechazo(
            "select public.activar_cron_asignacion();", usuario="api_login"
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(self.trabajos(), [])


# ---------------------------------------------------------------------------
# Contrato de los archivos (siempre ejecutable, sin Docker)
# ---------------------------------------------------------------------------
class PruebasContrato(unittest.TestCase):
    def texto(self) -> str:
        self.assertTrue(RUTA_MIGRACION.is_file(), f"falta la migración {RUTA_MIGRACION}")
        return RUTA_MIGRACION.read_text(encoding="utf-8")

    def test_declara_la_tabla_el_registro_y_las_columnas_de_alerta(self):
        texto = " ".join(self.texto().split())
        self.assertRegex(texto, r"create table public\.operador")
        for patron in (
            r"sub uuid not null",
            r"aeropuerto text not null",
            r"activo boolean not null default true",
            r"capacidad integer not null default 5",
            r"creado_en timestamptz not null default now\(\)",
            r"check \(aeropuerto in \('SCL', 'LIM'\)\)",
            r"check \(capacidad between 1 and 20\)",
            r"alter table public\.operador enable row level security",
            r"add column asignada_a uuid",
            r"add column asignada_en timestamptz",
            r"create index alerta_asignacion_cola_idx",
        ):
            with self.subTest(patron=patron):
                self.assertRegex(texto, patron)
        self.assertNotIn("on public.operador to api_app", texto)

    def test_amplia_la_politica_de_lectura_sin_duplicarla(self):
        texto = " ".join(self.texto().split())
        self.assertIn("drop policy alerta_lectura_por_rol on public.alerta", texto)
        self.assertEqual(texto.count("create policy alerta_lectura_por_rol"), 1)
        self.assertIn("asignada_a is null", texto)
        self.assertIn("asignada_a = seguridad.uid()", texto)
        self.assertIn("seguridad.rol() = 'presentador'", texto)

    def test_declara_el_despacho_con_guarda_y_contrato(self):
        texto = " ".join(self.texto().split())
        self.assertRegex(
            texto,
            r"create function public\.asignar_alertas\("
            r"p_maximo_por_operador integer default null\)",
        )
        self.assertRegex(texto, r"returns jsonb language plpgsql security definer")
        self.assertIn("set search_path = pg_catalog, public", texto)
        self.assertIn("public.sesion_confiable()", texto)
        self.assertIn("pg_advisory_xact_lock", texto)
        for clave in ("'assigned'", "'skipped_by_capacity'", "'unassigned'"):
            with self.subTest(clave=clave):
                self.assertIn(clave, texto)
        # Orden pactado de la cola y del turno.
        self.assertIn("(a.prioridad = 'ALTA') desc", texto)
        self.assertIn("a.fecha_alerta_utc", texto)
        self.assertIn("hashtext(o.sub::text)", texto)
        # Solo escribe el reparto: ni inserta alertas ni mueve el reloj.
        self.assertNotIn("insert into public.alerta", texto)
        self.assertNotIn("avanzar_simulacion", texto)

    def test_agenda_el_segundo_trabajo_sin_redefinir_el_primero(self):
        texto = " ".join(self.texto().split())
        self.assertIn(f"'{TRABAJO}'", texto)
        self.assertIn(f"'{AGENDA}'", texto)
        self.assertIn(COMANDO, texto)
        self.assertEqual(texto.count("cron.schedule("), 1)
        self.assertIn("public.cron_identidad_confiable", texto)
        self.assertIn(SQLSTATE_SIN_CRON, texto)
        self.assertIn(SQLSTATE_INTEGRIDAD, texto)
        for redefinicion in (
            "create or replace function public.activar_cron_simulacion",
            "create function public.activar_cron_simulacion",
            "create or replace function public.avanzar_simulacion",
        ):
            with self.subTest(redefinicion=redefinicion):
                self.assertNotIn(redefinicion, texto)

    def test_documenta_el_registro_el_despacho_y_el_orden_de_las_agendas(self):
        self.assertTrue(RUTA_DOC.is_file(), f"falta la documentación {RUTA_DOC}")
        doc = " ".join(RUTA_DOC.read_text(encoding="utf-8").split())
        for fragmento in (
            "public.operador",
            "public.registrar_operador",
            "public.asignar_alertas",
            "TITULAR_DSN",
            TRABAJO,
            TRABAJO_GENERADOR,
            AGENDA,
            "desfas",
            "skipped_by_capacity",
        ):
            with self.subTest(fragmento=fragmento):
                self.assertIn(fragmento, doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
