#!/usr/bin/env python3
"""Pruebas de comportamiento de la tabla de alertas (T07 · S7).

Cubren las reglas verificables de ``S7`` y de ``AGENT.md`` §7.1, §7.3, §5.3 y §8:

- la tabla ``public.alerta`` conserva las columnas del CSV real
  (``datasets/agentes/alertas.csv``), su orden en español y la clave natural:
  PK ``alerta_id`` y **único** ``caso_id``;
- los datos copiados del caso no se desincronizan en ningún sentido: la FK
  compuesta contra la clave entrante de ``caso_busqueda`` rechaza una alerta
  incoherente, el borrado del caso y la actualización de cualquier campo
  copiado mientras la alerta exista (23503, sin cascada). Las actualizaciones
  que no tocan los campos copiados, y las de casos sin alerta, siguen válidas;
  dos casos distintos pueden compartir los siete campos copiados;
- la paridad de §7.3 se reproduce cargando el CSV real en la base desechable:
  30 alertas, 20 ``SCL`` y 10 ``LIM`` (sin usar el importador ni HTTP);
- RLS: ``operador`` solo ve su aeropuerto y al corte de la transacción,
  ``presentador`` ve ambos, ``pasajero`` no ve ninguna;
- mínimo privilegio: ``api_app`` no escribe y solo lee las columnas que publica
  §5.3; ``anon``, ``authenticated`` y ``PUBLIC`` no conservan privilegios, y
  ``service_role`` mantiene la escritura del importador;
- los objetos ajenos al piloto y los default ACL del proyecto no cambian.

Ejecución (sin dependencias externas, solo la biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/alertas_db -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito. La carga usa los
CSV de ``datasets/`` en solo lectura: nunca se escribe en el árbol de trabajo.
"""

from __future__ import annotations

import csv
import json
import re
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path

from pg_local import MIGRACION_ALERTA, PostgresLocal

RAIZ = Path(__file__).resolve().parents[3]
DIR_DATOS = RAIZ / "datasets"

# Corte documentado del piloto (AGENT.md §4.1/§7.3).
CORTE_PILOTO = "2026-09-02T10:32:00Z"
# Después de la última alerta del CSV (2026-09-24): toda la tabla al corte.
CORTE_TODAS = "2026-10-01T00:00:00Z"
# Antes de la primera alerta del CSV (2026-07-01T19:16): nada al corte.
CORTE_ANTES = "2026-07-01T00:00:00Z"

PASAJERO = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"


def _claims(sub: str, rol: str, aeropuerto: str | None = None) -> dict:
    app_metadata = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return {"sub": sub, "app_metadata": app_metadata}


CLAIMS_PASAJERO = _claims(PASAJERO, "pasajero", "SCL")
CLAIMS_OPERADOR_SCL = _claims(OPERADOR, "operador", "SCL")
CLAIMS_OPERADOR_LIM = _claims(OPERADOR, "operador", "LIM")
CLAIMS_PRESENTADOR = _claims(PRESENTADOR, "presentador")
CLAIMS_SIN_APP_METADATA = {"sub": PASAJERO}
CLAIMS_ROL_FUERA_DE_CATALOGO = _claims(OPERADOR, "admin", "SCL")
CLAIMS_AEROPUERTO_FUERA_DE_CATALOGO = _claims(OPERADOR, "operador", "EZE")
CLAIMS_ROL_SOLO_EN_USER_METADATA = {
    "sub": PASAJERO,
    "user_metadata": {"rol": "operador", "aeropuerto": "SCL"},
}

# Columnas que §5.3 publica y que, por tanto, puede leer api_app.
COLUMNAS_PUBLICADAS = {
    "aeropuerto",
    "alerta_id",
    "equipaje_id",
    "estado_alerta",
    "fecha_alerta_utc",
    "nodo_objetivo",
    "prioridad",
    "tipo_alerta",
    "ultimo_nodo_confirmado",
    "vuelo_id",
}

TABLAS_002 = {"caso_busqueda", "conexion", "equipaje", "evento_escaneo",
              "incidencia", "lote_importacion", "nodo", "vuelo"}
