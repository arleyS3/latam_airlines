#!/usr/bin/env python3
"""Pruebas de comportamiento del esquema local (T02 · S4).

Cubren las reglas verificables de ``S4``/``AGENT.md`` §7.1:

- las ocho tablas planificadas de ``public`` y el esquema ``interno`` separado;
- integridad referencial compuesta heredada del diccionario;
- instantes almacenados como ``timestamptz`` (UTC) con round-trip desde un
  desplazamiento horario;
- índices de carga para las consultas del corte;
- RLS activa y en fallo cerrado mientras no existan políticas (T03);
- aislamiento de ``interno``: ``api_app`` no puede leer ``verdad_simulacion``.

Ejecución (sin dependencias externas, solo la biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/esquema -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito.
"""

from __future__ import annotations

import re
import unittest

from pg_local import PostgresLocal

TABLAS_PUBLICAS = {
    "caso_busqueda",
    "conexion",
    "equipaje",
    "evento_escaneo",
    "incidencia",
    "lote_importacion",
    "nodo",
    "vuelo",
}

CLAVES_PRIMARIAS = {
    "caso_busqueda": "PRIMARY KEY (caso_id)",
    "conexion": "PRIMARY KEY (conexion_id)",
    "equipaje": "PRIMARY KEY (equipaje_id)",
    "evento_escaneo": "PRIMARY KEY (evento_id)",
    "incidencia": "PRIMARY KEY (incidencia_id)",
    "lote_importacion": "PRIMARY KEY (lote_id)",
    "nodo": "PRIMARY KEY (nodo_id)",
    "vuelo": "PRIMARY KEY (vuelo_id)",
}

CLAVES_FORANEAS_COMPUESTAS = {
    "caso_equipaje_vuelo_fk",
    "caso_nodo_objetivo_fk",
    "caso_ultimo_nodo_fk",
    "evento_equipaje_vuelo_fk",
    "evento_nodo_aeropuerto_fk",
    "incidencia_equipaje_vuelo_fk",
}

CLAVES_FORANEAS_SIMPLES = {
    "conexion_destino_fk",
    "conexion_origen_fk",
    "equipaje_vuelo_fk",
    "incidencia_ultimo_nodo_fk",
}

INDICES_CARGA = {
    "caso_busqueda_aeropuerto_fecha_idx",
    "conexion_origen_activa_idx",
    "conexion_par_unico",
    "equipaje_vuelo_idx",
    "evento_escaneo_equipaje_fecha_idx",
    "incidencia_equipaje_idx",
    "nodo_aeropuerto_idx",
}

# -- Fixtures con la forma exacta de los CSV (solo lectura, sin BOM) --------

VUELO_1 = """
insert into public.vuelo (
    vuelo_id, fecha_operacion, origen, destino,
    salida_programada_utc, salida_real_utc, llegada_programada_utc, llegada_real_utc,
    retraso_salida_min, retraso_llegada_min, cantidad_equipajes)
values ('VUE-0001', '2026-07-01', 'SCL', 'LIM',
        '2026-07-01T19:15:00Z', '2026-07-01T19:24:00Z',
        '2026-07-01T22:55:00Z', '2026-07-01T23:00:00Z', 9, 5, 47);
"""

VUELO_2 = """
insert into public.vuelo (
    vuelo_id, fecha_operacion, origen, destino,
    salida_programada_utc, salida_real_utc, llegada_programada_utc, llegada_real_utc,
    retraso_salida_min, retraso_llegada_min, cantidad_equipajes)
values ('VUE-0002', '2026-07-02', 'SCL', 'LIM',
        '2026-07-02T23:30:00Z', '2026-07-02T23:44:00Z',
        '2026-07-03T03:10:00Z', '2026-07-03T03:22:00Z', 14, 12, 51);
"""

EQUIPAJE_1 = """
insert into public.equipaje (
    equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje)
values ('BAG-000001', 'VUE-0001', '2026-07-01T17:29:00Z', 106, 10.2, 'Regular');
"""

EQUIPAJE_2 = """
insert into public.equipaje (
    equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje)
values ('BAG-000002', 'VUE-0002', '2026-07-02T21:40:00Z', 110, 23.4, 'Especial');
"""

NODOS = """
insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) values
    ('SCL01', 'SCL', 'Recepción', 0, 50),
    ('SCL02', 'SCL', 'Clasificación', 100, 50),
    ('SCL06', 'SCL', 'Faja de entrega', 200, 90),
    ('LIM01', 'LIM', 'Recepción', 0, 50);
"""

