#!/usr/bin/env python3
"""Publicación observada del puntaje de riesgo (T16 · S7·S8).

Cubre la rebanada **local y acotada** que ``AGENT.md`` §6.1 exige para servir la
variante ``riesgo`` con ``disponible: true``: la fila del puntaje no es visible
hasta el ``COMMIT`` (``005_puntaje_riesgo.sql`` lo advierte: ``disponible_desde``
es solo una cota inferior), así que la disponibilidad necesita **evidencia
independiente y separable** de que un publicador confiable observó el puntaje
**ya comprometido**, con un instante del servidor tomado **después** de esa
observación. Esta unidad añade esa evidencia y la única lectura acotada del
detalle de puntaje (§5.4, §8).

Contrato que fijan las pruebas:

- ``public.puntaje_riesgo`` conserva sus diez columnas de ``005`` y recibe
  ``txid_insercion`` (``xid8``), el **identificador de la transacción de nivel
  superior** que insertó el puntaje. Lo captura un disparador ``BEFORE INSERT``
  con ``pg_current_xact_id()``: la base, no el escritor, decide el valor. La
  columna es **nula** en filas anteriores a esta migración y esas filas **no
  son publicables** (fallo cerrado), sin reescribirlas ni inventarles el dato.
- ``public.publicacion_puntaje_riesgo`` guarda una fila por par
  ``(equipaje_id, vuelo_id)``: la prueba de transacción observada
  (``txid_insercion_puntaje``) y ``observado_en``, el instante real
  (``clock_timestamp()``) del INSERT de la evidencia. Es **append-only** y su
  ``INSERT`` lo valida un disparador: exige que el puntaje exista, que traiga
  prueba de transacción, y que esa transacción de nivel superior **no** sea la
  del publicador. Como la fila del puntaje solo es visible para otra transacción
  si su ``COMMIT`` ocurrió antes, la observación con un ``xid`` distinto prueba
  que el puntaje ya estaba confirmado; el instante se toma después de esa
  lectura, en la misma ejecución del disparador.
  Ese instante **no** prueba publicación HTTP: prueba que un proceso de base de
  datos con privilegio de escritura observó la fila comprometida.
- ``public.riesgo_publicado_alerta(p_alerta_id text)`` es la **única** capacidad
  de lectura: ``SECURITY DEFINER`` con ``search_path`` fijo a ``pg_catalog`` y
  sólo ``EXECUTE`` para ``api_app``. Devuelve la variante ``disponible: true``
  de §5.4 o ``NULL``; nunca lanza por datos. Exige, en una sola consulta, rol
  ``operador`` con aeropuerto válido del catálogo, alerta **visible** al corte
  de la transacción y de ese aeropuerto, **igualdad explícita del par**
  ``(equipaje_id, vuelo_id)`` de la alerta y del puntaje, procedencia held-out
  (``SVM-RBF-C0.1``, ``prueba``, ``LOTE_OFFLINE``), prueba de transacción
  presente, ``corte_utc <= fecha_alerta_utc`` y
  ``observado_en <= fecha_alerta_utc``. ``pasajero``, ``presentador``, roles
  fuera del catálogo, ``user_metadata`` y aeropuertos inválidos reciben
  ``NULL``: no hay oráculo de existencia.
- La tabla del puntaje y la de evidencia **no** reciben privilegios para
  ``api_app`` (ni de tabla ni de consulta de puntajes); sólo la función.

Las pruebas son **sintéticas** y viven solo en el Postgres desechable: no se lee
``datasets/``, no se ejecuta inferencia y no se carga ningún puntaje real.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/riesgo_publicacion_db -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito.
"""

from __future__ import annotations

import itertools
import json
import re
import unittest

from pg_local import (
    MIGRACIONES_PREVIAS,
    MIGRACION_PUBLICACION,
    PostgresLocal,
)

# -- Contrato local de la evidencia ----------------------------------------

MODELO = "SVM-RBF-C0.1"
VERSION = "v1.0.0"
PROCEDENCIA = "LOTE_OFFLINE"
PARTICION = "prueba"

COLUMNAS_PUNTAJE = [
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
    "txid_insercion",
]

COLUMNAS_PUBLICACION = [
    "equipaje_id",
    "vuelo_id",
    "txid_insercion_puntaje",
    "observado_en",
]

SQLSTATE_CHECK = "23514"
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

#: Checks que 005 fija sobre el puntaje y que esta unidad no debe alterar.
CHECKS_PUNTAJE_005 = {
    "puntaje_riesgo_margen_finito",
    "puntaje_riesgo_umbral_finito",
    "puntaje_riesgo_corte_finito",
    "puntaje_riesgo_modelo_catalogo",
    "puntaje_riesgo_version_formato",
    "puntaje_riesgo_procedencia_catalogo",
    "puntaje_riesgo_particion_prueba",
    "puntaje_riesgo_disponibilidad_evidenciada",
}


# -- Claims como los fija el router (§8) -----------------------------------

_SUB = "99999999-9999-4999-8999-999999999999"
_SIN_VALOR = object()


def claims(rol: str | None = None, aeropuerto: object = _SIN_VALOR) -> dict:
    """Claims de ``app_metadata`` (nunca ``user_metadata``)."""
    metadatos: dict[str, object] = {}
    if rol is not None:
        metadatos["rol"] = rol
    if aeropuerto is not _SIN_VALOR:
        metadatos["aeropuerto"] = aeropuerto
    return {"sub": _SUB, "app_metadata": metadatos}


OPERADOR_SCL = claims("operador", "SCL")
OPERADOR_LIM = claims("operador", "LIM")
OPERADOR_SIN_AEROPUERTO = claims("operador")
OPERADOR_AEROPUERTO_INVALIDO = claims("operador", "EZE")
PASAJERO = claims("pasajero", "SCL")
PRESENTADOR = claims("presentador", "SCL")
ROL_DESCONOCIDO = claims("auditor", "SCL")
SOLO_USER_METADATA = {
    "sub": _SUB,
    "user_metadata": {"rol": "operador", "aeropuerto": "SCL"},
}


