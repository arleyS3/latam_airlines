#!/usr/bin/env python3
"""Pruebas de comportamiento del almacenamiento del puntaje de riesgo (T16 · S7-S8).

Cubren la rebanada **solo de esquema local** de ``AGENT.md`` §6.1 (variante
``riesgo``), §7.1 (tabla ``public.puntaje_riesgo``: único
``(equipaje_id, vuelo_id)``; ``disponible_desde``; ``modelo``) y §8 (RLS, rol
``api_app`` sin ``service_role`` y mínimo privilegio):

- ``public.puntaje_riesgo`` existe con **único compuesto** ``(equipaje_id,
  vuelo_id)`` y **FK compuesta** exacta a ``equipaje (equipaje_id, vuelo_id)``,
  sin cascada: un par que no existe en ``equipaje`` no entra.
- Margen y umbral son finitos: ``NaN``, ``Infinity`` y ``-Infinity`` se
  rechazan (23514) sin dejar filas.
- Cada registro declara modelo, versión, procedencia y partición de **prueba**
  (held-out); el catálogo y el formato se validan en la base.
- ``corte_utc`` es obligatorio y la disponibilidad registrada no puede ser
  anterior a ese corte: la evidencia de disponibilidad es
  ``disponible_desde >= corte_utc``.
- ``disponible_desde`` la fija la base en el instante real del registro
  (``clock_timestamp()`` al insertar, no ``now()``, que es el inicio de la
  transacción): una escritura no puede declarar disponibilidad histórica
  retroactiva. Es una **cota inferior** de publicación: la fila no es visible
  hasta el COMMIT, así que el lector futuro deberá exigir evidencia de
  publicación (commit) independiente, en o después de ese instante. La fila es
  **append-only** (UPDATE/DELETE rechazados) y la escritura confiable es el
  lote offline con ``service_role`` (solo ``INSERT`` y ``SELECT``); ``api_app``,
  ``anon``, ``authenticated`` y ``PUBLIC`` no tienen privilegios.
- La tabla **nace vacía**: la migración no carga puntajes medidos ni
  disponibilidad histórica artificial, y no toca ``datasets/`` ni el modelo.
- Sin lector todavía: no se concede ningún acceso al API ni se crea vista o
  función de lectura. El lector posterior queda reservado a una unidad acotada
  y emparejada con la alerta (operador + aeropuerto + corte + fecha de alerta).

Los fixtures son **sintéticos** y viven solo en el Postgres desechable de la
prueba; no se lee ``datasets/derivados/`` ni se ejecuta inferencia.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/riesgo_db -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito.
"""

from __future__ import annotations

import re
import unittest

from pg_local import MIGRACION_RIESGO, MIGRACIONES_PREVIAS, PostgresLocal

# -- Contrato local del almacenamiento --------------------------------------

COLUMNAS = [
    "equipaje_id",
    "vuelo_id",
    "puntaje",
    "umbral",
    "modelo",
    "version_modelo",
    "procedencia",
    "particion",
    "corte_utc",
    "disponible_desde",
]

MODELO = "SVM-RBF-C0.1"
VERSION = "v1.0.0"
PROCEDENCIA = "LOTE_OFFLINE"
PARTICION = "prueba"

#: Fixtures sintéticos: un vuelo y un equipaje por par, ninguno del piloto.
BAG_A, BAG_B = "BAG-900001", "BAG-900002"
VUE_A, VUE_B = "VUE-9001", "VUE-9002"

SQLSTATE_CHECK = "23514"
SQLSTATE_NOT_NULL = "23502"
SQLSTATE_UNICA = "23505"
SQLSTATE_FK = "23503"
SQLSTATE_PERMISO = "42501"

#: Políticas de 002 y 003 que no deben cambiar (PRESERVE).
POLITICAS_EXISTENTES = {
    ("caso_busqueda", "caso_busqueda_lectura_por_rol"),
    ("conexion", "conexion_lectura_por_rol"),
    ("equipaje", "equipaje_lectura_por_rol"),
    ("evento_escaneo", "evento_lectura_por_rol"),
    ("incidencia", "incidencia_lectura_por_rol"),
    ("nodo", "nodo_lectura_por_rol"),
    ("vuelo", "vuelo_lectura_por_rol"),
    ("alerta", "alerta_lectura_por_rol"),
}


# -- Builders de SQL --------------------------------------------------------


