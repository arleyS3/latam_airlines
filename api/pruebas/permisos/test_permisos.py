#!/usr/bin/env python3
"""Pruebas de permisos por rol, corte, mínimo privilegio y confidencialidad (T03 · S5).

Contrato verificado (decisión del humano sobre ``S5``/``AGENT.md`` §8):

- ``operador`` ve un equipaje si tiene **escaneo o caso en su aeropuerto** con
  fecha ``<=`` el corte de la transacción; ve solo incidencias cuyo
  ``ultimo_nodo_confirmado`` sea de su aeropuerto y cuyo reporte exista al
  corte; las alertas siguen siendo locales.
- ``pasajero`` ve su equipaje, sus escaneos (al corte) y **solo los vuelos de su
  propio equipaje**; su incidencia se informa si el reporte existe al corte.
- ``presentador`` lee estado y alertas sin datos personales y sin incidencia.
- ``anon``, ``authenticated`` y ``PUBLIC`` no conservan privilegios (simulación
  local de los privilegios por defecto del proyecto Supabase, sin servicios).
- ``api_app`` conserva solo lectura de las columnas publicadas, sin escrituras.
- Los claims salen de ``app_metadata``; nada en ``user_metadata`` autoriza.
- ``interno.verdad_simulacion`` no es legible por ``api_app``.
- Corte: lo fija el router con ``set_config('request.corte_utc', …, true)`` en la
  misma transacción de la consulta (ver ``api/migraciones/002_rls.sql``). Sin
  valor se usa ``now()`` y nunca se acepta un corte futuro: así una actividad
  futura no amplía el alcance de una política. Las consultas del API deben
  aplicar además su propio corte en el payload; RLS es defensa en profundidad.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/permisos -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito.
"""

from __future__ import annotations

import json
import re
import unittest

from pg_local import PostgresLocal, Resultado

# -- Sujetos de prueba (UUID simulados: sin datos personales reales) --------

PASAJERO_1 = "11111111-1111-4111-8111-111111111111"
PASAJERO_2 = "22222222-2222-4222-8222-222222222222"
PASAJERO_3 = "33333333-3333-4333-8333-333333333333"
PASAJERO_4 = "44444444-4444-4444-8444-444444444444"
PASAJERO_5 = "55555555-5555-4555-8555-555555555555"
PASAJERO_6 = "66666666-6666-4666-8666-666666666666"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

# Corte documentado del piloto (AGENT.md §4.1, BAG-000040).
CORTE = "2026-07-01T17:36:00Z"
CORTE_2 = "2026-07-01T21:00:00Z"
CORTE_3 = "2026-07-02T01:00:00Z"
CORTE_FUTURO = "2100-06-01T00:00:00Z"


def _claims(sub: str, rol: str, aeropuerto: str | None = None) -> dict:
    app_metadata = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return {"sub": sub, "app_metadata": app_metadata}


CLAIMS_PASAJERO_1 = _claims(PASAJERO_1, "pasajero", "SCL")
CLAIMS_OPERADOR_SCL = _claims(OPERADOR, "operador", "SCL")
CLAIMS_OPERADOR_LIM = _claims(OPERADOR, "operador", "LIM")
CLAIMS_PRESENTADOR = _claims(PRESENTADOR, "presentador")
CLAIMS_SIN_APP_METADATA = {"sub": PASAJERO_1}
CLAIMS_ROL_FUERA_DE_CATALOGO = _claims(OPERADOR, "admin", "SCL")
CLAIMS_AEROPUERTO_FUERA_DE_CATALOGO = _claims(OPERADOR, "operador", "EZE")
CLAIMS_ROL_SOLO_EN_USER_METADATA = {
    "sub": PASAJERO_1,
    "user_metadata": {"rol": "operador", "aeropuerto": "SCL"},
}
CLAIMS_PASAJERO_CON_USER_METADATA_OPERADOR = {
    "sub": PASAJERO_1,
    "app_metadata": {"rol": "pasajero", "aeropuerto": "SCL"},
    "user_metadata": {"rol": "operador", "aeropuerto": "SCL"},
}

# -- Fixtures: un vuelo SCL→LIM realista y actividad antes/después del corte --
#
# BAG-000001  escaneo SCL 17:29 (antes) y SCL 18:05 / LIM 23:30 (después)
# BAG-000002  solo escaneos posteriores al corte (SCL 20:10, LIM 23:40)
# BAG-000003  caso local SCL 17:34 sin ningún escaneo en SCL
# BAG-000004  vuelo LIM→SCL con actividad LIM 17:20 (otro aeropuerto para SCL)
# BAG-000005  caso local LIM 17:30 y escaneo LIM 17:30, sin actividad en SCL
# BAG-000006  escaneo SCL con fecha futura 2100 (nunca visible "al corte")