def _claims_sql(valor: dict | None) -> str:
    """Fija ``request.jwt.claims`` solo para la transacción, como el API (§8)."""
    carga = "" if valor is None else json.dumps(valor, separators=(",", ":"))
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def _corte_sql(valor: str) -> str:
    return (
        "do $corte$ begin perform set_config('request.corte_utc', "
        f"$valor${valor}$valor$, true); end $corte$;"
    )


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


# -- Builders de SQL --------------------------------------------------------


def _fixtures_base() -> str:
    """Nodos de ambos aeropuertos: los casos de búsqueda los exigen."""
    return """
    begin;
    insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) values
        ('SCL01', 'SCL', 'Check-in', 10.00, 10.00),
        ('SCL02', 'SCL', 'Faja de entrega', 40.00, 25.00),
        ('LIM01', 'LIM', 'Check-in', 12.00, 12.00),
        ('LIM02', 'LIM', 'Faja de entrega', 44.00, 28.00)
    on conflict (nodo_id) do nothing;
    commit;
    """


def _sql_par(vuelo_id: str, equipaje_id: str) -> str:
    """Un vuelo y un equipaje sintéticos: el par que el puntaje exige."""
    return f"""
    begin;
    insert into public.vuelo (
        vuelo_id, fecha_operacion, origen, destino,
        salida_programada_utc, salida_real_utc,
        llegada_programada_utc, llegada_real_utc,
        retraso_salida_min, retraso_llegada_min, cantidad_equipajes)
    values ({_literal(vuelo_id)}, '2026-07-01', 'SCL', 'LIM',
            '2026-07-01T10:00:00Z', '2026-07-01T10:05:00Z',
            '2026-07-01T15:00:00Z', '2026-07-01T15:05:00Z', 0, 5, 1);
    insert into public.equipaje (
        equipaje_id, vuelo_id, pasajero_id, fecha_checkin_utc,
        anticipacion_checkin_min, peso_kg, tipo_equipaje)
    values ({_literal(equipaje_id)}, {_literal(vuelo_id)}, null,
            '2026-07-01T07:00:00Z', 120, 18.50, 'BODEGA');
    commit;
    """


def _sql_puntaje(
    equipaje_id: str,
    vuelo_id: str,
    *,
    puntaje: str = "0.75",
    umbral: str = "0.50",
    corte_utc: str = "now() - interval '2 hours'",
    modelo: str = MODELO,
    version_modelo: str = VERSION,
    procedencia: str = PROCEDENCIA,
    particion: str = PARTICION,
    txid_insercion: str | None = None,
) -> str:
    """``INSERT`` del lote offline; nunca declara ``disponible_desde``."""
    columnas = [
        "equipaje_id", "vuelo_id", "puntaje", "umbral",
        "modelo", "version_modelo", "procedencia", "particion", "corte_utc",
    ]
    valores = [
        _literal(equipaje_id), _literal(vuelo_id), puntaje, umbral,
        _literal(modelo), _literal(version_modelo),
        _literal(procedencia), _literal(particion), corte_utc,
    ]
    if txid_insercion is not None:
        columnas.append("txid_insercion")
        valores.append(txid_insercion)
    return (
        f"insert into public.puntaje_riesgo ({', '.join(columnas)}) "
        f"values ({', '.join(valores)});"
    )


def _sql_publicacion(
    equipaje_id: str,
    vuelo_id: str,
    *,
    observado_en: str | None = None,
    txid_insercion_puntaje: str | None = None,
) -> str:
    """Observación del publicador: solo el par; el resto lo fija la base."""
    columnas = ["equipaje_id", "vuelo_id"]
    valores = [_literal(equipaje_id), _literal(vuelo_id)]
    if observado_en is not None:
        columnas.append("observado_en")
        valores.append(observado_en)
    if txid_insercion_puntaje is not None:
        columnas.append("txid_insercion_puntaje")
        valores.append(txid_insercion_puntaje)
    return (
        f"insert into public.publicacion_puntaje_riesgo ({', '.join(columnas)}) "
        f"values ({', '.join(valores)});"
    )


def _sql_caso_alerta(
    caso_id: str,
    alerta_id: str,
    equipaje_id: str,
    vuelo_id: str,
    *,
    fecha_expr: str,
    aeropuerto: str = "SCL",
    prioridad: str = "ALTA",
) -> str:
    """Caso y alerta con la misma ``fecha_alerta_utc`` (FK compuesta de 003)."""
    ultimo_nodo = f"{aeropuerto}01"
    nodo_objetivo = f"{aeropuerto}02"
    return f"""
    begin;
    insert into public.caso_busqueda (
        caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso)
    values (
        {_literal(caso_id)}, {_literal(equipaje_id)}, {_literal(vuelo_id)},
        {fecha_expr}, {_literal(aeropuerto)}, 'ENTREGA_NO_CONFIRMADA',
        {_literal(ultimo_nodo)}, {_literal(nodo_objetivo)}, 'ABIERTO');
    insert into public.alerta (
        alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, prioridad,
        estado_alerta, origen_alerta)
    values (
        {_literal(alerta_id)}, {_literal(caso_id)}, {_literal(equipaje_id)},
        {_literal(vuelo_id)}, {fecha_expr}, {_literal(aeropuerto)},
        'ENTREGA_NO_CONFIRMADA', {_literal(ultimo_nodo)},
        {_literal(nodo_objetivo)}, {_literal(prioridad)}, 'PENDIENTE_REVISION',
        'PRUEBA');
    commit;
    """


# -- Base de las pruebas ---------------------------------------------------