def _fixtures_sql() -> str:
    """Dos vuelos y dos equipajes sintéticos para ejercitar la FK compuesta."""
    return """
    begin;
    insert into public.vuelo (
        vuelo_id, fecha_operacion, origen, destino,
        salida_programada_utc, salida_real_utc,
        llegada_programada_utc, llegada_real_utc,
        retraso_salida_min, retraso_llegada_min, cantidad_equipajes)
    values
        ('VUE-9001', '2026-07-01', 'SCL', 'LIM',
         '2026-07-01T10:00:00Z', '2026-07-01T10:05:00Z',
         '2026-07-01T15:00:00Z', '2026-07-01T15:05:00Z', 0, 5, 1),
        ('VUE-9002', '2026-07-02', 'LIM', 'SCL',
         '2026-07-02T10:00:00Z', '2026-07-02T10:00:00Z',
         '2026-07-02T15:00:00Z', '2026-07-02T15:00:00Z', 0, 0, 1);
    insert into public.equipaje (
        equipaje_id, vuelo_id, pasajero_id, fecha_checkin_utc,
        anticipacion_checkin_min, peso_kg, tipo_equipaje)
    values
        ('BAG-900001', 'VUE-9001', null, '2026-07-01T07:00:00Z', 120, 18.50, 'BODEGA'),
        ('BAG-900002', 'VUE-9002', null, '2026-07-02T07:00:00Z', 120, 20.00, 'CABINA');
    commit;
    """


def insertar_puntaje(
    *,
    equipaje_id: str = BAG_A,
    vuelo_id: str = VUE_A,
    puntaje: str = "0.75",
    umbral: str = "0.50",
    modelo: str = MODELO,
    version_modelo: str = VERSION,
    procedencia: str = PROCEDENCIA,
    particion: str = PARTICION,
    corte_utc: str | None = "now() - interval '10 minutes'",
    disponible_desde: str | None = None,
) -> str:
    """``INSERT`` del lote offline; ``disponible_desde`` solo si se declara."""
    columnas = [
        "equipaje_id", "vuelo_id", "puntaje", "umbral",
        "modelo", "version_modelo", "procedencia", "particion",
    ]
    valores = [
        "'" + equipaje_id + "'", "'" + vuelo_id + "'", puntaje, umbral,
        "'" + modelo + "'", "'" + version_modelo + "'",
        "'" + procedencia + "'", "'" + particion + "'",
    ]
    if corte_utc is not None:
        columnas.append("corte_utc")
        valores.append(corte_utc)
    if disponible_desde is not None:
        columnas.append("disponible_desde")
        valores.append(disponible_desde)
    return (
        f"insert into public.puntaje_riesgo ({', '.join(columnas)}) "
        f"values ({', '.join(valores)});"
    )


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


class RiesgoBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable creado en ``setUpModule``."""

    pg: PostgresLocal

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    # -- consultas como propietario (migraciones) --------------------------
    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def filas(self, sql: str) -> list[str]:
        return self.pg.filas(sql)

    def par(self, sql: str) -> list[tuple[str, ...]]:
        return [tuple(linea.split("|")) for linea in self.filas(sql)]

    def mapa(self, sql: str) -> dict[str, str]:
        return {nombre: definicion for nombre, definicion in self.par(sql)}

    # -- sentencias del lote offline (service_role) ------------------------
    def exito(self, *sentencias: str, rol: str = "service_role") -> list[str]:
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            "begin;",
            f"set local role {rol};",
            *sentencias,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertEqual(resultado.codigo, 0, resultado.error)
        return [linea for linea in resultado.salida.splitlines() if linea != ""]

    def intentar(
        self,
        *sentencias: str,
        rol: str = "service_role",
        despues: tuple[str, ...] = ("select count(*) from public.puntaje_riesgo;",),
    ) -> tuple[str, list[str]]:
        """Intenta sentencias que deben fallar y comprueba que no dejan rastro."""
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            f"set local role {rol};",
            "savepoint antes_de_la_sentencia;",
            *sentencias,
            "rollback to savepoint antes_de_la_sentencia;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        return resultado.error, [l for l in resultado.salida.splitlines() if l != ""]


# -- Inventario del esquema ------------------------------------------------


class PruebasInventario(RiesgoBase):
    def test_la_tabla_existe_con_las_columnas_del_contrato(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
            "order by ordinal_position"
        )
        self.assertEqual(columnas, COLUMNAS)

    def test_clave_unica_compuesta_del_par_equipaje_vuelo(self):
        definicion = self.escalar(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.puntaje_riesgo'::regclass "
            "and conname = 'puntaje_riesgo_pk'"
        )
        self.assertEqual(definicion, "PRIMARY KEY (equipaje_id, vuelo_id)")

    def test_fk_compuesta_exacta_a_equipaje(self):
        definicion = self.escalar(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.puntaje_riesgo'::regclass "
            "and conname = 'puntaje_riesgo_equipaje_vuelo_fk'"
        )
        self.assertIn(
            "FOREIGN KEY (equipaje_id, vuelo_id) "
            "REFERENCES equipaje(equipaje_id, vuelo_id)",
            definicion,
        )
        self.assertEqual(
            self.escalar(
                "select array_length(conkey, 1)::text || '|' || confupdtype::text "
                "|| '|' || confdeltype::text from pg_constraint "
                "where conrelid = 'public.puntaje_riesgo'::regclass "
                "and conname = 'puntaje_riesgo_equipaje_vuelo_fk'"
            ),
            "2|a|a",
        )

    def test_margen_y_umbral_tienen_check_de_finitud(self):
        checks = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.puntaje_riesgo'::regclass and contype = 'c'"
        )
        for columna, sufijo in (("puntaje", "margen"), ("umbral", "umbral")):
            definicion = checks[f"puntaje_riesgo_{sufijo}_finito"]
            for marca in ("NaN", "Infinity", "-Infinity"):
                self.assertIn(marca, definicion, f"{columna}: {marca}")

    def test_exige_corte_y_disponibilidad_evidenciada(self):
        checks = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.puntaje_riesgo'::regclass and contype = 'c'"
        )
        self.assertIn(
            "disponible_desde >= corte_utc",
            checks["puntaje_riesgo_disponibilidad_evidenciada"],
        )
        self.assertIn("-infinity", checks["puntaje_riesgo_corte_finito"].lower())
        self.assertEqual(
            self.escalar(
                "select is_nullable from information_schema.columns "
                "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
                "and column_name = 'corte_utc'"
            ),
            "NO",
        )

    def test_declara_modelo_version_procedencia_y_particion_de_prueba(self):
        checks = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.puntaje_riesgo'::regclass and contype = 'c'"
        )
        self.assertIn(MODELO, checks["puntaje_riesgo_modelo_catalogo"])
        self.assertIn("~", checks["puntaje_riesgo_version_formato"])
        self.assertIn(PROCEDENCIA, checks["puntaje_riesgo_procedencia_catalogo"])
        self.assertIn("particion = 'prueba'", checks["puntaje_riesgo_particion_prueba"])
        self.assertEqual(
            set(checks),
            {
                "puntaje_riesgo_margen_finito",
                "puntaje_riesgo_umbral_finito",
                "puntaje_riesgo_corte_finito",
                "puntaje_riesgo_modelo_catalogo",
                "puntaje_riesgo_version_formato",
                "puntaje_riesgo_procedencia_catalogo",
                "puntaje_riesgo_particion_prueba",
                "puntaje_riesgo_disponibilidad_evidenciada",
            },
        )

    def test_rls_activa_sin_politicas_y_sin_forzar(self):
        self.assertEqual(
            self.escalar(
                "select relrowsecurity::text || '|' || relforcerowsecurity::text "
                "from pg_class where oid = 'public.puntaje_riesgo'::regclass"
            ),
            "true|false",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies "
                "where schemaname = 'public' and tablename = 'puntaje_riesgo'"
            ),
            "0",
        )

    def test_registra_la_disponibilidad_y_es_append_only(self):
        disparadores = self.mapa(
            "select tgname, pg_get_triggerdef(oid) from pg_trigger "
            "where tgrelid = 'public.puntaje_riesgo'::regclass and not tgisinternal"
        )
        self.assertEqual(
            set(disparadores),
            {"puntaje_riesgo_disponibilidad_registrada", "puntaje_riesgo_append_only"},
        )
        self.assertIn(
            "BEFORE INSERT",
            disparadores["puntaje_riesgo_disponibilidad_registrada"],
        )
        self.assertIn(
            "registrar_disponibilidad_puntaje()",
            disparadores["puntaje_riesgo_disponibilidad_registrada"],
        )
        self.assertIn(
            "BEFORE", disparadores["puntaje_riesgo_append_only"]
        )
        self.assertIn("UPDATE", disparadores["puntaje_riesgo_append_only"])
        self.assertIn("DELETE", disparadores["puntaje_riesgo_append_only"])
        self.assertIn("proteger_puntaje_riesgo()", disparadores["puntaje_riesgo_append_only"])

    def test_la_disponibilidad_no_tiene_default_de_columna(self):
        # El único origen de `disponible_desde` es el trigger BEFORE INSERT.
        # Un `default now()` sugeriría que es el instante de registro cuando en
        # realidad es el inicio de la transacción.
        self.assertEqual(
            self.escalar(
                "select coalesce(column_default, '<sin default>') "
                "from information_schema.columns "
                "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
                "and column_name = 'disponible_desde'"
            ),
            "<sin default>",
        )

    def test_la_tabla_nace_vacia_y_sin_datos_historicos(self):
        self.assertEqual(self.escalar("select count(*) from public.puntaje_riesgo"), "0")
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                "where disponible_desde < now()"
            ),
            "0",
        )


# -- Integridad y reglas de evidencia --------------------------------------


class PruebasIntegridad(RiesgoBase):
    def test_acepta_un_registro_completo_del_lote_offline(self):
        salidas = self.exito(
            insertar_puntaje(),
            "select equipaje_id || '|' || vuelo_id || '|' || modelo || '|' || "
            "version_modelo || '|' || procedencia || '|' || particion "
            "from public.puntaje_riesgo;",
        )
        self.assertEqual(salidas, [f"{BAG_A}|{VUE_A}|{MODELO}|{VERSION}|{PROCEDENCIA}|{PARTICION}"])

    def test_la_disponibilidad_es_el_instante_de_insercion_no_el_inicio_de_la_transaccion(self):
        """Una transacción controlada separa el inicio del INSERT real.

        Se capturan relojes del servidor y se ensancha la ventana con un
        ``pg_sleep`` acotado; la prueba no depende del sueño, sino de las
        comparaciones de orden entre ``now()`` (inicio de transacción),
        ``clock_timestamp()`` justo antes del INSERT y el valor almacenado.
        Con un ``default now()`` el valor sería igual al inicio y la prueba
        falla de forma determinista.
        """
        sql = "\n".join([
            "begin;",
            "select now() as inicio_transaccion \\gset",
            "select pg_sleep(0.05);",
            "select clock_timestamp() as antes_de_insertar \\gset",
            "set local role service_role;",
            insertar_puntaje(),
            "select (disponible_desde > :'inicio_transaccion'::timestamptz)::text "
            "|| '|' || (disponible_desde >= :'antes_de_insertar'::timestamptz)::text "
            "|| '|' || (disponible_desde >= corte_utc)::text "
            "from public.puntaje_riesgo;",
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual(
            [l for l in resultado.salida.splitlines() if l],
            ["true|true|true"],
        )

    def test_ignora_la_disponibilidad_retroactiva_del_escritor(self):
        sql = "\n".join([
            "begin;",
            "select clock_timestamp() as antes_de_insertar \\gset",
            "set local role service_role;",
            insertar_puntaje(
                corte_utc="timestamptz '2020-01-01T00:00:00Z'",
                disponible_desde="timestamptz '2020-01-01T00:00:00Z'",
            ),
            "select (disponible_desde >= :'antes_de_insertar'::timestamptz)::text "
            "|| '|' || (disponible_desde > timestamptz '2020-01-01T00:00:00Z')::text "
            "|| '|' || (disponible_desde >= corte_utc)::text "
            "from public.puntaje_riesgo;",
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual(
            [l for l in resultado.salida.splitlines() if l],
            ["true|true|true"],
        )

    def test_ignora_una_disponibilidad_futura_del_escritor(self):
        # La base fija el instante real; tampoco acepta una publicación futura
        # declarada por el cliente.
        sql = "\n".join([
            "begin;",
            "set local role service_role;",
            insertar_puntaje(disponible_desde="now() + interval '1 day'"),
            "select clock_timestamp() as despues_de_insertar \\gset",
            "select (disponible_desde <= :'despues_de_insertar'::timestamptz)::text "
            "|| '|' || (disponible_desde < now() + interval '1 day')::text "
            "from public.puntaje_riesgo;",
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual(
            [l for l in resultado.salida.splitlines() if l],
            ["true|true"],
        )

    def test_rechaza_corte_futuro_porque_la_disponibilidad_no_lo_alcanza(self):
        error, salidas = self.intentar(
            insertar_puntaje(corte_utc="now() + interval '1 hour'")
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["0"])

    def test_rechaza_corte_ausente(self):
        error, salidas = self.intentar(insertar_puntaje(corte_utc=None))
        self.assertEqual(sqlstate(error), SQLSTATE_NOT_NULL)
        self.assertEqual(salidas, ["0"])

    def test_rechaza_margen_y_umbral_no_finitos(self):
        for columna in ("puntaje", "umbral"):
            for valor in ("'NaN'::double precision", "'Infinity'::double precision",
                          "'-Infinity'::double precision"):
                error, salidas = self.intentar(insertar_puntaje(**{columna: valor}))
                self.assertEqual(sqlstate(error), SQLSTATE_CHECK, f"{columna}={valor}")
                self.assertEqual(salidas, ["0"], f"{columna}={valor}")

    def test_acepta_margen_igual_o_menor_al_umbral(self):
        salidas = self.exito(
            insertar_puntaje(puntaje="0.50", umbral="0.50"),
            "select puntaje::text || '|' || umbral::text from public.puntaje_riesgo;",
        )
        self.assertEqual(salidas, ["0.5|0.5"])
        salidas = self.exito(
            insertar_puntaje(puntaje="-0.25", umbral="0.50"),
            "select count(*) from public.puntaje_riesgo;",
        )
        self.assertEqual(salidas, ["1"])

    def test_rechaza_modelo_version_procedencia_o_particion_invalidos(self):
        casos = {
            "modelo": "SVM-LINEAL-C1.0",
            "version_modelo": "",
            "procedencia": "ENTRENAMIENTO",
            "particion": "entrenamiento",
        }
        for campo, valor in casos.items():
            error, salidas = self.intentar(insertar_puntaje(**{campo: valor}))
            self.assertEqual(sqlstate(error), SQLSTATE_CHECK, campo)
            self.assertEqual(salidas, ["0"], campo)

    def test_rechaza_un_par_que_no_existe_en_equipaje(self):
        error, salidas = self.intentar(
            insertar_puntaje(equipaje_id="BAG-900009", vuelo_id=VUE_A)
        )
        self.assertEqual(sqlstate(error), SQLSTATE_FK)
        self.assertEqual(salidas, ["0"])

    def test_rechaza_un_vuelo_que_no_es_el_del_equipaje(self):
        error, salidas = self.intentar(
            insertar_puntaje(equipaje_id=BAG_A, vuelo_id=VUE_B)
        )
        self.assertEqual(sqlstate(error), SQLSTATE_FK)
        self.assertEqual(salidas, ["0"])

    def test_rechaza_un_segundo_puntaje_para_el_mismo_par(self):
        error, salidas = self.intentar(
            insertar_puntaje(),
            insertar_puntaje(puntaje="0.10"),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_UNICA)
        self.assertEqual(salidas, ["0"])

    def test_la_fila_es_inmutable_frente_a_update(self):
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            insertar_puntaje(),
            "savepoint antes_del_cambio;",
            "update public.puntaje_riesgo set puntaje = 0.10;",
            "rollback to savepoint antes_del_cambio;",
            "select (select count(*) from public.puntaje_riesgo)::text || '|' "
            "|| puntaje::text from public.puntaje_riesgo;",
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_CHECK)
        self.assertEqual(
            [l for l in resultado.salida.splitlines() if l],
            ["1|0.75"],
        )

    def test_la_fila_es_inmutable_frente_a_delete(self):
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            insertar_puntaje(),
            "savepoint antes_del_cambio;",
            "delete from public.puntaje_riesgo;",
            "rollback to savepoint antes_del_cambio;",
            "select count(*) from public.puntaje_riesgo;",
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_CHECK)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["1"])

    def test_no_borra_un_equipaje_con_puntaje(self):
        error, salidas = self.intentar(
            insertar_puntaje(),
            f"delete from public.equipaje where equipaje_id = '{BAG_A}';",
            rol="postgres",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_FK)
        self.assertEqual(salidas, ["0"])


# -- ACL explícita, RLS y ausencia del lector ------------------------------


class PruebasPrivilegios(RiesgoBase):
    def test_api_app_no_tiene_ningun_privilegio(self):
        for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE",
                           "REFERENCES", "TRIGGER"):
            self.assertEqual(
                self.escalar(
                    "select has_table_privilege('api_app', 'public.puntaje_riesgo', "
                    f"'{privilegio}')::text"
                ),
                "false",
                privilegio,
            )

    def test_api_app_no_lee_ninguna_columna(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
            "and has_column_privilege('api_app', 'public.puntaje_riesgo', "
            "column_name, 'SELECT')"
        )
        self.assertEqual(columnas, [])

    def test_ningun_rol_del_api_lee_el_puntaje_aunque_se_presente_como_operador(self):
        error, salidas = self.intentar(
            "do $claims$ begin perform set_config('request.jwt.claims', "
            "'{\"sub\":\"99999999-9999-4999-8999-999999999999\",\"app_metadata\":"
            "{\"rol\":\"operador\",\"aeropuerto\":\"SCL\"}}', true); end $claims$;",
            "select count(*) from public.puntaje_riesgo;",
            rol="api_app",
            despues=("select 'inalcanzable' where false;",),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(salidas, [])

    def test_anon_y_authenticated_sin_privilegios(self):
        for rol in ("anon", "authenticated"):
            for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE",
                               "REFERENCES", "TRIGGER"):
                self.assertEqual(
                    self.escalar(
                        f"select has_table_privilege('{rol}', 'public.puntaje_riesgo', "
                        f"'{privilegio}')::text"
                    ),
                    "false",
                    f"{rol} no debe tener {privilegio} en public.puntaje_riesgo",
                )

    def test_publico_sin_privilegios(self):
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_class c, aclexplode(coalesce(c.relacl, "
                "'{}'::aclitem[])) a where c.oid = 'public.puntaje_riesgo'::regclass "
                "and a.grantee = 0"
            ),
            "0",
        )

    def test_service_role_solo_inserta_y_lee(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', 'public.puntaje_riesgo', "
                "'SELECT')::text || '|' || has_table_privilege('service_role', "
                "'public.puntaje_riesgo', 'INSERT')::text || '|' || "
                "has_table_privilege('service_role', 'public.puntaje_riesgo', "
                "'UPDATE')::text || '|' || has_table_privilege('service_role', "
                "'public.puntaje_riesgo', 'DELETE')::text || '|' || "
                "has_table_privilege('service_role', 'public.puntaje_riesgo', "
                "'TRUNCATE')::text"
            ),
            "true|true|false|false|false",
        )

    def test_las_funciones_de_trigger_no_son_ejecutables_por_roles_no_confiables(self):
        for funcion in (
            "public.registrar_disponibilidad_puntaje()",
            "public.proteger_puntaje_riesgo()",
        ):
            for rol in ("anon", "authenticated", "api_app"):
                self.assertEqual(
                    self.escalar(
                        f"select has_function_privilege('{rol}', '{funcion}', "
                        "'EXECUTE')::text"
                    ),
                    "false",
                    f"{rol} no debe ejecutar {funcion}",
                )
            self.assertEqual(
                self.escalar(
                    "select count(*) from pg_proc p, aclexplode(coalesce(p.proacl, "
                    f"'{{}}'::aclitem[])) a where p.oid = '{funcion}'::regprocedure "
                    "and a.grantee = 0"
                ),
                "0",
                f"PUBLIC no debe ejecutar {funcion}",
            )

    def test_no_existe_lector_ni_vista_de_puntaje_todavia(self):
        self.assertEqual(
            self.escalar("select (to_regclass('public.puntaje_riesgo_visible') is null)::text"),
            "true",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
                "where n.nspname in ('public', 'seguridad') and p.prosecdef "
                "and (p.proname ilike '%puntaje%' or p.proname ilike '%riesgo%')"
            ),
            "0",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies where schemaname = 'public' "
                "and (coalesce(qual, '') ilike '%puntaje_riesgo%' "
                "or coalesce(with_check, '') ilike '%puntaje_riesgo%')"
            ),
            "0",
        )


# -- Conservación de lo anterior (001–003 y objetos ajenos) ----------------


class PruebasPreservacion(RiesgoBase):
    def test_las_politicas_de_002_y_003_siguen_intactas(self):
        politicas = self.filas(
            "select tablename || '|' || policyname from pg_policies "
            "where schemaname = 'public' order by tablename, policyname"
        )
        self.assertEqual(
            {tuple(linea.split("|")) for linea in politicas},
            POLITICAS_EXISTENTES,
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies where schemaname = 'public' "
                "and tablename in ('puntaje_riesgo', 'lote_importacion')"
            ),
            "0",
        )

    def test_los_privilegios_del_api_sobre_las_tablas_previas_no_cambian(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('api_app', 'public.caso_busqueda', "
                "'SELECT')::text || '|' || has_table_privilege('api_app', "
                "'public.caso_busqueda', 'INSERT')::text || '|' || "
                "has_column_privilege('api_app', 'public.equipaje', 'equipaje_id', "
                "'SELECT')::text || '|' || has_column_privilege('api_app', "
                "'public.equipaje', 'pasajero_id', 'SELECT')::text || '|' || "
                "(to_regclass('public.incidencia_visible') is not null)::text || "
                "'|' || has_schema_privilege('api_app', 'interno', 'USAGE')::text"
            ),
            "true|false|true|false|true|false",
        )

    def test_el_importador_conserva_su_escritura_en_las_tablas_previas(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', 'public.alerta', "
                "'INSERT')::text || '|' || has_table_privilege('service_role', "
                "'public.objeto_ajeno', 'SELECT')::text"
            ),
            "true|true",
        )

    def test_los_objetos_ajenos_conservan_sus_grants(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('anon', 'public.objeto_ajeno', 'SELECT')::text "
                "|| '|' || has_table_privilege('authenticated', 'public.objeto_ajeno', "
                "'TRUNCATE')::text || '|' || has_sequence_privilege('anon', "
                "'public.objeto_ajeno_seq', 'USAGE')::text || '|' || "
                "has_function_privilege('authenticated', 'public.funcion_ajena()', "
                "'EXECUTE')::text"
            ),
            "true|true|true|true",
        )

    def test_los_privilegios_por_defecto_siguen_intactos(self):
        resultado = self.pg.psql("\n".join([
            "begin;",
            "create table public.tabla_futura_prueba (id integer);",
            "select has_table_privilege('anon', 'public.tabla_futura_prueba', "
            "'SELECT')::text || '|' || has_table_privilege('api_app', "
            "'public.tabla_futura_prueba', 'SELECT')::text;",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["true|false"])


_pg: PostgresLocal | None = None
_error_preparacion: str = ""


def setUpModule() -> None:
    global _pg, _error_preparacion
    # Rojo rápido y explícito: sin la migración no se arranca la base.
    if not MIGRACION_RIESGO.is_file():
        _error_preparacion = f"falta la migración {MIGRACION_RIESGO}"
        return
    try:
        _pg = PostgresLocal()
        _pg.iniciar()
        RiesgoBase.pg = _pg
        # Orden real: 001 crea el esquema; se simulan los privilegios por
        # defecto del proyecto Supabase y los objetos ajenos; 002 y 003 aplican
        # sus políticas y ACL; 005 (esta unidad) llega después y no depende de
        # 004 (simulador).
        aplicadas = _pg.aplicar_migraciones(("001_esquema.sql",))
        privilegios = _pg.simular_privilegios_por_defecto()
        ajenos = _pg.crear_objetos_ajenos()
        aplicadas.update(
            _pg.aplicar_migraciones(MIGRACIONES_PREVIAS[1:] + ("005_puntaje_riesgo.sql",))
        )
    except unittest.SkipTest:
        raise
    except Exception as error:  # base no disponible
        _error_preparacion = str(error)
        return

    for nombre in MIGRACIONES_PREVIAS + ("005_puntaje_riesgo.sql",):
        resultado = aplicadas.get(nombre)
        if resultado is None or resultado.codigo != 0:
            _error_preparacion = (
                f"{nombre}: {'' if resultado is None else resultado.error.strip()}"
            )
            return
    if privilegios.codigo != 0:
        _error_preparacion = f"simulación de privilegios por defecto: {privilegios.error.strip()}"
        return
    if ajenos.codigo != 0:
        _error_preparacion = f"objetos ajenos de regresión: {ajenos.error.strip()}"
        return

    fixtures = _pg.psql(_fixtures_sql())
    if fixtures.codigo != 0:
        _error_preparacion = f"fixtures sintéticos: {fixtures.error.strip()}"


def tearDownModule() -> None:
    if _pg is not None:
        _pg.detener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