CONEXION_1 = """
insert into public.conexion (conexion_id, nodo_origen, nodo_destino, distancia_m, tiempo_min, disponible)
values ('C001', 'SCL01', 'SCL02', 100.0, 2.167, true);
"""

EVENTO_1 = """
insert into public.evento_escaneo (
    evento_id, equipaje_id, vuelo_id, nodo_id, aeropuerto,
    tipo_evento, fecha_hora_utc, tecnologia, resultado_lectura)
values ('EVT-0000001', 'BAG-000001', 'VUE-0001', 'SCL01', 'SCL',
        'CHECKIN', '2026-07-01T17:29:00Z', 'QR', 'CONFIRMADO');
"""

INCIDENCIA_1 = """
insert into public.incidencia (
    incidencia_id, equipaje_id, vuelo_id, fecha_reporte_utc,
    tipo_incidencia, ultimo_nodo_confirmado, estado_incidencia, fecha_resolucion_utc)
values ('INC-00001', 'BAG-000001', 'VUE-0001', '2026-07-02T00:40:00Z',
        'NO_ENTREGADO_EN_PLAZO', 'SCL02', 'RESUELTA', '2026-07-02T03:21:00Z');
"""

CASO_1 = """
insert into public.caso_busqueda (
    caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
    tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso)
values ('CAS-0001', 'BAG-000001', 'VUE-0001', '2026-07-01T19:16:00Z', 'SCL',
        'CARGA_SIN_ESCANEO', 'SCL02', 'SCL06', 'PENDIENTE_VERIFICACION');
"""


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


def bloque(*sentencias: str) -> str:
    """Bloque que siempre revierte: la prueba no deja filas fuera de su caso."""
    return "\n".join(["begin;", *sentencias, "rollback;"])


def bloque_error(*sentencias: str) -> str:
    return "\n".join([r"\set VERBOSITY verbose", "begin;", *sentencias, "rollback;"])


class EsquemaBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable creado en ``setUpModule``."""

    pg: PostgresLocal

    def setUp(self) -> None:
        if _error_migracion:
            self.fail(f"api/migraciones/001_esquema.sql no se aplica: {_error_migracion}")

    def consulta(self, sql: str) -> str:
        return self.pg.consulta(sql)

    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def filas(self, sql: str) -> list[str]:
        return self.pg.filas(sql)

    def par(self, sql: str) -> list[tuple[str, ...]]:
        return [tuple(linea.split("|")) for linea in self.filas(sql)]

    def mapa(self, sql: str) -> dict[str, str]:
        return {nombre: definicion for nombre, definicion in self.par(sql)}

    def ejecutar_ok(self, *sentencias: str) -> list[str]:
        resultado = self.pg.psql(bloque(*sentencias))
        self.assertEqual(resultado.codigo, 0, f"el bloque debía aceptarse: {resultado.error}")
        return [linea for linea in resultado.salida.splitlines() if linea != ""]

    def ejecutar_falla(self, *sentencias: str) -> str:
        resultado = self.pg.psql(bloque_error(*sentencias))
        self.assertNotEqual(resultado.codigo, 0, "el bloque debía rechazarse y se aceptó")
        return resultado.error

    def ejecutar_recuperando(
        self,
        preparacion: list[str],
        sentencia: str,
        posteriores: list[str],
    ) -> tuple[str, list[str]]:
        """Intenta una sentencia que debe fallar, recupera el SAVEPOINT y sigue.

        Devuelve ``(stderr, salidas)`` para verificar en la misma transacción que
        el rechazo no dejó cambios a medias; el bloque termina en ``rollback``.
        """
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            *preparacion,
            "savepoint antes_de_la_sentencia;",
            sentencia,
            "rollback to savepoint antes_de_la_sentencia;",
            *posteriores,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        salidas = [linea for linea in resultado.salida.splitlines() if linea != ""]
        return resultado.error, salidas


# -- Inventario y contrato de columnas -------------------------------------


class PruebasInventario(EsquemaBase):
    def test_crea_las_ocho_tablas_planificadas_de_public(self):
        tablas = set(self.filas(
            "select table_name from information_schema.tables "
            "where table_schema = 'public' and table_type = 'BASE TABLE'"
        ))
        self.assertEqual(tablas, TABLAS_PUBLICAS)

    def test_separa_el_esquema_interno(self):
        self.assertEqual(
            self.escalar(
                "select count(*) from information_schema.schemata where schema_name = 'interno'"
            ),
            "1",
        )
        self.assertEqual(
            self.filas(
                "select table_name from information_schema.tables "
                "where table_schema = 'interno' and table_type = 'BASE TABLE'"
            ),
            ["verdad_simulacion"],
        )

    def test_caso_busqueda_conserva_los_campos_del_csv(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'caso_busqueda' "
            "order by ordinal_position"
        )
        self.assertEqual(
            columnas,
            [
                "caso_id",
                "equipaje_id",
                "vuelo_id",
                "fecha_alerta_utc",
                "aeropuerto",
                "tipo_alerta",
                "ultimo_nodo_confirmado",
                "nodo_objetivo",
                "estado_caso",
            ],
        )

    def test_equipaje_reserva_pasajero_id_nullable(self):
        fila = self.escalar(
            "select data_type || '|' || is_nullable from information_schema.columns "
            "where table_schema = 'public' and table_name = 'equipaje' "
            "and column_name = 'pasajero_id'"
        )
        self.assertEqual(fila, "uuid|YES")

    def test_claves_primarias_naturales(self):
        claves = self.mapa(
            "select c.relname, pg_get_constraintdef(p.oid) "
            "from pg_constraint p "
            "join pg_class c on c.oid = p.conrelid "
            "join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'public' and p.contype = 'p'"
        )
        self.assertEqual(claves, CLAVES_PRIMARIAS)

    def test_unicidad_de_conexion_por_par(self):
        definicion = self.escalar(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conname = 'conexion_par_unico'"
        )
        self.assertEqual(definicion, "UNIQUE (nodo_origen, nodo_destino)")


# -- Integridad referencial compuesta --------------------------------------


class PruebasIntegridad(EsquemaBase):
    def test_rechaza_cambio_de_aeropuerto_de_nodo_con_conexiones(self):
        """Un nodo conectado no puede mudar de aeropuerto y dejar aristas cruzadas."""
        error, _ = self.ejecutar_recuperando(
            [NODOS, CONEXION_1],
            "update public.nodo set aeropuerto = 'LIM' where nodo_id = 'SCL02';",
            ["select 1;"],
        )
        self.assertEqual(sqlstate(error), "23514")

    def test_cambio_de_aeropuerto_rechazado_deja_nodo_y_grafo_intactos(self):
        error, salidas = self.ejecutar_recuperando(
            [NODOS, CONEXION_1],
            "update public.nodo set aeropuerto = 'LIM' where nodo_id = 'SCL02';",
            [
                "select aeropuerto from public.nodo where nodo_id = 'SCL02';",
                "select count(*) from public.conexion c "
                "join public.nodo o on o.nodo_id = c.nodo_origen "
                "join public.nodo d on d.nodo_id = c.nodo_destino "
                "where o.aeropuerto <> d.aeropuerto;",
            ],
        )
        self.assertEqual(sqlstate(error), "23514")
        self.assertEqual(salidas, ["SCL", "0"])

    def test_aeropuerto_de_nodo_sin_conexiones_tambien_es_inmutable(self):
        error = self.ejecutar_falla(
            NODOS,
            "update public.nodo set aeropuerto = 'SCL' where nodo_id = 'LIM01';",
        )
        self.assertEqual(sqlstate(error), "23514")

    def test_actualizacion_valida_de_nodo_sigue_funcionando(self):
        salidas = self.ejecutar_ok(
            NODOS,
            CONEXION_1,
            "update public.nodo set nombre_zona = 'Clasificación internacional', x_m = 120, y_m = 55 "
            "where nodo_id = 'SCL02';",
            "update public.nodo set aeropuerto = 'SCL' where nodo_id = 'SCL02';",
            "select nombre_zona, x_m, y_m, aeropuerto from public.nodo where nodo_id = 'SCL02';",
            "select count(*) from public.conexion where nodo_origen = 'SCL01';",
        )
        self.assertEqual(salidas, ["Clasificación internacional|120.00|55.00|SCL", "1"])

    def test_declara_claves_foraneas_compuestas(self):
        compuestas = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where connamespace = 'public'::regnamespace and contype = 'f' "
            "and cardinality(conkey) > 1"
        )
        self.assertEqual(set(compuestas), CLAVES_FORANEAS_COMPUESTAS)
        for nombre, definicion in compuestas.items():
            self.assertRegex(definicion, r"^FOREIGN KEY \([a-z_]+, [a-z_]+\) REFERENCES ", nombre)

    def test_declara_claves_foraneas_simples(self):
        simples = set(self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where connamespace = 'public'::regnamespace and contype = 'f' "
            "and cardinality(conkey) = 1"
        ))
        self.assertEqual(simples, CLAVES_FORANEAS_SIMPLES)

    def test_inserta_una_cadena_completa_valida(self):
        salida = self.ejecutar_ok(
            VUELO_1,
            EQUIPAJE_1,
            NODOS,
            CONEXION_1,
            EVENTO_1,
            INCIDENCIA_1,
            CASO_1,
            "select count(*) from public.vuelo;",
            "select count(*) from public.equipaje;",
            "select count(*) from public.nodo;",
            "select count(*) from public.conexion;",
            "select count(*) from public.evento_escaneo;",
            "select count(*) from public.incidencia;",
            "select count(*) from public.caso_busqueda;",
            "select count(*) from public.lote_importacion;",
        )
        self.assertEqual(salida, ["1", "1", "4", "1", "1", "1", "1", "0"])

    def test_rechaza_evento_con_vuelo_distinto_al_del_equipaje(self):
        error = self.ejecutar_falla(
            VUELO_1,
            VUELO_2,
            EQUIPAJE_1,
            EQUIPAJE_2,
            NODOS,
            EVENTO_1.replace("'VUE-0001', 'SCL01'", "'VUE-0002', 'SCL01'"),
        )
        self.assertEqual(sqlstate(error), "23503")

    def test_rechaza_evento_con_nodo_de_otro_aeropuerto(self):
        error = self.ejecutar_falla(
            VUELO_1,
            EQUIPAJE_1,
            NODOS,
            EVENTO_1.replace("'SCL01', 'SCL'", "'LIM01', 'SCL'"),
        )
        self.assertEqual(sqlstate(error), "23503")

    def test_rechaza_caso_con_objetivo_de_otro_aeropuerto(self):
        error = self.ejecutar_falla(
            VUELO_1,
            EQUIPAJE_1,
            NODOS,
            CASO_1.replace("'SCL06', 'PENDIENTE_VERIFICACION'", "'LIM01', 'PENDIENTE_VERIFICACION'"),
        )
        self.assertEqual(sqlstate(error), "23503")

    def test_rechaza_conexion_entre_aeropuertos_distintos(self):
        error = self.ejecutar_falla(
            NODOS,
            CONEXION_1.replace("'SCL01', 'SCL02'", "'SCL01', 'LIM01'"),
        )
        self.assertEqual(sqlstate(error), "23514")
        self.assertIn("aeropuerto", error)

    def test_rechaza_conexion_con_tiempo_no_positivo(self):
        error = self.ejecutar_falla(
            NODOS,
            CONEXION_1.replace("100.0, 2.167", "100.0, 0"),
        )
        self.assertEqual(sqlstate(error), "23514")

    def test_rechaza_equipaje_sin_vuelo_y_no_altera_datos(self):
        antes = self.escalar("select count(*) from public.equipaje")
        error = self.ejecutar_falla(
            EQUIPAJE_1.replace("'BAG-000001'", "'BAG-000009'").replace("'VUE-0001'", "'VUE-9999'"),
        )
        self.assertEqual(sqlstate(error), "23503")
        self.assertEqual(self.escalar("select count(*) from public.equipaje"), antes)

    def test_vocabulario_controlado_rechaza_valores_fuera_de_catalogo(self):
        error_nodo = self.ejecutar_falla(
            "insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) "
            "values ('EZE01', 'EZE', 'Internacional', 0, 0);",
        )
        self.assertEqual(sqlstate(error_nodo), "23514")
        error_evento = self.ejecutar_falla(
            VUELO_1,
            EQUIPAJE_1,
            NODOS,
            EVENTO_1.replace("'CHECKIN'", "'PERDIDO'"),
        )
        self.assertEqual(sqlstate(error_evento), "23514")

    def test_hash_de_lote_es_unico_y_no_duplica(self):
        hash_prueba = "repeat('b', 64)"
        insertar = (
            "insert into public.lote_importacion (hash_sha256, archivo, filas) "
            f"values ({hash_prueba}, 'datasets/base/vuelos.csv', 200);"
        )
        resultado = self.pg.psql("\n".join(["begin;", insertar, "commit;"]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        try:
            self.assertEqual(
                self.escalar(
                    f"select count(*) from public.lote_importacion where hash_sha256 = {hash_prueba}"
                ),
                "1",
            )
            error = self.ejecutar_falla(insertar)
            self.assertEqual(sqlstate(error), "23505")
            self.assertEqual(
                self.escalar(
                    f"select count(*) from public.lote_importacion where hash_sha256 = {hash_prueba}"
                ),
                "1",
            )
        finally:
            self.pg.psql(
                "\n".join([
                    "begin;",
                    f"delete from public.lote_importacion where hash_sha256 = {hash_prueba};",
                    "commit;",
                ])
            )


# -- UTC, índices y RLS -----------------------------------------------------


class PruebasUtcEIndices(EsquemaBase):
    def test_toda_columna_utc_es_timestamptz(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and column_name like '%\\_utc'"
        )
        self.assertEqual(len(columnas), 9, columnas)
        no_utc = self.filas(
            "select table_name || '.' || column_name from information_schema.columns "
            "where table_schema = 'public' and column_name like '%\\_utc' "
            "and data_type <> 'timestamp with time zone'"
        )
        self.assertEqual(no_utc, [])

    def test_convierte_desplazamiento_horario_a_utc(self):
        salida = self.ejecutar_ok(
            VUELO_1.replace("'2026-07-01T19:15:00Z'", "'2026-07-01T15:15:00-04:00'"),
            "select to_char(salida_programada_utc at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') from public.vuelo where vuelo_id = 'VUE-0001';",
        )
        self.assertEqual(salida, ["2026-07-01T19:15:00Z"])

    def test_declara_indices_de_carga(self):
        indices = set(self.filas(
            "select indexname from pg_indexes where schemaname = 'public'"
        ))
        self.assertTrue(INDICES_CARGA <= indices, INDICES_CARGA - indices)

    def test_indice_de_escaneos_por_equipaje_y_fecha(self):
        definicion = self.escalar(
            "select indexdef from pg_indexes "
            "where schemaname = 'public' and indexname = 'evento_escaneo_equipaje_fecha_idx'"
        )
        self.assertIn("(equipaje_id, fecha_hora_utc)", definicion)

    def test_indice_de_casos_por_aeropuerto_y_fecha_desc(self):
        definicion = self.escalar(
            "select indexdef from pg_indexes "
            "where schemaname = 'public' and indexname = 'caso_busqueda_aeropuerto_fecha_idx'"
        )
        self.assertIn("(aeropuerto, fecha_alerta_utc DESC)", definicion)


class PruebasRls(EsquemaBase):
    def test_rls_esta_activa_en_todas_las_tablas_de_public(self):
        tablas = self.filas(
            "select relname from pg_class "
            "where relnamespace = 'public'::regnamespace and relkind = 'r'"
        )
        self.assertEqual(set(tablas), TABLAS_PUBLICAS)
        sin_rls = self.filas(
            "select relname from pg_class "
            "where relnamespace = 'public'::regnamespace and relkind = 'r' "
            "and not relrowsecurity"
        )
        self.assertEqual(sin_rls, [])

    def test_rol_api_app_existe_sin_login(self):
        self.assertEqual(
            self.escalar("select rolcanlogin from pg_roles where rolname = 'api_app'"),
            "f",
        )

    def test_api_app_no_ve_filas_sin_politicas(self):
        salida = self.ejecutar_ok(
            "insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) "
            "values ('SCL01', 'SCL', 'Recepción', 0, 50);",
            "select count(*) from public.nodo;",
            "set local role api_app;",
            "select count(*) from public.nodo;",
        )
        self.assertEqual(salida, ["1", "0"])

    def test_api_app_no_puede_insertar_sin_politicas(self):
        error = self.ejecutar_falla(
            "set local role api_app;",
            "insert into public.lote_importacion (hash_sha256, archivo, filas) "
            "values (repeat('c', 64), 'datasets/base/vuelos.csv', 200);",
        )
        self.assertEqual(sqlstate(error), "42501")
        self.assertIn("row-level security", error)


class PruebasAislamientoInterno(EsquemaBase):
    def test_api_app_no_tiene_privilegios_sobre_interno(self):
        self.assertEqual(
            self.escalar(
                "select has_schema_privilege('api_app', 'interno', 'USAGE')::text "
                "|| '|' || has_table_privilege('api_app', 'interno.verdad_simulacion', 'SELECT')::text"
            ),
            "false|false",
        )

    def test_api_app_no_puede_leer_verdad_simulacion(self):
        error = self.ejecutar_falla(
            "set local role api_app;",
            "select count(*) from interno.verdad_simulacion;",
        )
        self.assertEqual(sqlstate(error), "42501")


_pg: PostgresLocal | None = None
_error_migracion: str = ""


def setUpModule() -> None:
    global _pg, _error_migracion
    try:
        _pg = PostgresLocal()
        _pg.iniciar()
        EsquemaBase.pg = _pg
        resultado = _pg.aplicar_migracion()
    except unittest.SkipTest:
        raise
    except Exception as error:  # base no disponible o migración ausente
        _error_migracion = str(error)
        return
    if resultado.codigo != 0:
        _error_migracion = resultado.error.strip()


def tearDownModule() -> None:
    if _pg is not None:
        _pg.detener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