class BasePublicacion(unittest.TestCase):
    """Postgres desechable compartido y utilidades de la unidad."""

    pg: PostgresLocal
    _pares = itertools.count(1)
    _alertas = itertools.count(1)

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    # -- consultas --------------------------------------------------------
    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def filas(self, sql: str) -> list[str]:
        return self.pg.filas(sql)

    def mapa(self, sql: str) -> dict[str, str]:
        return {n: d for n, d in (linea.split("|", 1) for linea in self.filas(sql))}

    # -- bloques transaccionales ------------------------------------------
    def bloque(
        self,
        *sentencias: str,
        rol: str | None = None,
        claims_valor: dict | None = None,
        corte: str | None = None,
        confirmar: bool = False,
    ):
        lineas = ["\\set VERBOSITY verbose", "begin;"]
        if claims_valor is not _SIN_VALOR:
            lineas.append(_claims_sql(claims_valor))
        if corte is not None:
            lineas.append(_corte_sql(corte))
        if rol is not None:
            lineas.append(f"set local role {rol};")
        lineas += list(sentencias)
        lineas.append("commit;" if confirmar else "rollback;")
        return self.pg.psql("\n".join(lineas))

    def exito(self, *sentencias: str, **opciones) -> list[str]:
        resultado = self.bloque(*sentencias, **opciones)
        self.assertEqual(resultado.codigo, 0, resultado.error)
        return [linea for linea in resultado.salida.splitlines() if linea != ""]

    def intentar(
        self,
        *sentencias: str,
        previas: tuple[str, ...] = (),
        rol: str | None = "service_role",
        despues: tuple[str, ...] | None = None,
    ) -> tuple[str, list[str]]:
        """Intenta sentencias que deben fallar y comprueba que no dejan rastro."""
        if despues is None:
            despues = ("select count(*) from public.publicacion_puntaje_riesgo;",)
        lineas = [
            "\\set VERBOSITY verbose",
            "\\set ON_ERROR_STOP off",
            "begin;",
        ]
        if rol is not None:
            lineas.append(f"set local role {rol};")
        lineas += list(previas)
        lineas.append("savepoint antes_de_la_sentencia;")
        lineas += list(sentencias)
        lineas.append("rollback to savepoint antes_de_la_sentencia;")
        lineas += list(despues)
        lineas.append("rollback;")
        resultado = self.pg.psql("\n".join(lineas))
        return resultado.error, [l for l in resultado.salida.splitlines() if l != ""]

    # -- fixtures sintéticos ---------------------------------------------
    def crear_par(self) -> tuple[str, str]:
        n = next(self._pares)
        vuelo_id, equipaje_id = f"VUE-{9000 + n}", f"BAG-{900000 + n}"
        resultado = self.pg.psql(_sql_par(vuelo_id, equipaje_id))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        return equipaje_id, vuelo_id

    def publicar(
        self,
        *,
        puntaje: str = "0.75",
        umbral: str = "0.50",
        corte_utc: str = "now() - interval '2 hours'",
        equipaje_id: str | None = None,
        vuelo_id: str | None = None,
    ) -> tuple[str, str, str]:
        """Puntaje en una transacción y observación confirmada en otra."""
        if equipaje_id is None or vuelo_id is None:
            equipaje_id, vuelo_id = self.crear_par()
        insertado = self.bloque(
            _sql_puntaje(
                equipaje_id,
                vuelo_id,
                puntaje=puntaje,
                umbral=umbral,
                corte_utc=corte_utc,
            ),
            rol="service_role",
            confirmar=True,
        )
        self.assertEqual(insertado.codigo, 0, insertado.error)
        observado = self.bloque(
            _sql_publicacion(equipaje_id, vuelo_id),
            rol="service_role",
            confirmar=True,
        )
        self.assertEqual(observado.codigo, 0, observado.error)
        return equipaje_id, vuelo_id, self._observado_en(equipaje_id, vuelo_id)

    def _observado_en(self, equipaje_id: str, vuelo_id: str) -> str:
        return self.escalar(
            "select to_char(observado_en at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
            "from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)} "
            f"and vuelo_id = {_literal(vuelo_id)}"
        )

    def fecha_observada(
        self, equipaje_id: str, vuelo_id: str, ajuste: str = "+ interval '1 microsecond'"
    ) -> str:
        """``observado_en`` con un desplazamiento, sin salir del SQL."""
        return (
            f"(select pb.observado_en {ajuste} "
            "from public.publicacion_puntaje_riesgo pb "
            f"where pb.equipaje_id = {_literal(equipaje_id)} "
            f"and pb.vuelo_id = {_literal(vuelo_id)})"
        )

    def _contar_evidencia_sql(self, equipaje_id: str) -> str:
        return (
            "select count(*) from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)};"
        )

    def contar_publicacion(self, equipaje_id: str) -> str:
        return self.escalar(self._contar_evidencia_sql(equipaje_id))

    def crear_caso_alerta(
        self,
        equipaje_id: str,
        vuelo_id: str,
        fecha_expr: str,
        *,
        aeropuerto: str = "SCL",
        prioridad: str = "ALTA",
    ) -> str:
        n = next(self._alertas)
        caso_id, alerta_id = f"CAS-{90000 + n}", f"ALT-{90000 + n}"
        resultado = self.pg.psql(
            _sql_caso_alerta(
                caso_id,
                alerta_id,
                equipaje_id,
                vuelo_id,
                fecha_expr=fecha_expr,
                aeropuerto=aeropuerto,
                prioridad=prioridad,
            )
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        return alerta_id

    # -- lector acotado ---------------------------------------------------
    def leer(self, alerta_id: str, *, claims_valor: dict | None, corte: str | None = None):
        return self.leer_sql(
            f"select public.riesgo_publicado_alerta({_literal(alerta_id)});",
            claims_valor=claims_valor,
            corte=corte,
        )

    def leer_sql(self, sentencia: str, *, claims_valor: dict | None, corte: str | None = None):
        resultado = self.bloque(
            sentencia, rol="api_app", claims_valor=claims_valor, corte=corte
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        texto = resultado.salida.strip()
        return json.loads(texto) if texto else None


# -- Inventario del esquema ------------------------------------------------


class PruebasInventario(BasePublicacion):
    def test_puntaje_conserva_sus_columnas_y_agrega_la_prueba_de_transaccion(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
            "order by ordinal_position"
        )
        self.assertEqual(columnas, COLUMNAS_PUNTAJE)
        self.assertEqual(
            self.escalar(
                "select udt_name from information_schema.columns "
                "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
                "and column_name = 'txid_insercion'"
            ),
            "xid8",
        )

    def test_la_prueba_de_transaccion_es_nula_en_filas_anteriores(self):
        # Sin `NOT NULL` ni `default`: las filas previas a 007 quedan en NULL y
        # el lector y el publicador las rechazan (fallo cerrado), en vez de
        # impedir la migración o inventarles una transacción.
        self.assertEqual(
            self.escalar(
                "select is_nullable || '|' || coalesce(column_default, '<sin default>') "
                "from information_schema.columns "
                "where table_schema = 'public' and table_name = 'puntaje_riesgo' "
                "and column_name = 'txid_insercion'"
            ),
            "YES|<sin default>",
        )

    def test_la_evidencia_tiene_solo_el_par_y_los_dos_datos_de_la_base(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'publicacion_puntaje_riesgo' "
            "order by ordinal_position"
        )
        self.assertEqual(columnas, COLUMNAS_PUBLICACION)
        self.assertEqual(
            self.filas(
                "select column_name || '|' || is_nullable || '|' "
                "|| coalesce(column_default, '<sin default>') "
                "from information_schema.columns "
                "where table_schema = 'public' "
                "and table_name = 'publicacion_puntaje_riesgo' "
                "and column_name in ('txid_insercion_puntaje', 'observado_en') "
                "order by column_name"
            ),
            ["observado_en|NO|<sin default>", "txid_insercion_puntaje|NO|<sin default>"],
        )

    def test_la_evidencia_es_unica_por_par_y_referencia_al_puntaje(self):
        self.assertEqual(
            self.escalar(
                "select pg_get_constraintdef(oid) from pg_constraint "
                "where conrelid = 'public.publicacion_puntaje_riesgo'::regclass "
                "and conname = 'publicacion_puntaje_riesgo_pk'"
            ),
            "PRIMARY KEY (equipaje_id, vuelo_id)",
        )
        definicion = self.escalar(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.publicacion_puntaje_riesgo'::regclass "
            "and conname = 'publicacion_puntaje_riesgo_fk'"
        )
        self.assertIn(
            "FOREIGN KEY (equipaje_id, vuelo_id) "
            "REFERENCES puntaje_riesgo(equipaje_id, vuelo_id)",
            definicion,
        )
        self.assertEqual(
            self.escalar(
                "select confdeltype::text || '|' || confupdtype::text "
                "from pg_constraint "
                "where conrelid = 'public.publicacion_puntaje_riesgo'::regclass "
                "and conname = 'publicacion_puntaje_riesgo_fk'"
            ),
            "a|a",
        )

    def test_registra_y_protege_la_evidencia_con_disparadores(self):
        disparadores = self.mapa(
            "select tgname, pg_get_triggerdef(oid) from pg_trigger "
            "where tgrelid = 'public.publicacion_puntaje_riesgo'::regclass "
            "and not tgisinternal"
        )
        self.assertEqual(
            set(disparadores),
            {
                "publicacion_puntaje_riesgo_registrada",
                "publicacion_puntaje_riesgo_append_only",
            },
        )
        self.assertIn("BEFORE INSERT", disparadores["publicacion_puntaje_riesgo_registrada"])
        self.assertIn(
            "registrar_publicacion_puntaje()",
            disparadores["publicacion_puntaje_riesgo_registrada"],
        )
        self.assertIn("UPDATE", disparadores["publicacion_puntaje_riesgo_append_only"])
        self.assertIn("DELETE", disparadores["publicacion_puntaje_riesgo_append_only"])
        self.assertIn(
            "proteger_publicacion_puntaje()",
            disparadores["publicacion_puntaje_riesgo_append_only"],
        )
        # El puntaje conserva su registro de disponibilidad y su append-only.
        puntaje = self.mapa(
            "select tgname, pg_get_triggerdef(oid) from pg_trigger "
            "where tgrelid = 'public.puntaje_riesgo'::regclass and not tgisinternal"
        )
        self.assertEqual(
            set(puntaje),
            {
                "puntaje_riesgo_disponibilidad_registrada",
                "puntaje_riesgo_append_only",
                "puntaje_riesgo_transaccion_registrada",
            },
        )
        self.assertIn(
            "registrar_transaccion_puntaje()",
            puntaje["puntaje_riesgo_transaccion_registrada"],
        )
        self.assertIn("BEFORE INSERT", puntaje["puntaje_riesgo_transaccion_registrada"])

    def test_rls_activa_sin_politicas_en_las_dos_tablas(self):
        self.assertEqual(
            self.escalar(
                "select relrowsecurity::text from pg_class "
                "where oid in ('public.puntaje_riesgo'::regclass, "
                "'public.publicacion_puntaje_riesgo'::regclass) "
                "order by relname"
            ),
            "true\ntrue",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies where schemaname = 'public' "
                "and tablename in ('puntaje_riesgo', 'publicacion_puntaje_riesgo')"
            ),
            "0",
        )

    def test_las_funciones_nuevas_son_security_definer_con_search_path_fijo(self):
        definiciones = self.mapa(
            "select proname, prosecdef::text || '|' || provolatile::text || '|' "
            "|| coalesce(array_to_string(proconfig, ','), '') "
            "from pg_proc where pronamespace = 'public'::regnamespace "
            "and proname in ('registrar_transaccion_puntaje', "
            "'registrar_publicacion_puntaje', 'proteger_publicacion_puntaje', "
            "'riesgo_publicado_alerta')"
        )
        for nombre in (
            "registrar_transaccion_puntaje",
            "registrar_publicacion_puntaje",
            "proteger_publicacion_puntaje",
        ):
            # `proteger_*` no necesita leer otras tablas; se comprueba la
            # propiedad que importa: nadie puede secuestrar su `search_path`.
            self.assertIn("search_path=pg_catalog", definiciones[nombre], nombre)
        for nombre in (
            "registrar_transaccion_puntaje",
            "registrar_publicacion_puntaje",
            "riesgo_publicado_alerta",
        ):
            self.assertTrue(
                definiciones[nombre].startswith("true|"),
                f"{nombre} debe ser SECURITY DEFINER: {definiciones[nombre]}",
            )
        self.assertEqual(definiciones["riesgo_publicado_alerta"].split("|")[1], "s")

    def test_el_lector_es_la_unica_capacidad_y_verifica_las_guardas(self):
        cuerpo = self.escalar(
            "select pg_get_functiondef(p.oid) from pg_proc p "
            "where p.pronamespace = 'public'::regnamespace "
            "and p.proname = 'riesgo_publicado_alerta'"
        )
        cuerpo_normalizado = " ".join(cuerpo.split())
        for guarda in (
            "p_alerta_id",
            "'operador'",
            "seguridad.rol()",
            "seguridad.aeropuerto()",
            "seguridad.corte_utc()",
            "fecha_alerta_utc <= seguridad.corte_utc()",
            "aeropuerto = v_aeropuerto",
            "p.equipaje_id = v_alerta.equipaje_id",
            "p.vuelo_id = v_alerta.vuelo_id",
            "SVM-RBF-C0.1",
            "LOTE_OFFLINE",
            "p.txid_insercion is not null",
            "p.corte_utc <= v_alerta.fecha_alerta_utc",
            "pb.observado_en <= v_alerta.fecha_alerta_utc",
            "pb.txid_insercion_puntaje = p.txid_insercion",
        ):
            self.assertIn(guarda, cuerpo_normalizado, guarda)

    def test_acl_minima_sin_tablas_para_el_api(self):
        self.assertEqual(
            self.filas(
                "select r.rolname || '|' || t.relname || '|' "
                "|| has_table_privilege(r.rolname, t.oid, "
                "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')::text "
                "from pg_roles r cross join pg_class t "
                "where r.rolname in ('api_app', 'anon', 'authenticated') "
                "and t.oid in ('public.puntaje_riesgo'::regclass, "
                "'public.publicacion_puntaje_riesgo'::regclass) "
                "order by r.rolname, t.relname"
            ),
            [
                "anon|publicacion_puntaje_riesgo|false",
                "anon|puntaje_riesgo|false",
                "api_app|publicacion_puntaje_riesgo|false",
                "api_app|puntaje_riesgo|false",
                "authenticated|publicacion_puntaje_riesgo|false",
                "authenticated|puntaje_riesgo|false",
            ],
        )
        self.assertEqual(
            self.escalar(
                "select has_function_privilege('api_app', "
                "'public.riesgo_publicado_alerta(text)', 'EXECUTE')::text || '|' "
                "|| has_function_privilege('anon', "
                "'public.riesgo_publicado_alerta(text)', 'EXECUTE')::text || '|' "
                "|| has_function_privilege('authenticated', "
                "'public.riesgo_publicado_alerta(text)', 'EXECUTE')::text || '|' "
                "|| has_function_privilege('service_role', "
                "'public.riesgo_publicado_alerta(text)', 'EXECUTE')::text"
            ),
            "true|false|false|false",
        )
        # Sin concesión a PUBLIC: la ACL efectiva de las funciones no incluye
        # EXECUTE para el pseudo-rol público (grantee 0).
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_proc p, "
                "aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
                "where p.pronamespace = 'public'::regnamespace "
                "and p.proname in ('registrar_transaccion_puntaje', "
                "'registrar_publicacion_puntaje', 'proteger_publicacion_puntaje', "
                "'riesgo_publicado_alerta') "
                "and a.grantee = 0 and a.privilege_type = 'EXECUTE'"
            ),
            "0",
        )
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', "
                "'public.publicacion_puntaje_riesgo', 'SELECT')::text || '|' "
                "|| has_table_privilege('service_role', "
                "'public.publicacion_puntaje_riesgo', 'INSERT')::text || '|' "
                "|| has_table_privilege('service_role', "
                "'public.publicacion_puntaje_riesgo', 'UPDATE')::text"
            ),
            "true|true|false",
        )