POLITICAS_ESPERADAS = {
    ("caso_busqueda", "caso_busqueda_lectura_por_rol"),
    ("conexion", "conexion_lectura_por_rol"),
    ("equipaje", "equipaje_lectura_por_rol"),
    ("evento_escaneo", "evento_lectura_por_rol"),
    ("incidencia", "incidencia_lectura_por_rol"),
    ("nodo", "nodo_lectura_por_rol"),
    ("vuelo", "vuelo_lectura_por_rol"),
    ("alerta", "alerta_lectura_por_rol"),
}

SQLSTATE_PERMISO = "42501"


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


def _instante(valor: str) -> datetime:
    return datetime.fromisoformat(valor.replace("Z", "+00:00"))


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(_literal(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def _alertas_esperadas(aeropuerto: str | None = None, corte: str | None = None) -> int:
    """Cuántas alertas del CSV cumplen aeropuerto y corte (borde inclusivo)."""
    limite = _instante(corte) if corte else None
    return sum(
        1
        for fila in ALERTAS
        if (aeropuerto is None or fila["aeropuerto"] == aeropuerto)
        and (limite is None or _instante(fila["fecha_alerta_utc"]) <= limite)
    )


def _carga_desde_csv() -> str:
    """Inserta solo las filas necesarias para las 30 alertas del CSV real.

    Respeta el orden de FKs de §7.2 (vuelo → equipaje → nodo → caso_busqueda →
    alerta) y no usa el importador: esta prueba comprueba el esquema, no T04.
    """
    casos_ids = {fila["caso_id"] for fila in ALERTAS}
    equipajes_ids = {fila["equipaje_id"] for fila in ALERTAS}
    vuelos_ids = {fila["vuelo_id"] for fila in ALERTAS}
    nodos_ids = {fila["ultimo_nodo_confirmado"] for fila in ALERTAS} | {
        fila["nodo_objetivo"] for fila in ALERTAS
    }

    casos = [fila for fila in CASOS if fila["caso_id"] in casos_ids]
    equipajes = [fila for fila in EQUIPAJES if fila["equipaje_id"] in equipajes_ids]
    vuelos = [fila for fila in VUELOS if fila["vuelo_id"] in vuelos_ids]
    nodos = [fila for fila in NODOS if fila["nodo_id"] in nodos_ids]

    partes = [
        _insertar("vuelo", VUELOS_COLUMNAS, vuelos),
        _insertar("equipaje", EQUIPAJES_COLUMNAS, equipajes),
        _insertar("nodo", NODOS_COLUMNAS, nodos),
        _insertar("caso_busqueda", CASOS_COLUMNAS, casos),
        _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
    ]
    return "\n".join(["begin;", *partes, "commit;"])


# -- Bloques SQL como api_app -----------------------------------------------


def claims_sql(claims: dict | None) -> str:
    """Fija los claims como el API lo hace (§8), solo para la transacción."""
    carga = "" if claims is None else json.dumps(claims, separators=(",", ":"), ensure_ascii=False)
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


def bloque(claims: dict | None, *sentencias: str, corte: str | None = CORTE_TODAS) -> str:
    lineas = ["begin;", claims_sql(claims)]
    if corte is not None:
        lineas.append(corte_sql(corte))
    lineas += ["set local role api_app;", *sentencias, "rollback;"]
    return "\n".join(lineas)


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


class AlertasBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable creado en ``setUpModule``."""

    pg: PostgresLocal

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    # -- consultas como propietario (migraciones/importador) ---------------
    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql)

    def filas(self, sql: str) -> list[str]:
        return self.pg.filas(sql)

    def par(self, sql: str) -> list[tuple[str, ...]]:
        return [tuple(linea.split("|")) for linea in self.filas(sql)]

    def mapa(self, sql: str) -> dict[str, str]:
        return {nombre: definicion for nombre, definicion in self.par(sql)}

    # -- lecturas como api_app, con los claims y el corte de un rol --------
    def leer(self, claims: dict | None, *sentencias: str, corte: str | None = CORTE_TODAS) -> list[str]:
        resultado = self.pg.psql(bloque(claims, *sentencias, corte=corte))
        if resultado.codigo != 0:
            self.fail(f"la lectura debía permitirse: {resultado.error.strip()}")
        return [linea for linea in resultado.salida.splitlines() if linea != ""]

    def contar(
        self,
        claims: dict | None,
        filtro: str = "true",
        corte: str | None = CORTE_TODAS,
    ) -> int:
        salida = self.leer(
            claims, f"select count(*) from public.alerta where {filtro};", corte=corte
        )
        return int(salida[0])

    def deniega(self, claims: dict | None, *sentencias: str, corte: str | None = CORTE_TODAS) -> str:
        sql = "\n".join([r"\set VERBOSITY verbose", bloque(claims, *sentencias, corte=corte)])
        resultado = self.pg.psql(sql)
        self.assertNotEqual(resultado.codigo, 0, "la sentencia debía rechazarse y se aceptó")
        return resultado.error

    # -- sentencias como propietario que deben fallar sin dejar rastro -----
    def intentar(
        self,
        *sentencias: str,
        despues: tuple[str, ...] = ("select count(*) from public.alerta;",),
    ) -> tuple[str, list[str]]:
        """Intenta sentencias que deben fallar, recupera el SAVEPOINT y sigue.

        Devuelve ``(stderr, salidas)`` para verificar en la misma transacción
        que el rechazo no dejó cambios a medias; el bloque acaba en
        ``rollback``. ``despues`` fija las consultas de comprobación.
        """
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            "savepoint antes_de_la_sentencia;",
            *sentencias,
            "rollback to savepoint antes_de_la_sentencia;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        salidas = [linea for linea in resultado.salida.splitlines() if linea != ""]
        return resultado.error, salidas


# -- Inventario y contrato de columnas -------------------------------------


class PruebasInventario(AlertasBase):
    def test_conserva_las_columnas_y_el_orden_del_csv(self):
        columnas = self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'alerta' "
            "order by ordinal_position"
        )
        self.assertEqual(columnas, ALERTAS_COLUMNAS)

    def test_clave_primaria_y_caso_unico(self):
        claves = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where connamespace = 'public'::regnamespace and conrelid = 'public.alerta'::regclass "
            "and contype in ('p', 'u', 'f')"
        )
        self.assertEqual(set(claves), {"alerta_pk", "alerta_caso_unico", "alerta_caso_fk"})
        self.assertEqual(claves["alerta_pk"], "PRIMARY KEY (alerta_id)")
        self.assertEqual(claves["alerta_caso_unico"], "UNIQUE (caso_id)")
        self.assertIn(
            "FOREIGN KEY (caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto, "
            "tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo) REFERENCES caso_busqueda",
            claves["alerta_caso_fk"],
        )

    def test_la_clave_entrante_del_caso_cubre_los_campos_copiados(self):
        self.assertEqual(
            self.escalar(
                "select array_length(conkey, 1)::text from pg_constraint "
                "where conname = 'caso_busqueda_clave_alerta_unico' "
                "and conrelid = 'public.caso_busqueda'::regclass"
            ),
            "8",
        )

    def test_rechaza_sin_cascada_de_update_ni_delete(self):
        """Primera opción: rechazar el cambio incompatible del caso, no propagarlo."""
        self.assertEqual(
            self.escalar(
                "select array_length(conkey, 1)::text || '|' || confupdtype::text || '|' "
                "|| confdeltype::text from pg_constraint "
                "where conname = 'alerta_caso_fk' and conrelid = 'public.alerta'::regclass"
            ),
            "8|a|a",
        )

    def test_conserva_el_vocabulario_controlado(self):
        checks = self.mapa(
            "select conname, pg_get_constraintdef(oid) from pg_constraint "
            "where connamespace = 'public'::regnamespace and conrelid = 'public.alerta'::regclass "
            "and contype = 'c'"
        )
        self.assertIn("aeropuerto = ANY", checks["alerta_aeropuerto_catalogo"])
        self.assertIn("PENDIENTE_REVISION", checks["alerta_estado_catalogo"])
        for valor in ("'ALTA'", "'MEDIA'"):
            self.assertIn(valor, checks["alerta_prioridad_catalogo"])
        for valor in ("CARGA_SIN_ESCANEO", "ENTREGA_NO_CONFIRMADA"):
            self.assertIn(valor, checks["alerta_tipo_catalogo"])

    def test_rls_activa_sin_forzar_para_no_repetir_politicas(self):
        self.assertEqual(
            self.escalar(
                "select relrowsecurity::text || '|' || relforcerowsecurity::text "
                "from pg_class where oid = 'public.alerta'::regclass"
            ),
            "true|false",
        )

    def test_indice_del_listado_estable_de_rampa(self):
        definicion = self.escalar(
            "select indexdef from pg_indexes "
            "where schemaname = 'public' and indexname = 'alerta_rampa_listado_idx'"
        )
        self.assertIn("aeropuerto", definicion)
        self.assertIn("prioridad = 'ALTA'::text", definicion)
        self.assertIn("fecha_alerta_utc DESC", definicion)
        self.assertIn("alerta_id", definicion)


# -- Integridad referencial y coherencia con el caso -----------------------


class PruebasIntegridad(AlertasBase):
    def test_rechaza_alerta_sin_caso_y_no_altera_datos(self):
        alerta = dict(ALERTAS[0], alerta_id="ALT-00031", caso_id="CAS-9999")
        error, salidas = self.intentar(_insertar("alerta", ALERTAS_COLUMNAS, [alerta]))
        self.assertEqual(sqlstate(error), "23503")
        self.assertEqual(salidas, ["30"])

    def test_rechaza_segunda_alerta_para_el_mismo_caso(self):
        alerta = dict(ALERTAS[0], alerta_id="ALT-00031")
        error, salidas = self.intentar(_insertar("alerta", ALERTAS_COLUMNAS, [alerta]))
        self.assertEqual(sqlstate(error), "23505")
        self.assertEqual(salidas, ["30"])

    def test_rechaza_alerta_cuyos_campos_no_coinciden_con_el_caso(self):
        # Caso nuevo para que el rechazo sea de la FK compuesta y no del
        # `alerta_caso_unico` (CAS-0001 ya tiene su alerta).
        caso = dict(CASOS[0], caso_id="CAS-9999")
        alerta = dict(ALERTAS[0], alerta_id="ALT-00031", caso_id="CAS-9999",
                      nodo_objetivo="SCL02")
        error, salidas = self.intentar(
            _insertar("caso_busqueda", CASOS_COLUMNAS, [caso]),
            _insertar("alerta", ALERTAS_COLUMNAS, [alerta]),
        )
        self.assertEqual(sqlstate(error), "23503")
        self.assertEqual(salidas, ["30"])

    def test_rechaza_cambios_que_desincronizan_una_alerta_existente(self):
        alerta_id = ALERTAS[0]["alerta_id"]
        error, salidas = self.intentar(
            f"update public.alerta set aeropuerto = 'LIM' where alerta_id = '{alerta_id}';"
        )
        self.assertEqual(sqlstate(error), "23503")
        self.assertEqual(salidas, ["30"])

    def test_rechaza_actualizar_un_campo_copiado_del_caso_referenciado(self):
        caso_id = ALERTAS[0]["caso_id"]
        for sentencia in (
            f"update public.caso_busqueda set nodo_objetivo = 'SCL02' where caso_id = '{caso_id}';",
            f"update public.caso_busqueda set tipo_alerta = 'ENTREGA_NO_CONFIRMADA' "
            f"where caso_id = '{caso_id}';",
            f"update public.caso_busqueda set fecha_alerta_utc = fecha_alerta_utc + interval '1 hour' "
            f"where caso_id = '{caso_id}';",
        ):
            error, salidas = self.intentar(
                sentencia,
                despues=(
                    f"select nodo_objetivo from public.caso_busqueda where caso_id = '{caso_id}';",
                    "select nodo_objetivo from public.alerta where alerta_id = "
                    f"'{ALERTAS[0]['alerta_id']}';",
                    "select count(*) from public.alerta;",
                ),
            )
            self.assertEqual(sqlstate(error), "23503", sentencia)
            self.assertEqual(salidas, ["SCL06", "SCL06", "30"], sentencia)

    def test_impide_borrar_un_caso_con_alerta(self):
        caso_id = ALERTAS[0]["caso_id"]
        error, salidas = self.intentar(
            f"delete from public.caso_busqueda where caso_id = '{caso_id}';"
        )
        self.assertEqual(sqlstate(error), "23503")
        self.assertEqual(salidas, ["30"])

    def test_rechaza_valores_fuera_de_catalogo(self):
        for campo, valor in (
            ("prioridad", "BAJA"),
            ("aeropuerto", "EZE"),
            ("estado_alerta", "RESUELTA"),
            ("tipo_alerta", "PERDIDA"),
        ):
            alerta = dict(ALERTAS[0], alerta_id="ALT-00031", **{campo: valor})
            error, salidas = self.intentar(_insertar("alerta", ALERTAS_COLUMNAS, [alerta]))
            self.assertEqual(sqlstate(error), "23514", campo)
            self.assertEqual(salidas, ["30"], campo)

    def test_rechaza_identificador_fuera_de_formato(self):
        alerta = dict(ALERTAS[0], alerta_id="ALT-31")
        error, salidas = self.intentar(_insertar("alerta", ALERTAS_COLUMNAS, [alerta]))
        self.assertEqual(sqlstate(error), "23514")
        self.assertEqual(salidas, ["30"])

    def test_actualizacion_valida_sigue_funcionando(self):
        alerta_id = ALERTAS[0]["alerta_id"]
        resultado = self.pg.psql("\n".join([
            "begin;",
            f"update public.alerta set prioridad = 'ALTA' where alerta_id = '{alerta_id}';",
            f"select prioridad from public.alerta where alerta_id = '{alerta_id}';",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["ALTA"])

    def test_actualizar_un_campo_no_copiado_del_caso_referenciado_es_valido(self):
        caso_id = ALERTAS[0]["caso_id"]
        resultado = self.pg.psql("\n".join([
            "begin;",
            f"update public.caso_busqueda set estado_caso = 'CERRADO' where caso_id = '{caso_id}';",
            f"select estado_caso from public.caso_busqueda where caso_id = '{caso_id}';",
            "select count(*) from public.alerta;",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["CERRADO", "30"])

    def test_un_caso_sin_alerta_admite_actualizar_sus_campos_copiados(self):
        # Mismos siete campos copiados que CAS-0001, distinto caso: la clave
        # entrante incluye caso_id, así que no sobre-restringe casos legítimos.
        caso = dict(CASOS[0], caso_id="CAS-9999")
        resultado = self.pg.psql("\n".join([
            "begin;",
            _insertar("caso_busqueda", CASOS_COLUMNAS, [caso]),
            "update public.caso_busqueda set nodo_objetivo = 'SCL02' "
            "where caso_id = 'CAS-9999';",
            "select nodo_objetivo from public.caso_busqueda where caso_id = 'CAS-9999';",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["SCL02"])

    def test_dos_casos_pueden_compartir_los_siete_campos_copiados(self):
        caso = dict(CASOS[0], caso_id="CAS-9999")
        alerta = dict(ALERTAS[0], alerta_id="ALT-00031", caso_id="CAS-9999")
        resultado = self.pg.psql("\n".join([
            "begin;",
            _insertar("caso_busqueda", CASOS_COLUMNAS, [caso]),
            _insertar("alerta", ALERTAS_COLUMNAS, [alerta]),
            "select count(*) from public.alerta;",
            "select count(distinct caso_id) from public.alerta;",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["31", "31"])

    def test_la_alerta_insertada_debe_usar_los_valores_vigentes_del_caso(self):
        """Sin importar el orden: si el caso cambia, la alerta vieja ya no entra."""
        caso = dict(CASOS[0], caso_id="CAS-9999")
        alerta_vieja = dict(ALERTAS[0], alerta_id="ALT-00031", caso_id="CAS-9999")
        alerta_nueva = dict(alerta_vieja, nodo_objetivo="SCL02")
        resultado = self.pg.psql("\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            _insertar("caso_busqueda", CASOS_COLUMNAS, [caso]),
            "update public.caso_busqueda set nodo_objetivo = 'SCL02' "
            "where caso_id = 'CAS-9999';",
            "savepoint antes_de_la_alerta;",
            _insertar("alerta", ALERTAS_COLUMNAS, [alerta_vieja]),
            "rollback to savepoint antes_de_la_alerta;",
            _insertar("alerta", ALERTAS_COLUMNAS, [alerta_nueva]),
            "select count(*) from public.alerta;",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(resultado.error), "23503")
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["31"])


# -- Paridad con el CSV real (30 alertas: 20 SCL / 10 LIM) -----------------


class PruebasParidad(AlertasBase):
    def test_reproduce_las_30_alertas_con_su_desglose(self):
        self.assertEqual(self.escalar("select count(*) from public.alerta"), "30")
        self.assertEqual(
            dict(self.par(
                "select aeropuerto, count(*) from public.alerta group by aeropuerto"
            )),
            {"SCL": "20", "LIM": "10"},
        )

    def test_una_alerta_por_caso_y_todos_los_casos_del_csv(self):
        self.assertEqual(
            self.escalar("select count(*) from public.alerta"),
            self.escalar("select count(distinct caso_id) from public.alerta"),
        )
        self.assertEqual(
            self.filas(
                "select a.caso_id from public.alerta a "
                "left join public.caso_busqueda c using (caso_id) "
                "where c.caso_id is null order by 1"
            ),
            [],
        )

    def test_los_campos_copiados_coinciden_con_el_caso(self):
        self.assertEqual(
            self.escalar(
                "select count(*) from public.alerta a "
                "join public.caso_busqueda c using (caso_id) "
                "where (a.equipaje_id, a.vuelo_id, a.fecha_alerta_utc, a.aeropuerto, "
                "       a.tipo_alerta, a.ultimo_nodo_confirmado, a.nodo_objetivo) "
                "  is distinct from "
                "      (c.equipaje_id, c.vuelo_id, c.fecha_alerta_utc, c.aeropuerto, "
                "       c.tipo_alerta, c.ultimo_nodo_confirmado, c.nodo_objetivo)"
            ),
            "0",
        )

    def test_la_carga_de_la_prueba_es_el_csv_completo(self):
        self.assertEqual(len(ALERTAS), 30)
        self.assertEqual(Counter(fila["aeropuerto"] for fila in ALERTAS), {"SCL": 20, "LIM": 10})
        self.assertEqual(
            {alerta["alerta_id"] for alerta in ALERTAS},
            {f"ALT-{numero:05d}" for numero in range(1, 31)},
        )


# -- Matriz de autorización por rol y corte --------------------------------


class PruebasAutorizacion(AlertasBase):
    def test_operador_ve_solo_su_aeropuerto_al_corte(self):
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, corte=CORTE_PILOTO),
            _alertas_esperadas("SCL", CORTE_PILOTO),
        )
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_LIM, corte=CORTE_PILOTO),
            _alertas_esperadas("LIM", CORTE_PILOTO),
        )
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "aeropuerto <> 'SCL'", corte=CORTE_PILOTO), 0
        )
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_LIM, "aeropuerto <> 'LIM'", corte=CORTE_PILOTO), 0
        )

    def test_operador_no_amplia_su_alcance_pidiendo_otro_aeropuerto(self):
        alerta_lim = next(fila for fila in ALERTAS if fila["aeropuerto"] == "LIM")
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_SCL,
                f"aeropuerto = 'LIM' and alerta_id = '{alerta_lim['alerta_id']}'",
            ),
            0,
        )
        self.assertEqual(
            self.contar(
                CLAIMS_OPERADOR_LIM,
                f"aeropuerto = 'SCL' and alerta_id = '{ALERTAS[0]['alerta_id']}'",
            ),
            0,
        )

    def test_el_corte_no_deja_ver_alertas_futuras(self):
        self.assertEqual(self.contar(CLAIMS_OPERADOR_SCL, corte=CORTE_ANTES), 0)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, corte=CORTE_ANTES), 0)
        self.assertEqual(
            self.contar(CLAIMS_OPERADOR_SCL, "fecha_alerta_utc > '2026-09-02T10:32:00Z'::timestamptz",
                        corte=CORTE_PILOTO),
            0,
        )
        self.assertEqual(
            self.contar(CLAIMS_PRESENTADOR, corte=CORTE_TODAS),
            _alertas_esperadas(None, CORTE_TODAS),
        )

    def test_presentador_lee_ambos_aeropuertos(self):
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR), 30)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "aeropuerto = 'SCL'"), 20)
        self.assertEqual(self.contar(CLAIMS_PRESENTADOR, "aeropuerto = 'LIM'"), 10)

    def test_pasajero_no_accede_a_las_alertas(self):
        self.assertEqual(self.contar(CLAIMS_PASAJERO), 0)
        self.assertEqual(
            self.contar(CLAIMS_PASAJERO, f"alerta_id = '{ALERTAS[0]['alerta_id']}'"), 0
        )

    def test_sin_claims_o_fuera_de_catalogo_no_ve_nada(self):
        for claims in (
            CLAIMS_SIN_APP_METADATA,
            None,
            CLAIMS_ROL_FUERA_DE_CATALOGO,
            CLAIMS_AEROPUERTO_FUERA_DE_CATALOGO,
            CLAIMS_ROL_SOLO_EN_USER_METADATA,
        ):
            self.assertEqual(self.contar(claims, corte=CORTE_PILOTO), 0, claims)


# -- Privilegios y ACL explícitas ------------------------------------------


class PruebasPrivilegios(AlertasBase):
    def test_api_app_no_escribe_la_tabla(self):
        for privilegio in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            self.assertEqual(
                self.escalar(
                    f"select has_table_privilege('api_app', 'public.alerta', '{privilegio}')::text"
                ),
                "false",
                privilegio,
            )

    def test_api_app_solo_lee_las_columnas_publicadas(self):
        columnas = set(self.filas(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'alerta' "
            "and has_column_privilege('api_app', 'public.alerta', column_name, 'SELECT')"
        ))
        self.assertEqual(columnas, COLUMNAS_PUBLICADAS)
        self.assertEqual(
            self.escalar("select has_table_privilege('api_app', 'public.alerta', 'SELECT')::text"),
            "false",
        )
        for columna in ("caso_id", "origen_alerta"):
            self.assertEqual(
                self.escalar(
                    "select has_column_privilege("
                    f"'api_app', 'public.alerta', '{columna}', 'SELECT')::text"
                ),
                "false",
                columna,
            )

    def test_api_app_no_lee_el_enlace_ni_la_traza_de_la_regla(self):
        for columna in ("caso_id", "origen_alerta"):
            error = self.deniega(
                CLAIMS_OPERADOR_SCL, f"select {columna} from public.alerta;"
            )
            self.assertEqual(sqlstate(error), SQLSTATE_PERMISO, columna)

    def test_anon_y_authenticated_sin_privilegios(self):
        for rol in ("anon", "authenticated"):
            for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES"):
                self.assertEqual(
                    self.escalar(
                        f"select has_table_privilege('{rol}', 'public.alerta', "
                        f"'{privilegio}')::text"
                    ),
                    "false",
                    f"{rol} no debe tener {privilegio} en public.alerta",
                )

    def test_publico_sin_privilegios_en_los_objetos_nuevos(self):
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_class c, aclexplode(coalesce(c.relacl, "
                "'{}'::aclitem[])) a where c.oid = 'public.alerta'::regclass and a.grantee = 0"
            ),
            "0",
        )

    def test_una_sola_politica_de_lectura_para_api_app(self):
        politicas = self.filas(
            "select tablename || '|' || policyname from pg_policies "
            "where schemaname = 'public' order by tablename, policyname"
        )
        self.assertEqual({tuple(linea.split("|")) for linea in politicas}, POLITICAS_ESPERADAS)
        self.assertEqual(
            self.escalar(
                "select cmd || '|' || array_to_string(roles, ',') from pg_policies "
                "where schemaname = 'public' and tablename = 'alerta' "
                "and policyname = 'alerta_lectura_por_rol'"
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
                "select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
                "where n.nspname in ('public', 'seguridad') "
                "and p.prosrc ilike '%user_metadata%'"
            ),
            "0",
        )


# -- Conservación de lo anterior (002 y objetos ajenos) --------------------


class PruebasPreservacion(AlertasBase):
    def test_el_importador_conserva_la_escritura_y_la_fk_compuesta(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', 'public.alerta', 'INSERT')::text "
                "|| '|' || has_table_privilege('service_role', 'public.alerta', 'SELECT')::text"
            ),
            "true|true",
        )
        reemplazo = dict(ALERTAS[0], alerta_id="ALT-00031")
        resultado = self.pg.psql("\n".join([
            "begin;",
            f"delete from public.alerta where alerta_id = '{ALERTAS[0]['alerta_id']}';",
            "set local role service_role;",
            _insertar("alerta", ALERTAS_COLUMNAS, [reemplazo]),
            "reset role;",
            "select count(*) from public.alerta;",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["30"])
        self.assertEqual(self.escalar("select count(*) from public.alerta"), "30")

    def test_las_tablas_y_privilegios_de_002_siguen_intactos(self):
        self.assertEqual(self.escalar("select count(*) from public.vuelo"), str(len(_vuelos_cargados())))
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('api_app', 'public.caso_busqueda', 'SELECT')::text "
                "|| '|' || has_table_privilege('api_app', 'public.caso_busqueda', 'INSERT')::text "
                "|| '|' || has_column_privilege('api_app', 'public.equipaje', 'equipaje_id', "
                "'SELECT')::text "
                "|| '|' || has_column_privilege('api_app', 'public.equipaje', 'pasajero_id', "
                "'SELECT')::text"
            ),
            "true|false|true|false",
        )
        self.assertEqual(
            self.escalar(
                "select (to_regclass('public.incidencia_visible') is not null)::text "
                "|| '|' || has_schema_privilege('api_app', 'interno', 'USAGE')::text"
            ),
            "true|false",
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
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_proc p, aclexplode(p.proacl) a "
                "where p.oid = 'public.funcion_ajena()'::regprocedure "
                "and a.grantee = 0 and a.privilege_type = 'EXECUTE'"
            ),
            "1",
        )

    def test_los_privilegios_por_defecto_siguen_intactos(self):
        """La migración no toca los default ACL del proyecto (solo sus objetos)."""
        resultado = self.pg.psql("\n".join([
            "begin;",
            "create table public.tabla_futura_prueba (id integer);",
            "select has_table_privilege('anon', 'public.tabla_futura_prueba', 'SELECT')::text "
            "|| '|' || has_table_privilege('api_app', 'public.tabla_futura_prueba', "
            "'SELECT')::text;",
            "rollback;",
        ]))
        self.assertEqual(resultado.codigo, 0, resultado.error)
        self.assertEqual([l for l in resultado.salida.splitlines() if l], ["true|false"])


def _vuelos_cargados() -> set[str]:
    return {fila["vuelo_id"] for fila in ALERTAS}


_pg: PostgresLocal | None = None
_error_preparacion: str = ""


def setUpModule() -> None:
    global _pg, _error_preparacion
    # Rojo rápido y explícito: sin la migración no se arranca la base.
    if not MIGRACION_ALERTA.is_file():
        _error_preparacion = f"falta la migración {MIGRACION_ALERTA}"
        return
    try:
        _pg = PostgresLocal()
        _pg.iniciar()
        AlertasBase.pg = _pg
        # Orden real: 001 crea el esquema; se simulan los privilegios por
        # defecto del proyecto Supabase y los objetos ajenos; 002 y 003 aplican
        # sus políticas y ACL sobre ese estado.
        migraciones = _pg.aplicar_migraciones(("001_esquema.sql",))
        simulacion = _pg.simular_privilegios_por_defecto()
        ajenos = _pg.crear_objetos_ajenos()
        migraciones.update(_pg.aplicar_migraciones(("002_rls.sql", "003_alerta.sql")))
    except unittest.SkipTest:
        raise
    except Exception as error:  # base no disponible
        _error_preparacion = str(error)
        return

    for nombre in ("001_esquema.sql", "002_rls.sql", "003_alerta.sql"):
        resultado = migraciones.get(nombre)
        if resultado is None or resultado.codigo != 0:
            _error_preparacion = f"{nombre}: {'' if resultado is None else resultado.error.strip()}"
            return
    if simulacion.codigo != 0:
        _error_preparacion = f"simulación de privilegios por defecto: {simulacion.error.strip()}"
        return
    if ajenos.codigo != 0:
        _error_preparacion = f"objetos ajenos de regresión: {ajenos.error.strip()}"
        return

    carga = _pg.psql(_carga_desde_csv())
    if carga.codigo != 0:
        _error_preparacion = f"carga de los CSV de prueba: {carga.error.strip()}"


def tearDownModule() -> None:
    if _pg is not None:
        _pg.detener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