FIXTURES = (
    """
    insert into public.vuelo (
        vuelo_id, fecha_operacion, origen, destino,
        salida_programada_utc, salida_real_utc, llegada_programada_utc, llegada_real_utc,
        retraso_salida_min, retraso_llegada_min, cantidad_equipajes)
    values ('VUE-0001', '2026-07-01', 'SCL', 'LIM',
            '2026-07-01T19:15:00Z', '2026-07-01T19:24:00Z',
            '2026-07-01T22:55:00Z', '2026-07-01T23:00:00Z', 9, 5, 5),
           ('VUE-0002', '2026-07-01', 'LIM', 'SCL',
            '2026-07-01T19:40:00Z', '2026-07-01T19:52:00Z',
            '2026-07-01T23:10:00Z', '2026-07-01T23:18:00Z', 12, 8, 1);
    """,
    f"""
    insert into public.equipaje (
        equipaje_id, vuelo_id, pasajero_id, fecha_checkin_utc,
        anticipacion_checkin_min, peso_kg, tipo_equipaje)
    values ('BAG-000001', 'VUE-0001', '{PASAJERO_1}', '2026-07-01T17:29:00Z', 106, 10.2, 'Regular'),
           ('BAG-000002', 'VUE-0001', '{PASAJERO_2}', '2026-07-01T17:31:00Z', 104, 18.5, 'Regular'),
           ('BAG-000003', 'VUE-0001', '{PASAJERO_3}', '2026-07-01T17:33:00Z', 102, 14.0, 'Regular'),
           ('BAG-000004', 'VUE-0002', '{PASAJERO_4}', '2026-07-01T17:10:00Z', 121, 21.7, 'Regular'),
           ('BAG-000005', 'VUE-0001', '{PASAJERO_5}', '2026-07-01T17:20:00Z', 111, 12.3, 'Regular'),
           ('BAG-000006', 'VUE-0001', '{PASAJERO_6}', '2026-07-01T17:25:00Z', 106, 9.8, 'Regular');
    """,
    """
    insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) values
        ('SCL01', 'SCL', 'Recepción', 0, 50),
        ('SCL02', 'SCL', 'Clasificación', 100, 50),
        ('LIM01', 'LIM', 'Recepción', 0, 50),
        ('LIM02', 'LIM', 'Clasificación', 100, 50);
    """,
    """
    insert into public.conexion (
        conexion_id, nodo_origen, nodo_destino, distancia_m, tiempo_min, disponible)
    values ('C001', 'SCL01', 'SCL02', 100.0, 2.167, true),
           ('C002', 'LIM01', 'LIM02', 100.0, 1.850, true);
    """,
    """
    insert into public.evento_escaneo (
        evento_id, equipaje_id, vuelo_id, nodo_id, aeropuerto,
        tipo_evento, fecha_hora_utc, tecnologia, resultado_lectura)
    values ('EVT-0000001', 'BAG-000001', 'VUE-0001', 'SCL01', 'SCL',
            'CHECKIN', '2026-07-01T17:29:00Z', 'QR', 'CONFIRMADO'),
           ('EVT-0000002', 'BAG-000001', 'VUE-0001', 'SCL02', 'SCL',
            'CLASIFICACION_ORIGEN', '2026-07-01T18:05:00Z', 'QR', 'CONFIRMADO'),
           ('EVT-0000003', 'BAG-000001', 'VUE-0001', 'LIM01', 'LIM',
            'DESCARGA_CONFIRMADA', '2026-07-01T23:30:00Z', 'BLE', 'CONFIRMADO'),
           ('EVT-0000004', 'BAG-000002', 'VUE-0001', 'SCL01', 'SCL',
            'CHECKIN', '2026-07-01T20:10:00Z', 'QR', 'CONFIRMADO'),
           ('EVT-0000005', 'BAG-000002', 'VUE-0001', 'LIM01', 'LIM',
            'DESCARGA_CONFIRMADA', '2026-07-01T23:40:00Z', 'BLE', 'CONFIRMADO'),
           ('EVT-0000006', 'BAG-000003', 'VUE-0001', 'LIM01', 'LIM',
            'DESCARGA_CONFIRMADA', '2026-07-01T23:30:00Z', 'BLE', 'CONFIRMADO'),
           ('EVT-0000007', 'BAG-000004', 'VUE-0002', 'LIM01', 'LIM',
            'CHECKIN', '2026-07-01T17:20:00Z', 'QR', 'CONFIRMADO'),
           ('EVT-0000008', 'BAG-000005', 'VUE-0001', 'LIM01', 'LIM',
            'DESCARGA_CONFIRMADA', '2026-07-01T17:30:00Z', 'BLE', 'CONFIRMADO'),
           ('EVT-0000009', 'BAG-000006', 'VUE-0001', 'SCL01', 'SCL',
            'CHECKIN', '2100-01-01T00:00:00Z', 'QR', 'CONFIRMADO');
    """,
    """
    insert into public.incidencia (
        incidencia_id, equipaje_id, vuelo_id, fecha_reporte_utc,
        tipo_incidencia, ultimo_nodo_confirmado, estado_incidencia, fecha_resolucion_utc)
    values ('INC-00001', 'BAG-000001', 'VUE-0001', '2026-07-02T00:40:00Z',
            'NO_ENTREGADO_EN_PLAZO', 'SCL02', 'RESUELTA', '2026-07-02T03:21:00Z'),
           ('INC-00003', 'BAG-000003', 'VUE-0001', '2026-07-01T17:35:00Z',
            'NO_ENTREGADO_EN_PLAZO', 'SCL01', 'EN_INVESTIGACION', null),
           ('INC-00004', 'BAG-000004', 'VUE-0002', '2026-07-01T17:25:00Z',
            'NO_ENTREGADO_EN_PLAZO', 'LIM01', 'EN_INVESTIGACION', null),
           -- Resuelta exactamente en el corte: el borde es inclusivo.
           ('INC-00005', 'BAG-000005', 'VUE-0001', '2026-07-01T17:00:00Z',
            'NO_ENTREGADO_EN_PLAZO', 'LIM01', 'RESUELTA', '2026-07-01T17:36:00Z'),
           -- Guardada como RESUELTA con resolución un segundo después del corte.
           ('INC-00006', 'BAG-000002', 'VUE-0001', '2026-07-01T17:00:00Z',
            'NO_ENTREGADO_EN_PLAZO', 'SCL01', 'RESUELTA', '2026-07-01T17:36:01Z');
    """,
    """
    insert into public.caso_busqueda (
        caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso)
    values ('CAS-0002', 'BAG-000002', 'VUE-0001', '2026-07-01T20:05:00Z', 'SCL',
            'CARGA_SIN_ESCANEO', 'SCL01', 'SCL02', 'PENDIENTE_VERIFICACION'),
           ('CAS-0003', 'BAG-000003', 'VUE-0001', '2026-07-01T17:34:00Z', 'SCL',
            'CARGA_SIN_ESCANEO', 'SCL01', 'SCL02', 'PENDIENTE_VERIFICACION'),
           ('CAS-0005', 'BAG-000005', 'VUE-0001', '2026-07-01T17:30:00Z', 'LIM',
            'ENTREGA_NO_CONFIRMADA', 'LIM01', 'LIM02', 'PENDIENTE_VERIFICACION');
    """,
)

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

POLITICAS_ESPERADAS = {
    ("caso_busqueda", "caso_busqueda_lectura_por_rol"),
    ("conexion", "conexion_lectura_por_rol"),
    ("equipaje", "equipaje_lectura_por_rol"),
    ("evento_escaneo", "evento_lectura_por_rol"),
    ("incidencia", "incidencia_lectura_por_rol"),
    ("nodo", "nodo_lectura_por_rol"),
    ("vuelo", "vuelo_lectura_por_rol"),
}

COLUMNAS_EQUIPAJE_PARA_API = {
    "anticipacion_checkin_min",
    "equipaje_id",
    "fecha_checkin_utc",
    "tipo_equipaje",
    "vuelo_id",
}

COLUMNAS_INCIDENCIA_VISIBLE = {
    "equipaje_id",
    "estado_incidencia",
    "fecha_reporte_utc",
    "incidencia_id",
    "tipo_incidencia",
    "ultimo_nodo_confirmado",
    "vuelo_id",
}