class PruebasArranqueVacio(BasePublicacion):
    """La migración no carga puntajes ni evidencia (comprobado al arrancar)."""

    def test_la_migracion_nace_sin_puntajes_ni_publicaciones(self):
        self.assertEqual(_vacio_inicial, "0|0")

    def test_el_sql_no_contiene_cargas_de_puntajes(self):
        ruta = MIGRACION_PUBLICACION.read_text(encoding="utf-8")
        sentencias = " ".join(
            linea.strip()
            for linea in ruta.splitlines()
            if not linea.strip().startswith("--")
        ).lower()
        self.assertNotIn("insert into public.puntaje_riesgo", sentencias)
        self.assertNotIn("insert into public.publicacion_puntaje_riesgo values", sentencias)
        self.assertNotIn("copy ", sentencias)


# -- Publicación: prueba de transacción y observación ----------------------


class PruebasPublicacion(BasePublicacion):
    def test_rechaza_observar_en_la_misma_transaccion_de_nivel_superior(self):
        equipaje_id, vuelo_id = self.crear_par()
        error, salidas = self.intentar(
            _sql_publicacion(equipaje_id, vuelo_id),
            previas=(_sql_puntaje(equipaje_id, vuelo_id),),
            despues=(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)};",
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)};",
            ),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["1", "0"])

    def test_rechaza_observar_desde_una_subtransaccion_de_la_misma_transaccion(self):
        equipaje_id, vuelo_id = self.crear_par()
        resultado = self.pg.psql("\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            "set local role service_role;",
            "savepoint sub;",
            _sql_puntaje(equipaje_id, vuelo_id),
            "release savepoint sub;",
            _sql_publicacion(equipaje_id, vuelo_id),
            "select count(*) from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)};",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_CHECK)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], [])

    def test_publica_la_observacion_de_un_puntaje_ya_confirmado(self):
        equipaje_id, vuelo_id = self.crear_par()
        # Transacción 1: el lote offline inserta el puntaje.
        insertado = self.bloque(
            _sql_puntaje(equipaje_id, vuelo_id), rol="service_role", confirmar=True
        )
        self.assertEqual(insertado.codigo, 0, insertado.error)
        # Transacción 2: otra transacción de nivel superior observa la fila, que
        # solo es visible porque la primera ya confirmó.
        observado = self.bloque(
            _sql_publicacion(equipaje_id, vuelo_id), rol="service_role", confirmar=True
        )
        self.assertEqual(observado.codigo, 0, observado.error)
        self.assertEqual(
            self.filas(
                "select (pb.txid_insercion_puntaje = p.txid_insercion)::text || '|' "
                "|| (pb.observado_en >= p.disponible_desde)::text || '|' "
                "|| (pb.observado_en <= clock_timestamp())::text "
                "from public.publicacion_puntaje_riesgo pb "
                "join public.puntaje_riesgo p using (equipaje_id, vuelo_id) "
                f"where pb.equipaje_id = {_literal(equipaje_id)} "
                f"and pb.vuelo_id = {_literal(vuelo_id)}"
            ),
            ["true|true|true"],
        )

    def test_la_observacion_no_se_puede_retroceder_ni_declararla(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.assertEqual(
            self.bloque(
                _sql_puntaje(equipaje_id, vuelo_id), rol="service_role", confirmar=True
            ).codigo,
            0,
        )
        resultado = self.bloque(
            _sql_publicacion(
                equipaje_id,
                vuelo_id,
                observado_en="'2000-01-01T00:00:00Z'",
                txid_insercion_puntaje="'1'::xid8",
            ),
            rol="service_role",
            confirmar=True,
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual(
            self.filas(
                "select (pb.observado_en > now() - interval '1 hour')::text || '|' "
                "|| (pb.observado_en > '2020-01-01T00:00:00Z')::text || '|' "
                "|| (pb.txid_insercion_puntaje = p.txid_insercion)::text || '|' "
                "|| (pb.txid_insercion_puntaje <> '1'::xid8)::text "
                "from public.publicacion_puntaje_riesgo pb "
                "join public.puntaje_riesgo p using (equipaje_id, vuelo_id) "
                f"where pb.equipaje_id = {_literal(equipaje_id)} "
                f"and pb.vuelo_id = {_literal(vuelo_id)}"
            ),
            ["true|true|true|true"],
        )

    def test_la_transaccion_del_puntaje_la_registra_la_base(self):
        equipaje_id, vuelo_id = self.crear_par()
        salidas = self.exito(
            _sql_puntaje(equipaje_id, vuelo_id, txid_insercion="'1'::xid8"),
            "select (txid_insercion = pg_current_xact_id())::text || '|' "
            "|| (txid_insercion <> '1'::xid8)::text from public.puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)};",
        )
        self.assertEqual(salidas, ["true|true"])

    def test_no_publica_un_puntaje_anterior_sin_prueba_de_transaccion(self):
        equipaje_id, vuelo_id = self.crear_par()
        # Simula una fila anterior a 007: el disparador que captura la
        # transacción no existía, así que `txid_insercion` queda en NULL.
        self.pg.psql(
            "alter table public.puntaje_riesgo "
            "disable trigger puntaje_riesgo_transaccion_registrada;"
        )
        try:
            heredado = self.bloque(
                _sql_puntaje(equipaje_id, vuelo_id), rol="service_role", confirmar=True
            )
            self.assertEqual(heredado.codigo, 0, heredado.error)
        finally:
            self.pg.psql(
                "alter table public.puntaje_riesgo "
                "enable trigger puntaje_riesgo_transaccion_registrada;"
            )
        self.assertEqual(
            self.escalar(
                "select coalesce(txid_insercion::text, '<null>') "
                "from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)}"
            ),
            "<null>",
        )
        error, salidas = self.intentar(
            _sql_publicacion(equipaje_id, vuelo_id),
            despues=(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)};",
            ),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["0"])

    def test_no_duplica_la_evidencia_del_mismo_par(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        error, salidas = self.intentar(
            _sql_publicacion(equipaje_id, vuelo_id),
            despues=(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)};",
            ),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_UNICA)
        self.assertEqual(salidas, ["1"])

    def test_la_evidencia_exige_un_puntaje_existente(self):
        equipaje_id, vuelo_id = self.crear_par()
        error, salidas = self.intentar(
            _sql_publicacion(equipaje_id, vuelo_id),
            despues=(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)};",
            ),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_FK)
        self.assertEqual(salidas, ["0"])


# -- Lector acotado por alerta --------------------------------------------


class PruebasLectorRiesgo(BasePublicacion):
    def test_entrega_la_variante_disponible_del_par_autorizado(self):
        equipaje_id, vuelo_id, _ = self.publicar(puntaje="0.75", umbral="0.50")
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, self.fecha_observada(equipaje_id, vuelo_id)
        )
        datos = self.leer(alerta_id, claims_valor=OPERADOR_SCL)
        self.assertEqual(
            set(datos),
            {"disponible", "puntaje", "umbral", "supera_umbral", "modelo", "corte_utc"},
        )
        self.assertEqual(
            datos,
            {
                "disponible": True,
                "puntaje": 0.75,
                "umbral": 0.5,
                "supera_umbral": True,
                "modelo": MODELO,
                "corte_utc": self.escalar(
                    "select to_char(corte_utc at time zone 'UTC', "
                    "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') from public.puntaje_riesgo "
                    f"where equipaje_id = {_literal(equipaje_id)}"
                ),
            },
        )

    def test_informa_supera_umbral_como_comparacion_inclusiva(self):
        equipaje_id, vuelo_id, _ = self.publicar(puntaje="-0.25", umbral="-0.25")
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, self.fecha_observada(equipaje_id, vuelo_id)
        )
        datos = self.leer(alerta_id, claims_valor=OPERADOR_SCL)
        self.assertIsNotNone(datos)
        self.assertTrue(datos["supera_umbral"])

    def test_no_expone_el_riesgo_a_roles_sin_permiso(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, self.fecha_observada(equipaje_id, vuelo_id)
        )
        for claims_valor in (
            PASAJERO,
            PRESENTADOR,
            ROL_DESCONOCIDO,
            OPERADOR_SIN_AEROPUERTO,
            OPERADOR_AEROPUERTO_INVALIDO,
            SOLO_USER_METADATA,
            None,
        ):
            with self.subTest(claims=claims_valor):
                self.assertIsNone(self.leer(alerta_id, claims_valor=claims_valor))

    def test_no_expone_el_riesgo_de_otro_aeropuerto(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, self.fecha_observada(equipaje_id, vuelo_id)
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_LIM))

    def test_no_expone_el_riesgo_de_una_alerta_no_visible_al_corte(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        visible = self.crear_caso_alerta(
            equipaje_id, vuelo_id, self.fecha_observada(equipaje_id, vuelo_id)
        )
        futura = self.crear_caso_alerta(
            equipaje_id, vuelo_id, "now() + interval '1 day'"
        )
        self.assertIsNotNone(self.leer(visible, claims_valor=OPERADOR_SCL))
        self.assertIsNone(self.leer(futura, claims_valor=OPERADOR_SCL))
        # Un corte de la transacción anterior a la alerta también la oculta.
        self.assertIsNone(
            self.leer(
                visible,
                claims_valor=OPERADOR_SCL,
                corte="2020-01-01T00:00:00Z",
            )
        )

    def test_no_expone_el_riesgo_sin_observacion_confirmada(self):
        equipaje_id, vuelo_id = self.crear_par()
        # Puntaje confirmado, sin evidencia de publicación.
        self.assertEqual(
            self.bloque(
                _sql_puntaje(equipaje_id, vuelo_id), rol="service_role", confirmar=True
            ).codigo,
            0,
        )
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, "now() - interval '1 hour'"
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))

    def test_no_expone_el_riesgo_si_la_observacion_es_posterior_a_la_alerta(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        alerta_id = self.crear_caso_alerta(
            equipaje_id,
            vuelo_id,
            self.fecha_observada(equipaje_id, vuelo_id, "- interval '1 second'"),
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))

    def test_exige_el_par_exacto_entre_la_alerta_y_el_puntaje(self):
        equipaje_a, vuelo_a, _ = self.publicar(puntaje="0.75", umbral="0.50")
        equipaje_b, vuelo_b, _ = self.publicar(puntaje="-0.41", umbral="-0.2381")
        # El segundo par publicado existe y no debe filtrarse a la alerta del primero.
        self.assertEqual(self.contar_publicacion(equipaje_b), "1")
        alerta_a = self.crear_caso_alerta(
            equipaje_a, vuelo_a, self.fecha_observada(equipaje_a, vuelo_a)
        )
        datos = self.leer(alerta_a, claims_valor=OPERADOR_SCL)
        self.assertIsNotNone(datos)
        self.assertEqual(datos["puntaje"], 0.75)
        # Una alerta de un equipaje sin puntaje publicado no hereda el de otro.
        equipaje_c, vuelo_c = self.crear_par()
        alerta_c = self.crear_caso_alerta(equipaje_c, vuelo_c, "now() - interval '1 hour'")
        self.assertIsNone(self.leer(alerta_c, claims_valor=OPERADOR_SCL))

    def test_no_expone_riesgo_con_puntaje_sin_prueba_de_transaccion(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.pg.psql(
            "alter table public.puntaje_riesgo "
            "disable trigger puntaje_riesgo_transaccion_registrada;"
        )
        try:
            heredado = self.bloque(
                _sql_puntaje(equipaje_id, vuelo_id), rol="service_role", confirmar=True
            )
            self.assertEqual(heredado.codigo, 0, heredado.error)
        finally:
            self.pg.psql(
                "alter table public.puntaje_riesgo "
                "enable trigger puntaje_riesgo_transaccion_registrada;"
            )
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, "now() - interval '1 hour'"
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))

    def test_no_inventa_disponibilidad_sin_filas(self):
        equipaje_id, vuelo_id = self.crear_par()
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, "now() - interval '1 hour'"
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))
        self.assertIsNone(self.leer("ALT-99999", claims_valor=OPERADOR_SCL))
        self.assertIsNone(self.leer("no-es-una-alerta", claims_valor=OPERADOR_SCL))
        self.assertIsNone(
            self.leer_sql(
                "select public.riesgo_publicado_alerta(null);",
                claims_valor=OPERADOR_SCL,
            )
        )

    def test_el_lector_esta_cerrado_fuera_del_permiso_del_api(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, self.fecha_observada(equipaje_id, vuelo_id)
        )
        for rol in ("authenticated", "anon", "service_role"):
            resultado = self.bloque(
                f"select public.riesgo_publicado_alerta({_literal(alerta_id)});",
                rol=rol,
                claims_valor=OPERADOR_SCL,
            )
            self.assertNotEqual(resultado.codigo, 0, rol)
            self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO, rol)
        for tabla in ("puntaje_riesgo", "publicacion_puntaje_riesgo"):
            resultado = self.bloque(
                f"select count(*) from public.{tabla};",
                rol="api_app",
                claims_valor=OPERADOR_SCL,
            )
            self.assertNotEqual(resultado.codigo, 0, tabla)
            self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO, tabla)