# Objetos del piloto: únicos sobre los que la migración cambia privilegios.
PILOT_RELACIONES = TABLAS_PUBLICAS | {"incidencia_visible"}
PILOT_SECUENCIA_IMPORTADOR = "public.lote_importacion_lote_id_seq"
PILOT_FUNCIONES_PUBLICAS = (
    "public.proteger_aeropuerto_nodo()",
    "public.validar_conexion_mismo_aeropuerto()",
)
PILOT_FUNCIONES_SEGURIDAD = (
    "seguridad.claims()",
    "seguridad.uid()",
    "seguridad.rol()",
    "seguridad.aeropuerto()",
    "seguridad.corte_utc()",
    "seguridad.equipaje_visible(text)",
    "seguridad.vuelo_visible(text)",
    "seguridad.nodo_local(text)",
    "seguridad.conexion_visible(text)",
)

SQLSTATE_PERMISO = "42501"


# -- Construcción de bloques SQL -------------------------------------------


def claims_sql(claims: dict | None) -> str:
    """Fija los claims como el API lo hace (§8), solo para la transacción."""
    if claims is None:
        carga = ""
    else:
        carga = json.dumps(claims, separators=(",", ":"), ensure_ascii=False)
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def corte_sql(corte: str) -> str:
    """Fija el corte del router en la misma transacción de la consulta."""
    return (
        "do $corte$ begin perform set_config('request.corte_utc', "
        f"$valor${corte}$valor$, true); end $corte$;"
    )


def bloque(
    claims: dict | None,
    *sentencias: str,
    preparacion: tuple[str, ...] = FIXTURES,
    corte: str | None = CORTE,
    fin: str = "rollback;",
    verbose: bool = False,
) -> str:
    """Transacción con fixtures (como propietario) y lecturas como api_app."""
    lineas = [r"\set VERBOSITY verbose"] if verbose else []
    lineas += ["begin;", *preparacion, claims_sql(claims)]
    if corte is not None:
        lineas.append(corte_sql(corte))
    lineas += ["set local role api_app;", *sentencias, fin]
    return "\n".join(lineas)


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


class PermisosBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable creado en ``setUpModule``."""

    pg: PostgresLocal

    def setUp(self) -> None:
        if _error_migracion:
            self.fail(_error_migracion)

    # -- consultas como propietario (migraciones/importador) ---------------
    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def filas(self, sql: str) -> list[str]:
        return self.pg.filas(sql)

    # -- consultas como api_app, con los claims y el corte de un rol -------
    def leer(self, claims: dict | None, *sentencias: str, corte: str | None = CORTE) -> list[str]:
        resultado = self.pg.psql(bloque(claims, *sentencias, corte=corte))
        if resultado.codigo != 0:
            self.fail(f"la lectura debía permitirse: {resultado.error.strip()}")
        return [linea for linea in resultado.salida.splitlines() if linea != ""]

    def contar(
        self,
        claims: dict | None,
        tabla: str,
        filtro: str = "true",
        corte: str | None = CORTE,
    ) -> int:
        salida = self.leer(claims, f"select count(*) from {tabla} where {filtro};", corte=corte)
        return int(salida[0])

    def deniega(self, claims: dict | None, *sentencias: str, corte: str | None = CORTE) -> str:
        resultado = self.pg.psql(bloque(claims, *sentencias, corte=corte, verbose=True))
        self.assertNotEqual(resultado.codigo, 0, "la sentencia debía rechazarse y se aceptó")
        return resultado.error

    def deniega_por_privilegio(self, claims: dict | None, *sentencias: str) -> None:
        error = self.deniega(claims, *sentencias)
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO, error)


# -- 1. Mínimo privilegio sobre las tablas existentes ----------------------


class PruebasMinimoPrivilegio(PermisosBase):
    def test_migracion_002_se_aplica(self):
        resultado = _migraciones.get("002_rls.sql")
        self.assertIsNotNone(resultado, "002_rls.sql no se intentó aplicar")
        self.assertEqual(resultado.codigo, 0, resultado.error.strip())

    def test_api_app_no_conserva_los_privilegios_amplios_de_001(self):
        for tabla in sorted(TABLAS_PUBLICAS):
            for privilegio in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                self.assertEqual(
                    self.escalar(
                        f"select has_table_privilege('api_app', 'public.{tabla}', '{privilegio}')::text"
                    ),
                    "false",
                    f"{tabla}: api_app no debe tener {privilegio}",
                )

    def test_api_app_solo_lee_las_tablas_que_publica_el_api(self):
        con_lectura = set(self.filas(
            "select relname from pg_class "
            "where relnamespace = 'public'::regnamespace and relkind = 'r' "
            "and has_table_privilege('api_app', oid, 'SELECT')"
        )) & TABLAS_PUBLICAS
        # `equipaje` no aparece: solo tiene privilegio de columna, no de tabla.
        self.assertEqual(
            con_lectura,
            {"caso_busqueda", "conexion", "evento_escaneo", "nodo", "vuelo"},
        )
        self.assertEqual(
            self.escalar(
                "select has_any_column_privilege('api_app', 'public.equipaje', 'SELECT')::text"
            ),
            "true",
        )

    def test_api_app_no_lee_pii_ni_peso_de_equipaje(self):
        columnas = set(self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'equipaje' "
            "and has_column_privilege('api_app', 'public.equipaje', column_name, 'SELECT')"
        ))
        self.assertEqual(columnas, COLUMNAS_EQUIPAJE_PARA_API)
        for columna in ("pasajero_id", "peso_kg"):
            self.assertEqual(
                self.escalar(
                    "select has_column_privilege("
                    f"'api_app', 'public.equipaje', '{columna}', 'SELECT')::text"
                ),
                "false",
            )
        self.deniega_por_privilegio(
            CLAIMS_PASAJERO_1,
            "select pasajero_id from public.equipaje where equipaje_id = 'BAG-000001';",
        )

    def test_api_app_no_lee_el_detalle_de_incidencia_por_la_tabla(self):
        self.assertEqual(
            self.escalar("select has_table_privilege('api_app', 'public.incidencia', 'SELECT')::text"),
            "false",
        )
        self.deniega_por_privilegio(
            CLAIMS_OPERADOR_SCL,
            "select tipo_incidencia from public.incidencia where equipaje_id = 'BAG-000003';",
        )
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('api_app', 'public.incidencia_visible', 'SELECT')::text"
            ),
            "true",
        )

    def test_api_app_no_lee_el_control_del_importador(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('api_app', 'public.lote_importacion', 'SELECT')::text"
            ),
            "false",
        )
        self.deniega_por_privilegio(CLAIMS_OPERADOR_SCL, "select count(*) from public.lote_importacion;")

    def test_interno_sigue_cerrado_para_api_app(self):
        self.assertEqual(
            self.escalar(
                "select has_schema_privilege('api_app', 'interno', 'USAGE')::text "
                "|| '|' || has_table_privilege("
                "'api_app', 'interno.verdad_simulacion', 'SELECT')::text"
            ),
            "false|false",
        )
        self.assertEqual(
            self.escalar(
                "select relrowsecurity::text from pg_class "
                "where oid = 'interno.verdad_simulacion'::regclass"
            ),
            "true",
        )
        self.deniega_por_privilegio(
            CLAIMS_OPERADOR_SCL, "select count(*) from interno.verdad_simulacion;"
        )

    def test_una_politica_de_lectura_por_tabla_y_solo_para_api_app(self):
        politicas = self.filas(
            "select tablename || '|' || policyname from pg_policies "
            "where schemaname = 'public' order by tablename, policyname"
        )
        self.assertEqual(
            set(tuple(linea.split("|")) for linea in politicas),
            POLITICAS_ESPERADAS,
        )
        for tabla, politica in sorted(POLITICAS_ESPERADAS):
            self.assertEqual(
                self.escalar(
                    "select cmd || '|' || array_to_string(roles, ',') from pg_policies "
                    f"where schemaname = 'public' and tablename = '{tabla}' "
                    f"and policyname = '{politica}'"
                ),
                "SELECT|api_app",
            )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies "
                "where schemaname = 'public' and tablename = 'lote_importacion'"
            ),
            "0",
        )

    def test_ninguna_politica_ni_funcion_lee_user_metadata(self):
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies where schemaname = 'public' "
                "and (coalesce(qual, '') ilike '%user_metadata%' "
                "or coalesce(with_check, '') ilike '%user_metadata%')"
            ),
            "0",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_proc p "
                "join pg_namespace n on n.oid = p.pronamespace "
                "where n.nspname in ('public', 'seguridad') "
                "and p.prosrc ilike '%user_metadata%'"
            ),
            "0",
        )

    def test_accesores_de_claims_leen_app_metadata(self):
        salida = self.leer(
            CLAIMS_OPERADOR_SCL,
            "select seguridad.uid()::text || '|' || coalesce(seguridad.rol(), '-') "
            "|| '|' || coalesce(seguridad.aeropuerto(), '-');",
        )
        self.assertEqual(salida, [f"{OPERADOR}|operador|SCL"])

    def test_reclamo_de_rol_fuera_de_catalogo_no_resuelve(self):
        salida = self.leer(
            CLAIMS_ROL_FUERA_DE_CATALOGO,
            "select coalesce(seguridad.rol(), '-') || '|' || "
            "coalesce(seguridad.aeropuerto(), '-');",
        )
        self.assertEqual(salida, ["-|SCL"])

    def test_sin_forzar_rls_para_no_repetir_politicas(self):
        """FORCE RLS haría que las funciones definer reevaluaran las políticas."""
        self.assertEqual(
            self.filas(
                "select relname from pg_class where relnamespace = 'public'::regnamespace "
                "and relkind = 'r' and relforcerowsecurity"
            ),
            [],
        )

    def test_api_app_conserva_lectura_de_las_columnas_publicas(self):
        salida = self.leer(
            CLAIMS_OPERADOR_SCL,
            "select vuelo_id, origen, destino from public.vuelo order by vuelo_id limit 1;",
            "select nodo_id, aeropuerto from public.nodo order by nodo_id limit 1;",
            "select evento_id, resultado_lectura from public.evento_escaneo "
            "order by evento_id limit 1;",
            "select equipaje_id, tipo_equipaje from public.equipaje order by equipaje_id limit 1;",
            "select caso_id, estado_caso from public.caso_busqueda order by caso_id limit 1;",
        )
        self.assertEqual(
            salida,
            [
                "VUE-0001|SCL|LIM",
                "SCL01|SCL",
                "EVT-0000001|CONFIRMADO",
                "BAG-000001|Regular",
                "CAS-0003|PENDIENTE_VERIFICACION",
            ],
        )


# -- 2. Privilegios por defecto de Supabase simulados en local -------------
#
# La migración solo puede tocar los objetos explícitos del piloto: los grants
# del resto del proyecto y los default privileges del rol de migraciones deben
# quedar como estaban. El harness crea, entre 001 y 002, un objeto ajeno con
# privilegios de `anon`, `authenticated`, `api_app` y `service_role`.


class PruebasPrivilegiosPorDefecto(PermisosBase):
    def test_anon_y_authenticated_sin_privilegios_sobre_los_objetos_del_piloto(self):
        for objeto in sorted(PILOT_RELACIONES):
            for rol in ("anon", "authenticated"):
                for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                    self.assertEqual(
                        self.escalar(
                            f"select has_table_privilege('{rol}', 'public.{objeto}', "
                            f"'{privilegio}')::text"
                        ),
                        "false",
                        f"{rol} no debe tener {privilegio} en public.{objeto}",
                    )

    def test_anon_y_authenticated_sin_privilegios_sobre_secuencias_y_funciones_del_piloto(self):
        for rol in ("anon", "authenticated"):
            self.assertEqual(
                self.escalar(
                    f"select has_sequence_privilege('{rol}', "
                    f"'{PILOT_SECUENCIA_IMPORTADOR}', 'USAGE')::text"
                ),
                "false",
            )
            for funcion in PILOT_FUNCIONES_SEGURIDAD:
                self.assertEqual(
                    self.escalar(
                        f"select has_function_privilege('{rol}', '{funcion}', 'EXECUTE')::text"
                    ),
                    "false",
                    f"{rol} no debe ejecutar {funcion}",
                )

    def test_publico_sin_privilegios_en_los_objetos_del_piloto(self):
        for objeto in sorted(PILOT_RELACIONES):
            self.assertEqual(
                self.escalar(
                    "select count(*) from pg_class c, aclexplode(coalesce(c.relacl, "
                    "'{}'::aclitem[])) a where c.oid = '" + f"public.{objeto}" + "'::regclass "
                    "and a.grantee = 0"
                ),
                "0",
                f"PUBLIC no debe tener privilegios en public.{objeto}",
            )
        for funcion in PILOT_FUNCIONES_SEGURIDAD + PILOT_FUNCIONES_PUBLICAS:
            self.assertEqual(
                self.escalar(
                    "select count(*) from pg_proc p, aclexplode(coalesce(p.proacl, "
                    "'{}'::aclitem[])) a where p.oid = '" + funcion + "'::regprocedure "
                    "and a.grantee = 0"
                ),
                "0",
                f"PUBLIC no debe ejecutar {funcion}",
            )

    def test_la_secuencia_del_importador_es_la_que_se_revoca(self):
        self.assertEqual(
            self.escalar("select pg_get_serial_sequence('public.lote_importacion', 'lote_id')"),
            PILOT_SECUENCIA_IMPORTADOR,
        )

    def test_los_objetos_ajenos_conservan_sus_grants(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('anon', 'public.objeto_ajeno', 'SELECT')::text "
                "|| '|' || has_table_privilege('authenticated', 'public.objeto_ajeno', "
                "'TRUNCATE')::text "
                "|| '|' || has_sequence_privilege('anon', 'public.objeto_ajeno_seq', "
                "'USAGE')::text "
                "|| '|' || has_function_privilege('authenticated', "
                "'public.funcion_ajena()', 'EXECUTE')::text "
                "|| '|' || has_table_privilege('api_app', 'public.objeto_ajeno', "
                "'SELECT')::text "
                "|| '|' || has_table_privilege('service_role', 'public.objeto_ajeno', "
                "'SELECT')::text"
            ),
            "true|true|true|true|true|true",
        )

    def test_la_funcion_ajena_conserva_el_privilegio_publico(self):
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_proc p, aclexplode(p.proacl) a "
                "where p.oid = 'public.funcion_ajena()'::regprocedure "
                "and a.grantee = 0 and a.privilege_type = 'EXECUTE'"
            ),
            "1",
        )

    def test_los_privilegios_por_defecto_siguen_intactos_para_objetos_futuros(self):
        """La migración no toca los default ACL del proyecto (solo sus objetos)."""
        resultado = self.pg.psql("\n".join([
            "begin;",
            "create table public.tabla_futura_prueba (id integer);",
            "create sequence public.secuencia_futura_prueba;",
            "create function public.funcion_futura_prueba() returns integer "
            "language sql immutable as $$ select 1 $$;",
            "select has_table_privilege('anon', 'public.tabla_futura_prueba', 'SELECT')::text "
            "|| '|' || has_table_privilege('authenticated', 'public.tabla_futura_prueba', "
            "'TRUNCATE')::text "
            "|| '|' || has_sequence_privilege('anon', 'public.secuencia_futura_prueba', "
            "'USAGE')::text "
            "|| '|' || has_function_privilege('authenticated', "
            "'public.funcion_futura_prueba()', 'EXECUTE')::text "
            "|| '|' || has_table_privilege('api_app', 'public.tabla_futura_prueba', "
            "'SELECT')::text;",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual(
            [linea for linea in resultado.salida.splitlines() if linea],
            ["true|true|true|true|false"],
        )

    def test_api_app_conserva_la_ejecucion_de_los_accesores_del_piloto(self):
        for funcion in PILOT_FUNCIONES_SEGURIDAD:
            self.assertEqual(
                self.escalar(
                    f"select has_function_privilege('api_app', '{funcion}', 'EXECUTE')::text"
                ),
                "true",
                f"api_app debe ejecutar {funcion}",
            )

    def test_el_importador_conserva_su_acceso_con_service_role(self):
        """service_role sigue siendo la vía del importador: no se revoca aquí."""
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', 'public.vuelo', 'SELECT')::text "
                "|| '|' || has_table_privilege('service_role', 'public.incidencia', "
                "'TRUNCATE')::text "
                "|| '|' || has_table_privilege('service_role', 'public.incidencia_visible', "
                "'SELECT')::text"
            ),
            "true|true|true",
        )


# -- 3. Corte de la transacción: valor por defecto y recorte al reloj ------

class PruebasCorte(PermisosBase):
    def test_corte_por_defecto_es_el_reloj_de_la_base(self):
        salida = self.leer(
            CLAIMS_OPERADOR_SCL,
            "select (seguridad.corte_utc() <= now())::text || '|' "
            "|| (seguridad.corte_utc() = now())::text;",
            corte=None,
        )
        self.assertEqual(salida, ["true|true"])

    def test_corte_pasado_de_la_transaccion_se_respeta(self):
        salida = self.leer(
            CLAIMS_OPERADOR_SCL,
            "select to_char(seguridad.corte_utc() at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"');",
        )
        self.assertEqual(salida, [CORTE])

    def test_corte_futuro_se_recorta_al_reloj_de_la_base(self):
        salida = self.leer(
            CLAIMS_OPERADOR_SCL,
            "select (seguridad.corte_utc() = now())::text || '|' "
            "|| (seguridad.corte_utc() < '" + CORTE_FUTURO + "'::timestamptz)::text;",
            corte=CORTE_FUTURO,
        )
        self.assertEqual(salida, ["true|true"])

    def test_actividad_futura_no_amplia_el_alcance(self):
        """BAG-000006 solo tiene un escaneo en 2100: no se ve ni con corte futuro."""
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.equipaje",
                "equipaje_id = 'BAG-000006'",
                corte=CORTE_FUTURO,
            ),
            0,
        )
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje", corte=CORTE_FUTURO), 3
        )

    def test_el_corte_no_sobrevive_a_la_transaccion(self):
        resultado = self.pg.psql("\n".join([
            "begin;",
            *FIXTURES,
            claims_sql(CLAIMS_OPERADOR_SCL),
            corte_sql(CORTE),
            "set local role api_app;",
            "select count(*) from public.caso_busqueda;",
            "commit;",
            "begin;",
            claims_sql(CLAIMS_OPERADOR_SCL),
            "set local role api_app;",
            "select count(*) from public.caso_busqueda;",
            "rollback;",
            "begin;",
            "delete from public.caso_busqueda;",
            "delete from public.incidencia;",
            "delete from public.evento_escaneo;",
            "delete from public.conexion;",
            "delete from public.nodo;",
            "delete from public.equipaje;",
            "delete from public.vuelo;",
            "commit;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        # Con el corte fijado: la alerta local de SCL. Sin corte (reloj real,
        # noviembre de 2026) se ven las dos alertas locales de SCL del fixture
        # dentro de la ventana, y la de LIM sigue fuera del alcance del rol.
        self.assertEqual([linea for linea in resultado.salida.splitlines() if linea], ["1", "2"])


# -- 4. Confidencialidad de fila y columna por rol -------------------------


class PruebasPasajero(PermisosBase):
    def test_solo_lee_su_equipaje_y_sus_escaneos_al_corte(self):
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.equipaje"), 1)
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_1, "public.equipaje", "equipaje_id = 'BAG-000001'"), 1
        )
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_1, "public.equipaje", "equipaje_id = 'BAG-000002'"), 0
        )
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.evento_escaneo"), 1)
        self.assertEqual(
            self.contar(
                CLAIMS_PASAJERO_1,
                "public.evento_escaneo",
                "evento_id = 'EVT-0000002'",
            ),
            0,
        )

    def test_escaneos_posteriores_al_corte_no_se_ven(self):
        self.assertEqual(
            self.contar(
                CLAIMS_PASAJERO_1,
                "public.evento_escaneo",
                "fecha_hora_utc > '2026-07-01T17:36:00Z'::timestamptz",
            ),
            0,
        )
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_1, "public.evento_escaneo", corte=CORTE_2), 2
        )

    def test_solo_lee_los_vuelos_de_su_propio_equipaje(self):
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.vuelo"), 1)
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_1, "public.vuelo", "vuelo_id = 'VUE-0001'"), 1
        )
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_1, "public.vuelo", "vuelo_id = 'VUE-0002'"), 0
        )
        # El titular del vuelo LIM→SCL solo ve ese vuelo.
        self.assertEqual(
            self.contar(_claims(PASAJERO_4, "pasajero", "LIM"), "public.vuelo"), 1
        )
        self.assertEqual(
            self.contar(
                _claims(PASAJERO_4, "pasajero", "LIM"),
                "public.vuelo",
                "vuelo_id = 'VUE-0002'",
            ),
            1,
        )

    def test_lee_su_incidencia_solo_si_el_reporte_existe_al_corte(self):
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.incidencia_visible"), 0)
        self.assertEqual(
            self.contar(
                CLAIMS_PASAJERO_1,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00001'",
                corte=CORTE_3,
            ),
            1,
        )
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_1, "public.incidencia_visible", corte=CORTE_3), 1
        )
        self.assertEqual(
            self.contar(
                _claims(PASAJERO_3, "pasajero", "SCL"),
                "public.incidencia_visible",
                "incidencia_id = 'INC-00001'",
            ),
            0,
        )

    def test_su_incidencia_no_adelanta_una_resolucion_futura(self):
        # P2: guardada como RESUELTA, resuelta un segundo después del corte.
        self.assertEqual(
            self.leer(
                _claims(PASAJERO_2, "pasajero", "SCL"),
                "select estado_incidencia from public.incidencia_visible "
                "where incidencia_id = 'INC-00006';",
            ),
            ["EN_INVESTIGACION"],
        )
        self.assertEqual(
            self.leer(
                _claims(PASAJERO_2, "pasajero", "SCL"),
                "select estado_incidencia from public.incidencia_visible "
                "where incidencia_id = 'INC-00006';",
                corte="2026-07-01T17:36:01Z",
            ),
            ["RESUELTA"],
        )
        # P5: resuelta exactamente en el corte; el borde es inclusivo.
        self.assertEqual(
            self.leer(
                _claims(PASAJERO_5, "pasajero", "LIM"),
                "select estado_incidencia from public.incidencia_visible "
                "where incidencia_id = 'INC-00005';",
            ),
            ["RESUELTA"],
        )

    def test_equipaje_facturado_despues_del_corte_no_se_ve(self):
        self.assertEqual(
            self.contar(
                CLAIMS_PASAJERO_1,
                "public.equipaje",
                corte="2026-07-01T17:00:00Z",
            ),
            0,
        )

    def test_no_accede_a_la_rampa_ni_al_grafo(self):
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.caso_busqueda"), 0)
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.nodo"), 0)
        self.assertEqual(self.contar(CLAIMS_PASAJERO_1, "public.conexion"), 0)

    def test_un_equipaje_sin_titular_no_es_visible_al_pasajero(self):
        salida = self.pg.psql("\n".join([
            "begin;",
            *FIXTURES,
            "update public.equipaje set pasajero_id = null where equipaje_id = 'BAG-000001';",
            claims_sql(CLAIMS_PASAJERO_1),
            corte_sql(CORTE),
            "set local role api_app;",
            "select count(*) from public.equipaje;",
            "rollback;",
        ]))
        self.assertEqual(salida.codigo, 0, salida.error)
        self.assertEqual([l for l in salida.salida.splitlines() if l], ["0"])


class PruebasOperador(PermisosBase):
    def test_mismo_vuelo_scl_lim_antes_y_despues_del_corte(self):
        # Al corte: BAG-000001 (escaneo 17:29) y BAG-000003 (caso 17:34), no
        # BAG-000002 cuyo único escaneo en SCL es a las 20:10.
        self.assertEqual(self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje"), 2)
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje", "equipaje_id = 'BAG-000002'"), 0
        )
        # Con el corte de las 21:00 el mismo vuelo ya incluye a BAG-000002.
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje", corte=CORTE_2), 3
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.equipaje",
                "equipaje_id = 'BAG-000002'",
                corte=CORTE_2,
            ),
            1,
        )

    def test_caso_local_sin_escaneo_hace_visible_el_equipaje(self):
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje", "equipaje_id = 'BAG-000003'"), 1
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.evento_escaneo",
                "equipaje_id = 'BAG-000003'",
            ),
            0,
        )

    def test_excluye_equipajes_sin_actividad_en_su_aeropuerto(self):
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje", "equipaje_id = 'BAG-000004'"), 0
        )
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.equipaje", "equipaje_id = 'BAG-000005'"), 0
        )
        # El operador LIM ve esas dos por su actividad local previa al corte.
        self.assertEqual(self.contar(CLAIMS_OPERADOR_LIM, "public.equipaje"), 2)
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_LIM, "public.equipaje", "equipaje_id = 'BAG-000001'"
            ),
            0,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_LIM, "public.equipaje", "equipaje_id = 'BAG-000003'"
            ),
            0,
        )

    def test_ve_incidencias_locales_con_reporte_al_corte(self):
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00003'",
            ),
            1,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00001'",
            ),
            0,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00004'",
            ),
            0,
        )
        # INC-00006 es local (SCL01) y su reporte ya existe al corte.
        self.assertEqual(self.contar(CLAIMS_OPERADOR_SCL, "public.incidencia_visible"), 2)
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_LIM,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00004'",
            ),
            1,
        )
        self.assertEqual(self.contar(CLAIMS_OPERADOR_LIM, "public.incidencia_visible"), 2)

    def test_alertas_siguen_siendo_locales(self):
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL, "public.caso_busqueda", "caso_id = 'CAS-0003'"
            ),
            1,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL, "public.caso_busqueda", "caso_id = 'CAS-0005'"
            ),
            0,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL, "public.caso_busqueda", "caso_id = 'CAS-0002'"
            ),
            0,
        )
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "public.caso_busqueda", corte=CORTE_2), 2
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_LIM, "public.caso_busqueda", "caso_id = 'CAS-0005'"
            ),
            1,
        )
        self.assertEqual(self.contar(CLAIMS_OPERADOR_LIM, "public.caso_busqueda"), 1)

    def test_ve_su_grafo_y_su_historial_de_escaneos(self):
        self.assertEqual(self.contar(CLAIMS_OPERADOR_SCL, "public.nodo"), 2)
        self.assertEqual(self.contar(CLAIMS_OPERADOR_SCL, "public.conexion"), 1)
        self.assertEqual(self.contar(CLAIMS_OPERADOR_LIM, "public.nodo"), 2)
        self.assertEqual(self.contar(CLAIMS_OPERADOR_LIM, "public.conexion"), 1)
        self.assertEqual(self.contar(CLAIMS_OPERADOR_SCL, "public.evento_escaneo"), 1)
        self.assertEqual(self.contar(CLAIMS_OPERADOR_LIM, "public.evento_escaneo"), 2)

    def test_las_politicas_no_recurren_entre_tablas(self):
        salida = self.leer(
            CLAIMS_OPERADOR_SCL,
            "select count(*) from public.equipaje e "
            "join public.evento_escaneo ev using (equipaje_id);",
            "select count(*) from public.equipaje;",
            "select count(*) from public.evento_escaneo;",
            "select count(*) from public.caso_busqueda;",
        )
        # Una política recursiva abortaría la transacción; estas cuatro lecturas
        # encadenan equipaje, escaneos y alertas con RLS activa.
        self.assertEqual(salida, ["1", "2", "1", "1"])

    def test_no_lee_pii_ni_control_de_importacion(self):
        self.deniega_por_privilegio(
            CLAIMS_OPERADOR_SCL,
            "select pasajero_id from public.equipaje where equipaje_id = 'BAG-000001';",
        )
        self.deniega_por_privilegio(
            CLAIMS_OPERADOR_SCL, "select count(*) from public.lote_importacion;"
        )


# -- 4b. Detalle de incidencia: estado derivado al corte (regla T09) --------


class PruebasIncidenciaVisible(PermisosBase):
    """La vista no adelanta la resolución: estado derivado con borde inclusivo."""

    def test_resuelta_en_el_corte_es_inclusiva(self):
        for corte, esperado in (
            ("2026-07-01T17:35:59Z", "EN_INVESTIGACION"),
            (CORTE, "RESUELTA"),
            (CORTE_2, "RESUELTA"),
        ):
            salida = self.leer(
                CLAIMS_OPERADOR_LIM,
                "select estado_incidencia from public.incidencia_visible "
                "where incidencia_id = 'INC-00005';",
                corte=corte,
            )
            self.assertEqual(salida, [esperado], f"corte {corte}")

    def test_resuelta_despues_del_corte_sigue_en_investigacion(self):
        sentencia = (
            "select estado_incidencia from public.incidencia_visible "
            "where incidencia_id = 'INC-00006';"
        )
        self.assertEqual(self.leer(CLAIMS_OPERADOR_SCL, sentencia), ["EN_INVESTIGACION"])
        self.assertEqual(
            self.leer(CLAIMS_OPERADOR_SCL, sentencia, corte="2026-07-01T17:36:01Z"),
            ["RESUELTA"],
        )

    def test_incidencia_sin_resolucion_sigue_en_investigacion(self):
        self.assertEqual(
            self.leer(
                CLAIMS_OPERADOR_SCL,
                "select estado_incidencia from public.incidencia_visible "
                "where incidencia_id = 'INC-00003';",
                corte=CORTE_3,
            ),
            ["EN_INVESTIGACION"],
        )

    def test_la_vista_no_expone_la_fecha_de_resolucion(self):
        error = self.deniega(
            CLAIMS_OPERADOR_SCL,
            "select fecha_resolucion_utc from public.incidencia_visible;",
        )
        self.assertEqual(sqlstate(error), "42703")

    def test_conserva_los_guardas_de_reporte_y_localidad(self):
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00001'",
                corte=CORTE_2,
            ),
            0,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_LIM,
                "public.incidencia_visible",
                "incidencia_id = 'INC-00006'",
            ),
            0,
        )
        self.assertEqual(
            self.contar(CLAIMS_PRESENTADOR, "public.incidencia_visible"), 0
        )


class PruebasPresentador(PermisosBase):
    def test_lee_estado_y_alertas_de_ambos_aeropuertos_sin_pii(self):
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "public.equipaje"), 6)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "public.caso_busqueda"), 2)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "public.evento_escaneo"), 3)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "public.nodo"), 4)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "public.conexion"), 2)

    def test_no_recibe_el_detalle_de_incidencia(self):
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "public.incidencia_visible"), 0)
        self.deniega_por_privilegio(
            CLAIMS_PRESENTADOR,
            "select tipo_incidencia from public.incidencia where equipaje_id = 'BAG-000003';",
        )

    def test_no_lee_columnas_personales(self):
        self.deniega_por_privilegio(
            CLAIMS_PRESENTADOR,
            "select pasajero_id from public.equipaje where equipaje_id = 'BAG-000001';",
        )

    def test_la_vista_solo_expone_columnas_no_personales(self):
        columnas = set(self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'incidencia_visible'"
        ))
        self.assertEqual(columnas, COLUMNAS_INCIDENCIA_VISIBLE)

    def test_no_puede_mutar_y_no_deja_rastro(self):
        resultado = self.pg.psql("\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            *FIXTURES,
            "savepoint antes_de_la_sentencia;",
            claims_sql(CLAIMS_PRESENTADOR),
            corte_sql(CORTE),
            "set local role api_app;",
            "insert into public.lote_importacion (hash_sha256, archivo, filas) "
            "values (repeat('d', 64), 'datasets/base/vuelos.csv', 200);",
            "rollback to savepoint antes_de_la_sentencia;",
            "reset role;",
            "select count(*) from public.lote_importacion;",
            "select count(*) from public.equipaje;",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["0", "6"])

    def test_pasajero_no_puede_modificar_su_equipaje(self):
        resultado = self.pg.psql("\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            *FIXTURES,
            "savepoint antes_de_la_sentencia;",
            claims_sql(CLAIMS_PASAJERO_1),
            corte_sql(CORTE),
            "set local role api_app;",
            "update public.equipaje set tipo_equipaje = 'Especial' "
            "where equipaje_id = 'BAG-000001';",
            "rollback to savepoint antes_de_la_sentencia;",
            "reset role;",
            "select tipo_equipaje from public.equipaje where equipaje_id = 'BAG-000001';",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["Regular"])


# -- 5. Claims: origen, catálogo y vigencia --------------------------------


class PruebasClaims(PermisosBase):
    def test_sin_app_metadata_no_ve_nada(self):
        for tabla in ("public.equipaje", "public.evento_escaneo", "public.caso_busqueda",
                      "public.nodo", "public.conexion", "public.incidencia_visible"):
            self.assertEqual(self.contar(CLAIMS_SIN_APP_METADATA, tabla), 0, tabla)

    def test_sin_claims_no_ve_nada(self):
        for tabla in ("public.equipaje", "public.evento_escaneo", "public.caso_busqueda",
                      "public.nodo", "public.conexion", "public.incidencia_visible"):
            self.assertEqual(self.contar(None, tabla), 0, tabla)

    def test_rol_fuera_de_catalogo_no_ve_nada(self):
        for tabla in ("public.equipaje", "public.caso_busqueda", "public.nodo",
                      "public.conexion", "public.incidencia_visible"):
            self.assertEqual(self.contar(CLAIMS_ROL_FUERA_DE_CATALOGO, tabla), 0, tabla)

    def test_aeropuerto_fuera_de_catalogo_no_amplia_el_alcance(self):
        self.assertEqual(self.contar(CLAIMS_AEROPUERTO_FUERA_DE_CATALOGO, "public.equipaje"), 0)
        self.assertEqual(
            self.contar(CLAIMS_AEROPUERTO_FUERA_DE_CATALOGO, "public.caso_busqueda"), 0
        )

    def test_rol_solo_en_user_metadata_no_autoriza(self):
        self.assertEqual(self.contar(CLAIMS_ROL_SOLO_EN_USER_METADATA, "public.equipaje"), 0)
        self.assertEqual(
            self.contar(CLAIMS_ROL_SOLO_EN_USER_METADATA, "public.caso_busqueda"), 0
        )
        self.assertEqual(self.contar(CLAIMS_ROL_SOLO_EN_USER_METADATA, "public.nodo"), 0)

    def test_app_metadata_prevalece_sobre_user_metadata(self):
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_CON_USER_METADATA_OPERADOR, "public.equipaje"), 1
        )
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO_CON_USER_METADATA_OPERADOR, "public.caso_busqueda"), 0
        )

    def test_los_claims_no_sobreviven_a_la_transaccion(self):
        resultado = self.pg.psql("\n".join([
            "begin;",
            *FIXTURES,
            claims_sql(CLAIMS_OPERADOR_SCL),
            corte_sql(CORTE),
            "set local role api_app;",
            "select count(*) from public.equipaje;",
            "commit;",
            "begin;",
            "set local role api_app;",
            "select count(*) from public.equipaje;",
            "rollback;",
            # La prueba commitea fixtures para probar la vigencia transaccional de
            # los claims: se retiran al final para no contaminar las demás.
            "begin;",
            "delete from public.caso_busqueda;",
            "delete from public.incidencia;",
            "delete from public.evento_escaneo;",
            "delete from public.conexion;",
            "delete from public.nodo;",
            "delete from public.equipaje;",
            "delete from public.vuelo;",
            "commit;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["2", "0"])
        self.assertEqual(self.escalar("select count(*) from public.equipaje"), "0")


# -- 6. Conservación del comportamiento previo -----------------------------


class PruebasPreservacion(PermisosBase):
    """Lo que 001_esquema.sql ya garantizaba y esta unidad no debe perder."""

    def test_rls_sigue_activa_y_en_fallo_cerrado_sin_claims(self):
        sin_rls = set(self.filas(
            "select relname from pg_class "
            "where relnamespace = 'public'::regnamespace and relkind = 'r' "
            "and not relrowsecurity"
        ))
        self.assertEqual(sin_rls & TABLAS_PUBLICAS, set())
        self.assertEqual(self.contar(None, "public.equipaje"), 0)

    def test_rol_api_app_sigue_sin_login(self):
        self.assertEqual(
            self.escalar("select rolcanlogin::text from pg_roles where rolname = 'api_app'"),
            "false",
        )

    def test_el_importador_conserva_el_acceso_de_escritura(self):
        """service_role sigue pudiendo escribir: lo usa el importador (§8)."""
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', 'public.lote_importacion', "
                "'INSERT')::text || '|' || has_table_privilege('service_role', "
                "'public.equipaje', 'INSERT')::text"
            ),
            "true|true",
        )


_pg: PostgresLocal | None = None
_error_migracion: str = ""
_migraciones: dict[str, Resultado] = {}


def setUpModule() -> None:
    global _pg, _error_migracion, _migraciones
    try:
        _pg = PostgresLocal()
        _pg.iniciar()
        PermisosBase.pg = _pg
        # 001 crea el esquema; luego se simulan los privilegios por defecto del
        # proyecto Supabase y solo entonces se aplica 002 (el orden real).
        _migraciones.update(_pg.aplicar_migraciones(("001_esquema.sql",)))
        _migraciones["_simulacion_privilegios_por_defecto"] = _pg.simular_privilegios_por_defecto()
        _migraciones["_objetos_ajenos"] = _pg.crear_objetos_ajenos()
        _migraciones.update(_pg.aplicar_migraciones(("002_rls.sql",)))
    except unittest.SkipTest:
        raise
    except Exception as error:  # base no disponible
        _error_migracion = str(error)
        return
    base = _migraciones.get("001_esquema.sql")
    if base is not None and base.codigo != 0:
        _error_migracion = f"001_esquema.sql: {base.error.strip()}"
    elif _migraciones["_simulacion_privilegios_por_defecto"].codigo != 0:
        _error_migracion = (
            "simulación de privilegios por defecto: "
            f"{_migraciones['_simulacion_privilegios_por_defecto'].error.strip()}"
        )
    elif _migraciones["_objetos_ajenos"].codigo != 0:
        _error_migracion = (
            "objetos ajenos de regresión: "
            f"{_migraciones['_objetos_ajenos'].error.strip()}"
        )
    # Si falta o falla 002, las pruebas de comportamiento muestran el rojo solas.


def tearDownModule() -> None:
    if _pg is not None:
        _pg.detener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