# -- Inmutabilidad, reversión y evidencia ---------------------------------


class PruebasInmutabilidadYReversion(BasePublicacion):
    def test_la_evidencia_no_se_actualiza_ni_se_borra(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        error, salidas = self.intentar(
            f"update public.publicacion_puntaje_riesgo set observado_en = "
            f"observado_en - interval '1 day' where equipaje_id = {_literal(equipaje_id)};",
            rol=None,
            despues=(self._contar_evidencia_sql(equipaje_id),),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["1"])
        error, salidas = self.intentar(
            f"delete from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)};",
            rol=None,
            despues=(self._contar_evidencia_sql(equipaje_id),),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["1"])

    def test_una_observacion_revertida_no_publica(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.assertEqual(
            self.bloque(
                _sql_puntaje(equipaje_id, vuelo_id), rol="service_role", confirmar=True
            ).codigo,
            0,
        )
        revertida = self.bloque(
            _sql_publicacion(equipaje_id, vuelo_id), rol="service_role"
        )
        self.assertEqual(revertida.codigo, 0, revertida.error)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)}"
            ),
            "0",
        )
        alerta_id = self.crear_caso_alerta(
            equipaje_id, vuelo_id, "now() - interval '1 hour'"
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))

    def test_un_intento_en_la_misma_transaccion_no_deja_evidencia_ni_puntaje(self):
        equipaje_id, vuelo_id = self.crear_par()
        error, salidas = self.intentar(
            _sql_publicacion(equipaje_id, vuelo_id),
            previas=(_sql_puntaje(equipaje_id, vuelo_id),),
            despues=(
                f"select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)};",
                self._contar_evidencia_sql(equipaje_id),
            ),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["1", "0"])

    def test_la_clave_foranea_protege_el_puntaje_ya_observado(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        # Se desactiva (solo dentro de esta transacción) el append-only de 005
        # para comprobar que, además, la evidencia referencial impide borrar la
        # fila observada. El `rollback` revierte la desactivación.
        resultado = self.pg.psql("\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            "alter table public.puntaje_riesgo "
            "disable trigger puntaje_riesgo_append_only;",
            f"delete from public.puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)};",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_FK)

    def test_el_puntaje_sigue_siendo_append_only(self):
        equipaje_id, vuelo_id, _ = self.publicar()
        for sentencia in (
            f"update public.puntaje_riesgo set puntaje = 0 "
            f"where equipaje_id = {_literal(equipaje_id)};",
            f"delete from public.puntaje_riesgo "
            f"where equipaje_id = {_literal(equipaje_id)};",
        ):
            error, salidas = self.intentar(
                sentencia,
                rol=None,
                despues=(
                    f"select count(*) from public.puntaje_riesgo "
                    f"where equipaje_id = {_literal(equipaje_id)};",
                ),
            )
            self.assertEqual(sqlstate(error), SQLSTATE_CHECK, sentencia)
            self.assertEqual(salidas, ["1"], sentencia)


# -- Preservación de 002, 003 y 005 ---------------------------------------


class PruebasPreservacion(BasePublicacion):
    def test_las_politicas_de_002_y_003_siguen_intactas(self):
        politicas = self.filas(
            "select tablename || '|' || policyname from pg_policies "
            "where schemaname = 'public' order by tablename, policyname"
        )
        self.assertEqual(
            {tuple(linea.split("|")) for linea in politicas},
            POLITICAS_EXISTENTES,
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

    def test_el_lote_offline_conserva_su_escritura_del_puntaje(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', "
                "'public.puntaje_riesgo', 'INSERT')::text || '|' || "
                "has_table_privilege('service_role', "
                "'public.puntaje_riesgo', 'SELECT')::text || '|' || "
                "has_table_privilege('service_role', 'public.objeto_ajeno', "
                "'SELECT')::text"
            ),
            "true|true|true",
        )

    def test_los_objetos_ajenos_conservan_sus_grants(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('anon', 'public.objeto_ajeno', "
                "'SELECT')::text || '|' || has_table_privilege('authenticated', "
                "'public.objeto_ajeno', 'TRUNCATE')::text || '|' || "
                "has_sequence_privilege('anon', 'public.objeto_ajeno_seq', "
                "'USAGE')::text || '|' || has_function_privilege("
                "'authenticated', 'public.funcion_ajena()', 'EXECUTE')::text"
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

    def test_la_disponibilidad_del_puntaje_sigue_registrada_por_la_base(self):
        equipaje_id, vuelo_id = self.crear_par()
        # Con `disponible_desde` declarado por el escritor, el disparador de
        # 005 lo sobreescribe con el reloj real del servidor.
        declarado = self.bloque(
            "insert into public.puntaje_riesgo (equipaje_id, vuelo_id, puntaje, "
            "umbral, modelo, version_modelo, procedencia, particion, corte_utc, "
            "disponible_desde) values ("
            f"{_literal(equipaje_id)}, {_literal(vuelo_id)}, 0.10, 0.20, "
            f"{_literal(MODELO)}, {_literal(VERSION)}, {_literal(PROCEDENCIA)}, "
            f"{_literal(PARTICION)}, '2026-07-01T10:00:00Z', "
            "'2000-01-01T00:00:00Z');",
            rol="service_role",
            confirmar=True,
        )
        self.assertEqual(declarado.codigo, 0, declarado.error)
        self.assertEqual(
            self.escalar(
                "select (disponible_desde > '2020-01-01T00:00:00Z')::text "
                "from public.puntaje_riesgo "
                f"where equipaje_id = {_literal(equipaje_id)}"
            ),
            "true",
        )

    def test_las_restricciones_de_005_siguen_intactas(self):
        checks = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.puntaje_riesgo'::regclass and contype = 'c'"
        )
        self.assertEqual(set(checks), CHECKS_PUNTAJE_005)
        self.assertEqual(
            self.escalar(
                "select pg_get_constraintdef(oid) from pg_constraint "
                "where conrelid = 'public.puntaje_riesgo'::regclass "
                "and conname = 'puntaje_riesgo_pk'"
            ),
            "PRIMARY KEY (equipaje_id, vuelo_id)",
        )


# -- Arranque y cierre de la base desechable ------------------------------

_pg: PostgresLocal | None = None
_error_preparacion: str = ""
_vacio_inicial: str = ""


def setUpModule() -> None:
    global _pg, _error_preparacion, _vacio_inicial
    # Rojo rápido y explícito: sin la migración no se arranca la base.
    if not MIGRACION_PUBLICACION.is_file():
        _error_preparacion = f"falta la migración {MIGRACION_PUBLICACION}"
        return
    try:
        _pg = PostgresLocal()
        _pg.iniciar()
        BasePublicacion.pg = _pg
        # Orden real: 001 crea el esquema; se simulan los privilegios por
        # defecto del proyecto Supabase y los objetos ajenos; 002, 003 y 005
        # aplican las piezas comprometidas; 007 (esta unidad) llega después y
        # no depende de 004 ni de 006.
        aplicadas = _pg.aplicar_migraciones(("001_esquema.sql",))
        privilegios = _pg.simular_privilegios_por_defecto()
        ajenos = _pg.crear_objetos_ajenos()
        aplicadas.update(
            _pg.aplicar_migraciones(MIGRACIONES_PREVIAS[1:] + ("007_publicacion_riesgo.sql",))
        )
    except unittest.SkipTest:
        raise
    except Exception as error:  # base no disponible
        _error_preparacion = str(error)
        return

    for nombre in MIGRACIONES_PREVIAS + ("007_publicacion_riesgo.sql",):
        resultado = aplicadas.get(nombre)
        if resultado is None or resultado.codigo != 0:
            _error_preparacion = (
                f"{nombre}: {'' if resultado is None else resultado.error.strip()}"
            )
            return
    if privilegios.codigo != 0:
        _error_preparacion = f"privilegios por defecto: {privilegios.error.strip()}"
        return
    if ajenos.codigo != 0:
        _error_preparacion = f"objetos ajenos de regresión: {ajenos.error.strip()}"
        return

    fixtures = _pg.psql(_fixtures_base())
    if fixtures.codigo != 0:
        _error_preparacion = f"fixtures sintéticos: {fixtures.error.strip()}"
        return

    # Estado exacto con el que la migración deja la base: ninguna fila de
    # puntaje ni de evidencia (no se carga ningún puntaje real).
    _vacio_inicial = _pg.escalar(
        "select (select count(*) from public.puntaje_riesgo)::text || '|' || "
        "(select count(*) from public.publicacion_puntaje_riesgo)::text"
    )


def tearDownModule() -> None:
    if _pg is not None:
        _pg.detener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
