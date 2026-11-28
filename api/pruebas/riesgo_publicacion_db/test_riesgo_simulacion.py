#!/usr/bin/env python3
"""Publicación viva del puntaje de la simulación (S2 · T3).

Cubre la rebanada de base de datos que conecta la simulación con el modelo SVM:
una migración **nueva y hacia adelante** (``019_riesgo_simulacion.sql``) que
(1) distingue de forma explícita la procedencia viva de la procedencia offline,
(2) publica el puntaje con una función acotada y sin tiempos elegidos por el
llamador, (3) entrega al publicador confiable solo los candidatos observados al
corte y (4) deja que el lector de alertas que ya usa el panel de operadores
(``public.riesgo_publicado_alerta``) muestre el puntaje cuando la observación es
anterior o igual a la marca de la alerta. No hay ``router`` ni adaptador ``app/``
en esta unidad: el panel sigue llamando a la misma función.

Contrato que fijan las pruebas:

- ``public.puntaje_riesgo`` conserva sus restricciones de ``005`` y ahora
  distingue dos pares cerrados: ``(LOTE_OFFLINE, prueba)`` se mantiene **igual**
  y ``(SIMULACION_VIVO, vivo)`` es la predicción viva. Un par mezclado se
  rechaza (``23514``). La predicción viva nunca entra en la partición de prueba
  ni en la auditoría de ``metricas_modelo`` (``012``), que son del lote offline.
- ``public.candidatos_puntaje_simulacion(p_limite)`` es la **única** lectura de
  candidatos: solo maletas ``GENERADOR`` cuyo corte (salida programada − 20 min)
  ya fue alcanzado por el reloj del generador, sin puntaje y con al menos un
  escaneo ``CONFIRMADO`` en o antes del corte. Devuelve el manifiesto y los
  escaneos observados al corte —nunca posteriores— y está acotada por
  ``p_limite``. Las maletas sin escaneo al corte (``NO_ELEGIBLE``) no son
  candidatas, así que no consumen el límite ni bloquean el avance.
- ``public.publicar_puntaje_simulacion(equipaje, vuelo, puntaje, umbral,
  versión)`` es la **única** escritura del puntaje vivo: sin parámetro de
  instante ni de procedencia, deriva el corte del vuelo, fuerza
  ``SIMULACION_VIVO``/``vivo`` y es idempotente (``ON CONFLICT DO NOTHING``).
  Rechaza datos no finitos, versión mal formada, maleta no generada y corte no
  alcanzado; devuelve ``NO_ELEGIBLE`` sin escribir si falta el escaneo al corte.
- ``public.confirmar_publicacion_simulacion(equipaje, vuelo)`` es la **única**
  evidencia de publicación viva: la base fija ``observado_en`` con
  ``clock_timestamp()``, exige que el puntaje se haya confirmado en otra
  transacción de nivel superior (``007``) y es idempotente.
- El lector ``riesgo_publicado_alerta`` conserva todas sus guardas offline
  (rol ``operador``, aeropuerto propio, alerta visible al corte, par exacto,
  prueba de transacción, ``corte_utc`` y ``observado_en`` no posteriores a la
  alerta) y agrega la rama viva con las mismas guardas. Un resultado sólo es
  visible si la observación real es anterior o igual a la marca de la alerta:
  una alerta anterior a la publicación nunca se retrofecha.
- Sin la verdad interna: ninguna función de ``019`` lee
  ``interno.verdad_simulacion``.

Las pruebas son sintéticas y viven solo en Postgres desechable; no leen
``datasets/`` ni ejecutan inferencia (eso lo cubre
``api/pruebas/ml/test_publicar_simulacion.py``).

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/riesgo_publicacion_db -v
"""

from __future__ import annotations

import itertools
import json
import re
import unittest
from datetime import datetime

from pg_local import BASE, DIR_MIGRACIONES, PostgresLocal

MIGRACION_SIMULACION = DIR_MIGRACIONES / "019_riesgo_simulacion.sql"

#: Cadena real del instalador **sin** ``008_cron`` ni ``014`` (exigen pg_cron,
#: que no está en la imagen local y no es prerrequisito de esta unidad), más
#: ``019`` al final. El orden es el de ``api/datos/aplicar_esquema.sh``.
MIGRACIONES_CADENA = (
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

#: Estado **base** del lector: exactamente las migraciones con las que ``007``
#: nació. Es la referencia del diferencial de comportamiento offline.
MIGRACIONES_BASE_007 = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
    "005_puntaje_riesgo.sql",
    "007_publicacion_riesgo.sql",
)

BASE_SELECTOR = "latam_riesgo_simulacion_selector"
BASE_DIFERENCIAL_007 = "latam_riesgo_simulacion_base"
BASE_DIFERENCIAL_019 = "latam_riesgo_simulacion_cambio"

MODELO = "SVM-RBF-C0.1"
VERSION = "sk1.9.1-py3.12.3-c0.1"
PROCEDENCIA_VIVA = "SIMULACION_VIVO"
PARTICION_VIVA = "vivo"

SQLSTATE_CHECK = "23514"
SQLSTATE_UNICA = "23505"
SQLSTATE_FK = "23503"
SQLSTATE_PERMISO = "42501"
SQLSTATE_PARAMETRO = "22023"

#: Funciones públicas que esta migración agrega o reemplaza.
FUNCIONES_NUEVAS = (
    "public.candidatos_puntaje_simulacion(integer)",
    "public.publicar_puntaje_simulacion(text,text,double precision,double precision,text)",
    "public.confirmar_publicacion_simulacion(text,text)",
    "public.publicaciones_puntaje_simulacion_pendientes(integer)",
    "public.cuarentenar_puntaje_simulacion(text,text,text)",
)


# -- Helpers de claims y SQL ------------------------------------------------

_SUB = "99999999-9999-4999-8999-999999999999"
_SIN_VALOR = object()


def claims(rol: str | None = None, aeropuerto: object = _SIN_VALOR) -> dict:
    metadatos: dict[str, object] = {}
    if rol is not None:
        metadatos["rol"] = rol
    if aeropuerto is not _SIN_VALOR:
        metadatos["aeropuerto"] = aeropuerto
    return {"sub": _SUB, "app_metadata": metadatos}


OPERADOR_SCL = claims("operador", "SCL")
OPERADOR_LIM = claims("operador", "LIM")
PASAJERO = claims("pasajero", "SCL")
PRESENTADOR = claims("presentador", "SCL")
ROL_DESCONOCIDO = claims("auditor", "SCL")
SOLO_USER_METADATA = {
    "sub": _SUB,
    "user_metadata": {"rol": "operador", "aeropuerto": "SCL"},
}


def claims_sql(valor: dict | None) -> str:
    carga = "" if valor is None else json.dumps(valor, separators=(",", ":"))
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def corte_sql(expresion: str) -> str:
    """Fija el corte de la transacción con una **expresión SQL** de instante."""
    return (
        "do $corte$ begin perform set_config('request.corte_utc', "
        f"({expresion})::text, true); end $corte$;"
    )


def literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def sqlstate(salida: str) -> str:
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


def reloj(ajuste: str = "") -> str:
    """Reloj del generador (una sola simulación en estas pruebas)."""
    base = (
        "(select g.reloj_utc from public.generador_estado g "
        "where g.simulacion_id = 'SIM-RIESGO')"
    )
    return f"({base} {ajuste})" if ajuste else base


def sql_relojes() -> str:
    inicio = "date_bin('5 minutes', now(), '2000-01-01T00:00:00Z')"
    return f"""
    begin;
    insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) values
        ('SCL01', 'SCL', 'Check-in', 10.00, 10.00),
        ('SCL02', 'SCL', 'Faja de entrega', 40.00, 25.00),
        ('LIM01', 'LIM', 'Check-in', 12.00, 12.00),
        ('LIM02', 'LIM', 'Faja de entrega', 44.00, 28.00)
    on conflict (nodo_id) do nothing;
    insert into public.simulacion (
        simulacion_id, paso, estado, reloj_utc, inicio_utc, fin_utc)
    values (
        'SIM-RIESGO', 0, 'EN_CURSO', {inicio}, {inicio} - interval '1 hour',
        {inicio} + interval '6 hours')
    on conflict (simulacion_id) do nothing;
    insert into public.generador_estado (
        simulacion_id, ancla_utc, reloj_utc, paso)
    values (
        'SIM-RIESGO', {inicio} - interval '1 hour', {inicio}, 1)
    on conflict (simulacion_id) do nothing;
    commit;
    """


def sql_vuelo(
    vuelo_id: str,
    *,
    salida: str = "- interval '10 minutes'",
    origen: str = "SCL",
    destino: str = "LIM",
    cantidad: int = 4,
) -> str:
    fecha = f"(({reloj()}) at time zone 'UTC')::date"
    return f"""
    insert into public.vuelo (
        vuelo_id, fecha_operacion, origen, destino, salida_programada_utc,
        salida_real_utc, llegada_programada_utc, llegada_real_utc,
        retraso_salida_min, retraso_llegada_min, cantidad_equipajes,
        origen_generacion)
    values (
        {literal(vuelo_id)}, {fecha}, {literal(origen)}, {literal(destino)},
        {reloj(salida)}, {reloj(salida)},
        {reloj(salida)} + interval '2 hours', {reloj(salida)} + interval '2 hours',
        0, 0, {cantidad}, 'GENERADOR');
    """


def sql_equipaje(
    equipaje_id: str,
    vuelo_id: str,
    *,
    checkin: str = "- interval '100 minutes'",
) -> str:
    return f"""
    insert into public.equipaje (
        equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min,
        peso_kg, tipo_equipaje, origen_generacion)
    values (
        {literal(equipaje_id)}, {literal(vuelo_id)}, {reloj(checkin)},
        90, 23.50, 'Regular', 'GENERADOR');
    """


def sql_escaneo(
    evento_id: str,
    equipaje_id: str,
    vuelo_id: str,
    *,
    tipo: str = "CHECKIN",
    fecha: str = "- interval '90 minutes'",
    nodo: str = "SCL01",
    aeropuerto: str = "SCL",
) -> str:
    return f"""
    insert into public.evento_escaneo (
        evento_id, equipaje_id, vuelo_id, nodo_id, aeropuerto, tipo_evento,
        fecha_hora_utc, tecnologia, resultado_lectura, origen_generacion)
    values (
        {literal(evento_id)}, {literal(equipaje_id)}, {literal(vuelo_id)},
        {literal(nodo)}, {literal(aeropuerto)}, {literal(tipo)}, {reloj(fecha)},
        'QR', 'CONFIRMADO', 'GENERADOR');
    """


def sql_alerta(
    caso_id: str,
    alerta_id: str,
    equipaje_id: str,
    vuelo_id: str,
    fecha_expr: str,
    *,
    aeropuerto: str = "SCL",
    prioridad: str = "MEDIA",
    tipo_alerta: str = "ENTREGA_NO_CONFIRMADA",
) -> str:
    ultimo = f"{aeropuerto}01"
    objetivo = f"{aeropuerto}02"
    return f"""
    begin;
    insert into public.caso_busqueda (
        caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso,
        origen_generacion)
    values (
        {literal(caso_id)}, {literal(equipaje_id)}, {literal(vuelo_id)},
        {fecha_expr}, {literal(aeropuerto)}, {literal(tipo_alerta)},
        {literal(ultimo)}, {literal(objetivo)}, 'ABIERTO', 'GENERADOR');
    insert into public.alerta (
        alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
        tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, prioridad,
        estado_alerta, origen_alerta, origen_generacion)
    values (
        {literal(alerta_id)}, {literal(caso_id)}, {literal(equipaje_id)},
        {literal(vuelo_id)}, {fecha_expr}, {literal(aeropuerto)},
        {literal(tipo_alerta)}, {literal(ultimo)}, {literal(objetivo)},
        {literal(prioridad)}, 'PENDIENTE_REVISION', 'DETECTOR', 'GENERADOR');
    commit;
    """


# -- Base de las pruebas ----------------------------------------------------


class BaseSimulacion(unittest.TestCase):
    pg: PostgresLocal
    base: str = BASE
    _ids = itertools.count(1)
    _alertas = itertools.count(1)

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    # -- consultas --------------------------------------------------------
    def escalar(self, sql: str) -> str:
        return self.pg.escalar(sql, base=self.base)

    def filas(self, sql: str) -> list[str]:
        return self.pg.filas(sql, base=self.base)

    def ejecutar(self, *sentencias: str) -> None:
        resultado = self.pg.psql("\n".join(sentencias), base=self.base)
        self.assertEqual(resultado.codigo, 0, resultado.error)

    def bloque(
        self,
        *sentencias: str,
        rol: str | None = None,
        claims_valor: dict | None = None,
        corte: str | None = None,
        confirmar: bool = False,
        usuario: str | None = None,
    ):
        lineas = ["\\set VERBOSITY verbose", "begin;"]
        if claims_valor is not _SIN_VALOR:
            lineas.append(claims_sql(claims_valor))
        if corte is not None:
            lineas.append(corte_sql(corte))
        if rol is not None:
            lineas.append(f"set local role {rol};")
        lineas += list(sentencias)
        lineas.append("commit;" if confirmar else "rollback;")
        return self.pg.psql(
            "\n".join(lineas), base=self.base, usuario=usuario or "postgres"
        )

    def intentar(self, *sentencias: str, usuario: str = "lote_offline"):
        lineas = [
            "\\set VERBOSITY verbose",
            "\\set ON_ERROR_STOP off",
            "begin;",
            *sentencias,
            "rollback;",
        ]
        return self.pg.psql(
            "\n".join(lineas), base=self.base, usuario=usuario
        )

    # -- fixtures ---------------------------------------------------------
    def crear_vuelo(self, **opciones) -> str:
        n = next(self._ids)
        vuelo_id = f"VUE-9{900000000 + n:010d}"
        self.ejecutar(sql_vuelo(vuelo_id, **opciones))
        return vuelo_id

    def crear_equipaje(self, vuelo_id: str, **opciones) -> str:
        n = next(self._ids)
        equipaje_id = f"BAG-9{900000000000 + n:012d}"
        self.ejecutar(sql_equipaje(equipaje_id, vuelo_id, **opciones))
        return equipaje_id

    def crear_escaneo(self, equipaje_id: str, vuelo_id: str, **opciones) -> str:
        n = next(self._ids)
        evento_id = f"EVT-9{9000000000000 + n:013d}"
        self.ejecutar(
            sql_escaneo(evento_id, equipaje_id, vuelo_id, **opciones)
        )
        return evento_id

    def crear_par(self, **opciones) -> tuple[str, str]:
        vuelo_id = self.crear_vuelo()
        equipaje_id = self.crear_equipaje(vuelo_id, **opciones)
        self.crear_escaneo(equipaje_id, vuelo_id)
        return equipaje_id, vuelo_id

    def crear_alerta(
        self,
        equipaje_id: str,
        vuelo_id: str,
        fecha_expr: str,
        *,
        aeropuerto: str = "SCL",
        prioridad: str = "MEDIA",
    ) -> str:
        n = next(self._alertas)
        caso_id = f"CAS-{90000 + n}"
        alerta_id = f"ALT-{90000 + n}"
        self.ejecutar(
            sql_alerta(
                caso_id,
                alerta_id,
                equipaje_id,
                vuelo_id,
                fecha_expr,
                aeropuerto=aeropuerto,
                prioridad=prioridad,
            )
        )
        return alerta_id

    # -- publicador vivo --------------------------------------------------
    def publicar(
        self,
        equipaje_id: str,
        vuelo_id: str,
        *,
        puntaje: str = "0.75",
        umbral: str = "0.474968",
        version: str = VERSION,
    ) -> dict:
        resultado = self.bloque(
            "select public.publicar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, {puntaje}::double precision, "
            f"{umbral}::double precision, {literal(version)})::text;",
            confirmar=True,
            usuario="lote_offline",
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        lineas = [linea for linea in resultado.salida.splitlines() if linea.strip()]
        return json.loads(lineas[-1])

    def cuarentenar(
        self,
        equipaje_id: str,
        vuelo_id: str,
        *,
        motivo: str = "PROYECCION_INVALIDA",
    ) -> dict:
        resultado = self.bloque(
            "select public.cuarentenar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, {literal(motivo)})::text;",
            confirmar=True,
            usuario="lote_offline",
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        lineas = [linea for linea in resultado.salida.splitlines() if linea.strip()]
        return json.loads(lineas[-1])

    def reintentar_cuarentena_ahora(self, equipaje_id: str, vuelo_id: str) -> None:
        self.ejecutar(
            "update public.puntaje_simulacion_cuarentena "
            "set reintentar_desde = now() - interval '1 second', "
            "ultimo_intento_en = now() - interval '2 seconds' "
            f"where equipaje_id = {literal(equipaje_id)} "
            f"and vuelo_id = {literal(vuelo_id)}"
        )

    def confirmar(self, equipaje_id: str, vuelo_id: str) -> dict:
        resultado = self.bloque(
            "select public.confirmar_publicacion_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)})::text;",
            confirmar=True,
            usuario="lote_offline",
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        lineas = [linea for linea in resultado.salida.splitlines() if linea.strip()]
        return json.loads(lineas[-1])

    def publicar_completo(self, equipaje_id: str, vuelo_id: str, **opciones) -> dict:
        """Puntaje en una transacción y evidencia real en otra (regla de 007)."""
        publicado = self.publicar(equipaje_id, vuelo_id, **opciones)
        self.assertEqual(publicado["estado"], "PUBLICADO", publicado)
        evidencia = self.confirmar(equipaje_id, vuelo_id)
        self.assertEqual(evidencia["estado"], "EVIDENCIADA", evidencia)
        return publicado

    # -- lector acotado ---------------------------------------------------
    def leer(self, alerta_id: str, *, claims_valor: dict | None, corte: str | None = None):
        resultado = self.bloque(
            "select coalesce(public.riesgo_publicado_alerta("
            f"{literal(alerta_id)})::text, 'NULL');",
            rol="api_app",
            claims_valor=claims_valor,
            corte=corte,
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        texto = resultado.salida.strip()
        return None if texto == "NULL" else json.loads(texto)


# -- Catálogo: procedencia explícita y funciones ----------------------------


class PruebasCatalogo(BaseSimulacion):
    def test_las_restricciones_distinguen_las_dos_procedencias(self):
        checks = {
            nombre: definicion
            for nombre, definicion in (
                linea.split("|", 1)
                for linea in self.filas(
                    "select conname, pg_get_constraintdef(oid) "
                    "from pg_constraint "
                    "where conrelid = 'public.puntaje_riesgo'::regclass "
                    "and contype = 'c'"
                )
            )
        }
        # Las dos restricciones de 005 siguen existiendo con su nombre; la de
        # partición se reemplaza por el par procedencia/partición.
        self.assertIn("puntaje_riesgo_procedencia_catalogo", checks)
        self.assertIn("LOTE_OFFLINE", checks["puntaje_riesgo_procedencia_catalogo"])
        self.assertIn(PROCEDENCIA_VIVA, checks["puntaje_riesgo_procedencia_catalogo"])
        par = checks["puntaje_riesgo_procedencia_particion"]
        self.assertIn("LOTE_OFFLINE", par)
        self.assertIn("particion = 'prueba'", par)
        self.assertIn(PROCEDENCIA_VIVA, par)
        self.assertIn("particion = 'vivo'", par)
        self.assertNotIn("puntaje_riesgo_particion_prueba", checks)
        # Las demás restricciones de 005 no cambian.
        for nombre in (
            "puntaje_riesgo_margen_finito",
            "puntaje_riesgo_umbral_finito",
            "puntaje_riesgo_corte_finito",
            "puntaje_riesgo_modelo_catalogo",
            "puntaje_riesgo_version_formato",
            "puntaje_riesgo_disponibilidad_evidenciada",
        ):
            self.assertIn(nombre, checks)

    def test_un_par_mezclado_de_procedencia_y_particion_se_rechaza(self):
        equipaje_id, vuelo_id = self.crear_par()
        for procedencia, particion in (
            ("LOTE_OFFLINE", PARTICION_VIVA),
            (PROCEDENCIA_VIVA, "prueba"),
        ):
            resultado = self.intentar(
                "insert into public.puntaje_riesgo ("
                "equipaje_id, vuelo_id, puntaje, umbral, modelo, version_modelo, "
                "procedencia, particion, corte_utc) values ("
                f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.5, 0.4, "
                f"'{MODELO}', {literal(VERSION)}, {literal(procedencia)}, "
                f"{literal(particion)}, now() - interval '2 hours');"
            )
            self.assertEqual(sqlstate(resultado.error), SQLSTATE_CHECK)
            self.assertIn("puntaje_riesgo_procedencia_particion", resultado.error)

    def test_el_publicador_no_acepta_tiempos_ni_procedencia_del_llamador(self):
        argumentos = self.escalar(
            "select pg_get_function_arguments("
            "'public.publicar_puntaje_simulacion(text,text,double precision,"
            "double precision,text)'::regprocedure)"
        )
        self.assertEqual(
            argumentos,
            "p_equipaje_id text, p_vuelo_id text, p_puntaje double precision, "
            "p_umbral double precision, p_version_modelo text",
        )
        self.assertNotIn("timestamp", argumentos.lower())
        self.assertNotIn("procedencia", argumentos.lower())
        confirmar = self.escalar(
            "select pg_get_function_arguments("
            "'public.confirmar_publicacion_simulacion(text,text)'::regprocedure)"
        )
        self.assertEqual(confirmar, "p_equipaje_id text, p_vuelo_id text")

    def test_las_funciones_son_security_definer_con_search_path_fijo(self):
        definiciones = {
            linea.split("|")[0]: linea
            for linea in self.filas(
                "select p.proname || '|' || p.prosecdef::text || '|' || "
                "coalesce(array_to_string(p.proconfig, ','), '') "
                "from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
                "where n.nspname = 'public' and p.proname in ("
                "'reloj_simulacion_generador', "
                "'candidatos_puntaje_simulacion', "
                "'publicar_puntaje_simulacion', "
                "'confirmar_publicacion_simulacion', "
                "'publicaciones_puntaje_simulacion_pendientes', "
                "'cuarentenar_puntaje_simulacion')"
            )
        }
        self.assertEqual(len(definiciones), 6)
        for nombre, linea in definiciones.items():
            campos = linea.split("|")
            self.assertEqual(campos[1], "true", nombre)
            self.assertIn("search_path=pg_catalog", campos[2], nombre)

    def test_la_cuarentena_tiene_rls_activa_sin_politicas(self):
        # Defensa en profundidad: RLS activa, sin políticas (fallo cerrado) y
        # ACL pública cerrada. La tabla solo se toca por las funciones
        # `security definer`, que corren como su dueño.
        self.assertEqual(
            self.escalar(
                "select relrowsecurity::text from pg_class "
                "where oid = 'public.puntaje_simulacion_cuarentena'::regclass"
            ),
            "true",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies "
                "where schemaname = 'public' "
                "and tablename = 'puntaje_simulacion_cuarentena'"
            ),
            "0",
        )
        for rol in ("api_app", "anon", "authenticated", "service_role"):
            for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                self.assertEqual(
                    self.escalar(
                        "select has_table_privilege("
                        f"'{rol}', 'public.puntaje_simulacion_cuarentena', "
                        f"'{privilegio}')"
                    ),
                    "f",
                    f"{rol} {privilegio}",
                )
        # El definer confiable sigue operando con RLS activa y sin políticas.
        equipaje_id, vuelo_id = self.crear_par()
        estado = self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual(estado["estado"], "CUARENTENADO")
        self.publicar_completo(equipaje_id, vuelo_id)

    def test_ninguna_funcion_lee_la_verdad_interna(self):
        for firma in FUNCIONES_NUEVAS:
            definicion = self.escalar(
                f"select pg_get_functiondef('{firma}'::regprocedure)"
            )
            self.assertNotIn("verdad_simulacion", definicion, firma)
            self.assertNotIn("incidencia_final", definicion, firma)

    def test_la_migracion_se_puede_reaplicar_sobre_filas_vivas(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        antes = self.filas(
            "select equipaje_id || '|' || procedencia || '|' || particion "
            "from public.puntaje_riesgo order by equipaje_id"
        )
        aplicada = self.pg.aplicar_migraciones(
            ("019_riesgo_simulacion.sql",), base=self.base
        )["019_riesgo_simulacion.sql"]
        self.assertEqual(aplicada.codigo, 0, aplicada.error)
        despues = self.filas(
            "select equipaje_id || '|' || procedencia || '|' || particion "
            "from public.puntaje_riesgo order by equipaje_id"
        )
        self.assertEqual(antes, despues)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "1",
        )

    def test_acl_minima_solo_por_funciones(self):
        # api_app no recibe tablas nuevas ni ejecuta las funciones nuevas: su
        # única capacidad sigue siendo el lector de 007.
        for tabla in (
            "public.puntaje_riesgo",
            "public.publicacion_puntaje_riesgo",
            "public.puntaje_simulacion_cuarentena",
        ):
            for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                self.assertEqual(
                    self.escalar(
                        f"select has_table_privilege('api_app', '{tabla}', "
                        f"'{privilegio}')"
                    ),
                    "f",
                    f"{tabla} {privilegio}",
                )
        for firma in FUNCIONES_NUEVAS:
            self.assertEqual(
                self.escalar(
                    f"select has_function_privilege('api_app', '{firma}', 'EXECUTE')"
                ),
                "f",
                firma,
            )
            self.assertEqual(
                self.escalar(
                    f"select has_function_privilege('service_role', '{firma}', "
                    "'EXECUTE')"
                ),
                "t",
                firma,
            )
        for rol in ("anon", "authenticated"):
            for firma in FUNCIONES_NUEVAS + (
                "public.reloj_simulacion_generador()",
            ):
                self.assertEqual(
                    self.escalar(
                        f"select has_function_privilege('{rol}', '{firma}', "
                        "'EXECUTE')"
                    ),
                    "f",
                    f"{rol} {firma}",
                )
        # El reloj interno tampoco lo ejecuta el publicador: sus funciones
        # `security definer` lo leen como dueñas.
        self.assertEqual(
            self.escalar(
                "select has_function_privilege('service_role', "
                "'public.reloj_simulacion_generador()', 'EXECUTE')"
            ),
            "f",
        )
        # La cuarentena no concede tabla ni al publicador: se entra por función.
        for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            self.assertEqual(
                self.escalar(
                    "select has_table_privilege('service_role', "
                    f"'public.puntaje_simulacion_cuarentena', '{privilegio}')"
                ),
                "f",
                f"service_role cuarentena {privilegio}",
            )
        # El lote offline conserva su escritura del puntaje de 005/007.
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', "
                "'public.puntaje_riesgo', 'INSERT')"
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', "
                "'public.publicacion_puntaje_riesgo', 'INSERT')"
            ),
            "t",
        )


# -- Publicador: datos mínimos, corte derivado, idempotencia ----------------


class PruebasPublicador(BaseSimulacion):
    def test_exige_identidad_confiable(self):
        equipaje_id, vuelo_id = self.crear_par()
        resultado = self.intentar(
            "select public.publicar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.75, 0.47, "
            f"{literal(VERSION)});",
            usuario="api_login",
        )
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_rechaza_datos_invalidos_sin_escribir(self):
        equipaje_id, vuelo_id = self.crear_par()
        casos = (
            ("puntaje NaN", "'NaN'::double precision", "0.47", literal(VERSION)),
            ("puntaje infinito", "'Infinity'::double precision", "0.47", literal(VERSION)),
            ("puntaje nulo", "null", "0.47", literal(VERSION)),
            ("umbral NaN", "0.75", "'NaN'::double precision", literal(VERSION)),
            ("umbral nulo", "0.75", "null", literal(VERSION)),
            ("versión vacía", "0.75", "0.47", "''"),
            ("versión con separador", "0.75", "0.47", "'x/y'"),
            ("versión nula", "0.75", "0.47", "null"),
        )
        for etiqueta, puntaje, umbral, version in casos:
            resultado = self.intentar(
                "select public.publicar_puntaje_simulacion("
                f"{literal(equipaje_id)}, {literal(vuelo_id)}, {puntaje}, "
                f"{umbral}, {version});"
            )
            self.assertEqual(
                sqlstate(resultado.error), SQLSTATE_PARAMETRO, f"{etiqueta}: {resultado.error}"
            )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_rechaza_una_maleta_que_no_es_del_generador(self):
        vuelo_id = self.crear_vuelo()
        equipaje_id = f"BAG-{900100 + next(self._ids):06d}"
        self.ejecutar(
            "insert into public.equipaje ("
            "equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min, "
            "peso_kg, tipo_equipaje, origen_generacion) values ("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, "
            f"{reloj("- interval '100 minutes'")}, 90, 23.50, 'Regular', "
            "'SEMILLA');"
        )
        resultado = self.intentar(
            "select public.publicar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.75, 0.47, "
            f"{literal(VERSION)});"
        )
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_FK)

    def test_no_publica_antes_del_corte_del_modelo(self):
        # Salida en el futuro: el corte (salida - 20 min) aún no se alcanza.
        vuelo_id = self.crear_vuelo(salida="+ interval '1 hour'")
        equipaje_id = self.crear_equipaje(
            vuelo_id, checkin="- interval '10 minutes'"
        )
        self.crear_escaneo(equipaje_id, vuelo_id, fecha="- interval '5 minutes'")
        resultado = self.intentar(
            "select public.publicar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.75, 0.47, "
            f"{literal(VERSION)});"
        )
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_CHECK)
        self.assertIn("corte", resultado.error)

    def test_sin_escaneo_al_corte_devuelve_no_elegible_sin_escribir(self):
        vuelo_id = self.crear_vuelo()
        equipaje_id = self.crear_equipaje(vuelo_id)
        resultado = self.bloque(
            "select public.publicar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.75, 0.47, "
            f"{literal(VERSION)})::text;",
            confirmar=True,
        )
        self.assertEqual(resultado.codigo, 0, resultado.error)
        lineas = [linea for linea in resultado.salida.splitlines() if linea.strip()]
        self.assertEqual(json.loads(lineas[-1])["estado"], "NO_ELEGIBLE")
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_publica_con_identidad_viva_y_un_solo_instante_del_servidor(self):
        equipaje_id, vuelo_id = self.crear_par()
        publicado = self.publicar_completo(equipaje_id, vuelo_id)
        self.assertEqual(publicado["estado"], "PUBLICADO")
        self.assertRegex(publicado["corte_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        fila = self.filas(
            "select procedencia || '|' || particion || '|' || modelo || '|' || "
            "version_modelo || '|' || "
            "to_char(corte_utc at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') "
            "from public.puntaje_riesgo "
            f"where equipaje_id = {literal(equipaje_id)}"
        )
        self.assertEqual(len(fila), 1)
        campos = fila[0].split("|")
        self.assertEqual(campos[:4], [PROCEDENCIA_VIVA, PARTICION_VIVA, MODELO, VERSION])
        # Corto = salida programada - 20 min, derivado por la base.
        self.assertEqual(publicado["corte_utc"], campos[4])
        evidencia = self.escalar(
            "select (pb.observado_en >= p.disponible_desde)::text || '|' || "
            "(pb.observado_en <= now())::text || '|' || "
            "(pb.observado_en >= p.corte_utc)::text || '|' || "
            "(pb.txid_insercion_puntaje = p.txid_insercion)::text "
            "from public.puntaje_riesgo p "
            "join public.publicacion_puntaje_riesgo pb "
            "on pb.equipaje_id = p.equipaje_id and pb.vuelo_id = p.vuelo_id "
            f"where p.equipaje_id = {literal(equipaje_id)}"
        )
        self.assertEqual(evidencia, "true|true|true|true")

    def test_doble_corrida_no_duplica_ni_reescribe(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        disponible = self.escalar(
            "select to_char(disponible_desde at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
            f"from public.puntaje_riesgo where equipaje_id = {literal(equipaje_id)}"
        )
        observado = self.escalar(
            "select to_char(observado_en at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
            "from public.publicacion_puntaje_riesgo "
            f"where equipaje_id = {literal(equipaje_id)}"
        )
        repetido = self.publicar(equipaje_id, vuelo_id)
        self.assertEqual(repetido["estado"], "YA_PUBLICADO")
        repetida = self.confirmar(equipaje_id, vuelo_id)
        self.assertEqual(repetida["estado"], "YA_EVIDENCIADA")
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "1",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "1",
        )
        self.assertEqual(
            self.escalar(
                "select to_char(disponible_desde at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
                "from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            disponible,
        )
        self.assertEqual(
            self.escalar(
                "select to_char(observado_en at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
                "from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            observado,
        )

    def test_no_toca_un_puntaje_de_otra_procedencia(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.ejecutar(
            "insert into public.puntaje_riesgo ("
            "equipaje_id, vuelo_id, puntaje, umbral, modelo, version_modelo, "
            "procedencia, particion, corte_utc) values ("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.5, 0.4, "
            f"'{MODELO}', {literal(VERSION)}, 'LOTE_OFFLINE', 'prueba', "
            f"{reloj("- interval '2 hours'")});"
        )
        resultado = self.publicar(equipaje_id, vuelo_id)
        self.assertEqual(resultado["estado"], "AJENO")
        confirmar = self.intentar(
            "select public.confirmar_publicacion_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)});"
        )
        self.assertEqual(sqlstate(confirmar.error), SQLSTATE_CHECK)
        self.assertEqual(
            self.escalar(
                "select procedencia from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "LOTE_OFFLINE",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_la_evidencia_no_se_puede_fabricar_en_la_misma_transaccion(self):
        equipaje_id, vuelo_id = self.crear_par()
        resultado = self.intentar(
            "select public.publicar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.75, 0.47, "
            f"{literal(VERSION)});",
            "select public.confirmar_publicacion_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)});",
        )
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_CHECK)
        self.assertIn("misma transacción", resultado.error)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.publicacion_puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_lista_pendientes_repara_una_evidencia_que_falto(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar(equipaje_id, vuelo_id)
        pendientes = self.filas(
            "select equipaje_id || '|' || vuelo_id from "
            "public.publicaciones_puntaje_simulacion_pendientes(500)"
        )
        self.assertIn(f"{equipaje_id}|{vuelo_id}", pendientes)
        self.confirmar(equipaje_id, vuelo_id)
        pendientes = self.filas(
            "select equipaje_id || '|' || vuelo_id from "
            "public.publicaciones_puntaje_simulacion_pendientes(500)"
        )
        self.assertNotIn(f"{equipaje_id}|{vuelo_id}", pendientes)


# -- Cuarentena: estado operativo, nunca un puntaje ------------------------


class PruebasCuarentena(BaseSimulacion):
    def test_no_marca_la_fila_como_puntuada_y_se_revisa(self):
        equipaje_id, vuelo_id = self.crear_par()
        primera = self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual(primera["estado"], "CUARENTENADO")
        self.assertEqual(primera["intentos"], 1)
        self.assertEqual(
            self.escalar(
                "select motivo || '|' || intentos || '|' || "
                "(reintentar_desde > now())::text "
                "from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "PROYECCION_INVALIDA|1|true",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )
        # El corte lo deriva la base, igual que en el publicador.
        corte = self.escalar(
            "select to_char(corte_utc at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') "
            "from public.puntaje_simulacion_cuarentena "
            f"where equipaje_id = {literal(equipaje_id)}"
        )
        self.assertRegex(corte, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        # Reintento: sube el contador y la espera, sin crear un puntaje.
        segunda = self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual(segunda["intentos"], 2)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )
        # Al publicarse de verdad, el publicador borra la cuarentena.
        publicado = self.publicar_completo(equipaje_id, vuelo_id)
        self.assertEqual(publicado["estado"], "PUBLICADO")
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_el_backoff_es_15_30_60_y_se_capa_en_24_horas(self):
        equipaje_id, vuelo_id = self.crear_par()

        def minutos() -> str:
            return self.escalar(
                "select round(extract(epoch from "
                "(reintentar_desde - ultimo_intento_en)) / 60)::text "
                "from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            )

        def intentos() -> str:
            return self.escalar(
                "select intentos::text "
                "from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            )

        self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual((intentos(), minutos()), ("1", "15"))
        self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual((intentos(), minutos()), ("2", "30"))
        self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual((intentos(), minutos()), ("3", "60"))
        # Con 10 intentos, 15 min * 2^9 = 32 h y el tope lo deja en 24 h.
        self.ejecutar(
            "update public.puntaje_simulacion_cuarentena set intentos = 9 "
            f"where equipaje_id = {literal(equipaje_id)}"
        )
        self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual((intentos(), minutos()), ("10", "1440"))
        # La cuarentena sigue sin ser un puntaje y el publicador la limpia.
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )
        self.publicar_completo(equipaje_id, vuelo_id)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_rechaza_motivos_fuera_de_catalogo_y_roles_no_confiables(self):
        equipaje_id, vuelo_id = self.crear_par()
        for motivo in ("OTRO", ""):
            resultado = self.intentar(
                "select public.cuarentenar_puntaje_simulacion("
                f"{literal(equipaje_id)}, {literal(vuelo_id)}, {literal(motivo)});"
            )
            self.assertEqual(sqlstate(resultado.error), SQLSTATE_PARAMETRO)
        resultado = self.intentar(
            "select public.cuarentenar_puntaje_simulacion("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, "
            "'PROYECCION_INVALIDA');",
            usuario="api_login",
        )
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO)
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )
        self.publicar_completo(equipaje_id, vuelo_id)

    def test_no_cuarentena_un_par_que_ya_tiene_puntaje(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        estado = self.cuarentenar(equipaje_id, vuelo_id)
        self.assertEqual(estado["estado"], "YA_PUNTUADO")
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_riesgo "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "1",
        )


# -- Selector: acotado, observado al corte y con avance estable -------------


class PruebasSelector(BaseSimulacion):
    base = BASE_SELECTOR

    def _candidatos(self, limite: int = 500) -> dict[str, dict]:
        filas = self.pg.filas(
            "select equipaje_id || '|' || vuelo_id || '|' || "
            "to_char(corte_utc at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') "
            "|| '|' || equipaje::text || '|' || vuelo::text || '|' || "
            "escaneos::text "
            "from public.candidatos_puntaje_simulacion(" + str(limite) + ")",
            base=self.base,
        )
        candidatos: dict[str, dict] = {}
        for fila in filas:
            equipaje_id, vuelo_id, corte, equipaje, vuelo, escaneos = fila.split("|", 5)
            candidatos[equipaje_id] = {
                "vuelo_id": vuelo_id,
                "corte_utc": corte,
                "equipaje": json.loads(equipaje),
                "vuelo": json.loads(vuelo),
                "escaneos": json.loads(escaneos),
            }
        return candidatos

    def test_solo_devuelve_maletas_elegibles_observadas_al_corte(self):
        elegible, vuelo = self.crear_par()
        sin_escaneo = self.crear_equipaje(vuelo)
        antes_del_corte = self.crear_equipaje(vuelo, checkin="- interval '10 minutes'")
        self.crear_escaneo(antes_del_corte, vuelo, fecha="+ interval '1 hour'")
        candidatos = self._candidatos()
        self.assertIn(elegible, candidatos)
        self.assertNotIn(sin_escaneo, candidatos)
        self.assertNotIn(antes_del_corte, candidatos)
        self.assertEqual(candidatos[elegible]["vuelo_id"], vuelo)
        self.assertEqual(
            set(candidatos[elegible]["equipaje"]),
            {"equipaje_id", "vuelo_id", "fecha_checkin_utc", "peso_kg", "tipo_equipaje"},
        )
        self.assertEqual(
            set(candidatos[elegible]["vuelo"]),
            {
                "vuelo_id",
                "salida_programada_utc",
                "fecha_operacion",
                "cantidad_equipajes",
            },
        )
        # Cierra el caso: la maleta ya puntuada deja de ser candidata.
        self.publicar(elegible, vuelo)

    def test_no_expone_escaneos_posteriores_al_corte(self):
        equipaje_id, vuelo_id = self.crear_par()
        posterior = self.crear_escaneo(
            equipaje_id,
            vuelo_id,
            tipo="CLASIFICACION_ORIGEN",
            fecha="- interval '10 minutes'",
            nodo="SCL02",
        )
        candidatos = self._candidatos()
        self.assertIn(equipaje_id, candidatos)
        escaneos = candidatos[equipaje_id]["escaneos"]
        corte = datetime.fromisoformat(
            candidatos[equipaje_id]["corte_utc"].replace("Z", "+00:00")
        )
        self.assertEqual([escaneo["tipo_evento"] for escaneo in escaneos], ["CHECKIN"])
        for escaneo in escaneos:
            self.assertLessEqual(
                datetime.fromisoformat(escaneo["fecha_hora_utc"]), corte
            )
        # El escaneo posterior al corte existe en la base, pero no se expone.
        self.assertIsNotNone(posterior)
        self.publicar(equipaje_id, vuelo_id)

    def test_respeta_el_limite_y_rechaza_limites_fuera_de_rango(self):
        primero, _ = self.crear_par()
        segundo, _ = self.crear_par()
        candidatos = self._candidatos(1)
        self.assertEqual(len(candidatos), 1)
        self.assertIn(next(iter(candidatos)), {primero, segundo})
        for limite in (0, -1, 501):
            resultado = self.intentar(
                f"select * from public.candidatos_puntaje_simulacion({limite});"
            )
            self.assertEqual(sqlstate(resultado.error), SQLSTATE_PARAMETRO)
        # El acumulado de los dos es visible con un límite mayor: avanzar no
        # pierde candidatos.
        todos = self._candidatos(500)
        self.assertIn(primero, todos)
        self.assertIn(segundo, todos)
        for equipaje_id in (primero, segundo):
            vuelo_id = todos[equipaje_id]["vuelo_id"]
            self.publicar(equipaje_id, vuelo_id)

    def test_las_maletas_sin_escaneo_no_agotan_el_limite(self):
        # Corte ya alcanzado y sin escaneo confirmado: NO_ELEGIBLE terminal.
        vuelo_id = self.crear_vuelo()
        for _ in range(30):
            self.crear_equipaje(vuelo_id)
        elegible, _ = self.crear_par()
        candidatos = self._candidatos(5)
        self.assertIn(elegible, candidatos)
        self.assertLessEqual(len(candidatos), 5)
        self.publicar(elegible, candidatos[elegible]["vuelo_id"])

    def test_exige_identidad_confiable(self):
        resultado = self.intentar(
            "select * from public.candidatos_puntaje_simulacion(1);",
            usuario="api_login",
        )
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_PERMISO)

    def test_la_cuarentena_vigente_libera_el_limite_y_se_revisa(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.assertIn(equipaje_id, self._candidatos())
        self.cuarentenar(equipaje_id, vuelo_id)
        self.assertNotIn(equipaje_id, self._candidatos())
        self.reintentar_cuarentena_ahora(equipaje_id, vuelo_id)
        self.assertIn(equipaje_id, self._candidatos())
        # Publicar de verdad la saca del barrido y limpia la cuarentena.
        self.publicar_completo(equipaje_id, vuelo_id)
        self.assertNotIn(equipaje_id, self._candidatos())
        self.assertEqual(
            self.escalar(
                "select count(*) from public.puntaje_simulacion_cuarentena "
                f"where equipaje_id = {literal(equipaje_id)}"
            ),
            "0",
        )

    def test_una_cuarentena_revisada_no_desplaza_a_una_nueva(self):
        vuelo_id = self.crear_vuelo()
        revisadas = []
        for _ in range(2):
            equipaje_id = self.crear_equipaje(vuelo_id)
            self.crear_escaneo(equipaje_id, vuelo_id)
            self.cuarentenar(equipaje_id, vuelo_id)
            self.reintentar_cuarentena_ahora(equipaje_id, vuelo_id)
            revisadas.append(equipaje_id)
        nueva = self.crear_equipaje(vuelo_id)
        self.crear_escaneo(nueva, vuelo_id)
        # Con una sola plaza, la fila que nunca se intentó va primero; las
        # revisadas (ya gastadas) no la desplazan.
        self.assertEqual(list(self._candidatos(1)), [nueva])
        for equipaje_id in revisadas + [nueva]:
            self.publicar_completo(equipaje_id, vuelo_id)

    def test_una_maleta_ya_puntuada_deja_de_ser_candidata(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar(equipaje_id, vuelo_id)
        self.assertNotIn(equipaje_id, self._candidatos())


# -- Lector: la rama viva conserva todas las guardas ------------------------


class PruebasLectorVivo(BaseSimulacion):
    def test_muestra_el_puntaje_vivo_si_la_observacion_precede_a_la_alerta(self):
        equipaje_id, vuelo_id = self.crear_par()
        publicado = self.publicar_completo(equipaje_id, vuelo_id)
        alerta_id = self.crear_alerta(equipaje_id, vuelo_id, "now()")
        variante = self.leer(alerta_id, claims_valor=OPERADOR_SCL)
        self.assertIsNotNone(variante)
        self.assertEqual(
            set(variante),
            {"disponible", "puntaje", "umbral", "supera_umbral", "modelo", "corte_utc"},
        )
        self.assertEqual(variante["disponible"], True)
        self.assertEqual(variante["puntaje"], 0.75)
        self.assertEqual(variante["umbral"], 0.474968)
        self.assertEqual(variante["supera_umbral"], True)
        self.assertEqual(variante["modelo"], MODELO)
        self.assertEqual(variante["corte_utc"], publicado["corte_utc"])

    def test_no_retrocede_una_publicacion_para_una_alerta_anterior(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        # Alerta ALTA emitida antes de que existiera la observación.
        alerta_id = self.crear_alerta(
            equipaje_id,
            vuelo_id,
            "(select pb.observado_en - interval '1 second' "
            "from public.publicacion_puntaje_riesgo pb "
            f"where pb.equipaje_id = {literal(equipaje_id)} "
            f"and pb.vuelo_id = {literal(vuelo_id)})",
            prioridad="ALTA",
        )
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))

    def test_no_expone_el_puntaje_vivo_fuera_del_canal_del_operador(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        alerta_id = self.crear_alerta(equipaje_id, vuelo_id, "now()")
        for claims_valor in (
            PASAJERO,
            PRESENTADOR,
            ROL_DESCONOCIDO,
            SOLO_USER_METADATA,
        ):
            self.assertIsNone(
                self.leer(alerta_id, claims_valor=claims_valor),
                claims_valor,
            )

    def test_no_expone_el_puntaje_vivo_de_otro_aeropuerto(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        alerta_id = self.crear_alerta(equipaje_id, vuelo_id, "now()")
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_LIM))

    def test_no_expone_el_puntaje_vivo_fuera_del_corte_de_la_transaccion(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar_completo(equipaje_id, vuelo_id)
        alerta_id = self.crear_alerta(equipaje_id, vuelo_id, "now()")
        corte = self.escalar(
            "select to_char((fecha_alerta_utc - interval '1 second') at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "
            f"from public.alerta where alerta_id = {literal(alerta_id)}"
        )
        self.assertIsNone(
            self.leer(alerta_id, claims_valor=OPERADOR_SCL, corte=literal(corte))
        )

    def test_exige_el_par_exacto_de_la_alerta(self):
        vuelo_id = self.crear_vuelo()
        puntuada = self.crear_equipaje(vuelo_id)
        self.crear_escaneo(puntuada, vuelo_id)
        self.publicar_completo(puntuada, vuelo_id)
        otra = self.crear_equipaje(vuelo_id)
        self.crear_escaneo(otra, vuelo_id)
        alerta_id = self.crear_alerta(otra, vuelo_id, "now()")
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))

    def test_no_muestra_una_fila_viva_sin_evidencia_observada(self):
        equipaje_id, vuelo_id = self.crear_par()
        self.publicar(equipaje_id, vuelo_id)
        alerta_id = self.crear_alerta(equipaje_id, vuelo_id, "now()")
        self.assertIsNone(self.leer(alerta_id, claims_valor=OPERADOR_SCL))


# -- Diferencial: el comportamiento offline de 007 no cambia ---------------


class PruebasDiferencialOffline(unittest.TestCase):
    """La misma matriz offline contra la base con 007 y la base con 019."""

    pg: PostgresLocal

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    def leer(self, base: str, alerta_id: str, claims_valor: dict, corte: str | None = None):
        lineas = [
            "\\set VERBOSITY verbose",
            "begin;",
            claims_sql(claims_valor),
        ]
        if corte is not None:
            lineas.append(corte_sql(corte))
        lineas += [
            "set local role api_app;",
            "select coalesce(public.riesgo_publicado_alerta("
            f"{literal(alerta_id)})::text, 'NULL');",
            "rollback;",
        ]
        resultado = self.pg.psql("\n".join(lineas), base=base)
        self.assertEqual(resultado.codigo, 0, resultado.error)
        return resultado.salida.splitlines()[-1] if resultado.salida.strip() else "NULL"

    def test_el_cambio_conserva_exactamente_el_comportamiento_offline(self):
        # El estado de cambio tiene 019 aplicada: si no, no hay nada que
        # comparar y la prueba falla (rojo), no se salta.
        self.assertEqual(
            self.pg.escalar(
                "select (to_regprocedure("
                "'public.candidatos_puntaje_simulacion(integer)') is not null)::text",
                base=BASE_DIFERENCIAL_019,
            ),
            "true",
        )
        casos = _casos_diferencial()
        for etiqueta, alerta_id, claims_valor, corte in casos:
            base = self.leer(BASE_DIFERENCIAL_007, alerta_id, claims_valor, corte)
            cambio = self.leer(BASE_DIFERENCIAL_019, alerta_id, claims_valor, corte)
            self.assertEqual(base, cambio, etiqueta)


def _casos_diferencial():
    """Matriz offline idéntica en ambas bases (ids creados por el fixture)."""
    return list(_CASOS_DIFERENCIAL)


_CASOS_DIFERENCIAL: list[tuple[str, str, dict, str | None]] = []


def _sembrar_diferencial(pg: PostgresLocal, base: str) -> list[tuple[str, str, dict, str | None]]:
    """Siembra la matriz offline en ``base`` y devuelve los casos del lector."""
    def ejecutar(sql: str) -> None:
        resultado = pg.psql(sql, base=base)
        if resultado.codigo != 0:
            raise RuntimeError(resultado.error)

    ejecutar(
        """
        begin;
        insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m) values
            ('SCL01', 'SCL', 'Check-in', 10.00, 10.00),
            ('SCL02', 'SCL', 'Faja de entrega', 40.00, 25.00),
            ('LIM01', 'LIM', 'Check-in', 12.00, 12.00),
            ('LIM02', 'LIM', 'Faja de entrega', 44.00, 28.00);
        commit;
        """
    )
    # Un vuelo por aeropuerto y una maleta por caso: ids fijos, fechas fijas
    # para que el JSON del lector sea comparable byte a byte.
    for indice, (vuelo_id, equipaje_id) in enumerate(
        (
            ("VUE-9001", "BAG-900101"),
            ("VUE-9002", "BAG-900201"),
            ("VUE-9003", "BAG-900301"),
            ("VUE-9004", "BAG-900401"),
        ),
        start=1,
    ):
        ejecutar(
            f"""
            insert into public.vuelo (
                vuelo_id, fecha_operacion, origen, destino, salida_programada_utc,
                salida_real_utc, llegada_programada_utc, llegada_real_utc,
                retraso_salida_min, retraso_llegada_min, cantidad_equipajes)
            values (
                {literal(vuelo_id)}, '2024-01-01', 'SCL', 'LIM',
                '2024-01-01T10:00:00Z', '2024-01-01T10:00:00Z',
                '2024-01-01T12:00:00Z', '2024-01-01T12:00:00Z', 0, 0, 4);
            insert into public.equipaje (
                equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min,
                peso_kg, tipo_equipaje)
            values (
                {literal(equipaje_id)}, {literal(vuelo_id)},
                '2024-01-01T08:00:00Z', 120, 23.50, 'Regular');
            """
        )

    def insertar_puntaje(equipaje_id: str, vuelo_id: str, corte: str) -> None:
        ejecutar(
            "insert into public.puntaje_riesgo ("
            "equipaje_id, vuelo_id, puntaje, umbral, modelo, version_modelo, "
            "procedencia, particion, corte_utc) values ("
            f"{literal(equipaje_id)}, {literal(vuelo_id)}, 0.75, 0.474968, "
            f"'{MODELO}', {literal(VERSION)}, 'LOTE_OFFLINE', 'prueba', "
            f"'{corte}');"
        )

    def insertar_evidencia(equipaje_id: str, vuelo_id: str) -> None:
        resultado = pg.psql(
            "begin;\ninsert into public.publicacion_puntaje_riesgo "
            f"(equipaje_id, vuelo_id) values ({literal(equipaje_id)}, "
            f"{literal(vuelo_id)});\ncommit;",
            base=base,
        )
        if resultado.codigo != 0:
            raise RuntimeError(resultado.error)

    def insertar_alerta(
        caso_id: str,
        alerta_id: str,
        equipaje_id: str,
        vuelo_id: str,
        fecha_expr: str,
        *,
        aeropuerto: str = "SCL",
        prioridad: str = "MEDIA",
    ) -> None:
        ultimo, objetivo = f"{aeropuerto}01", f"{aeropuerto}02"
        ejecutar(
            f"""
            begin;
            insert into public.caso_busqueda (
                caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
                tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, estado_caso)
            values (
                {literal(caso_id)}, {literal(equipaje_id)}, {literal(vuelo_id)},
                {fecha_expr}, {literal(aeropuerto)}, 'ENTREGA_NO_CONFIRMADA',
                {literal(ultimo)}, {literal(objetivo)}, 'ABIERTO');
            insert into public.alerta (
                alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc,
                aeropuerto, tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo,
                prioridad, estado_alerta, origen_alerta)
            values (
                {literal(alerta_id)}, {literal(caso_id)}, {literal(equipaje_id)},
                {literal(vuelo_id)}, {fecha_expr}, {literal(aeropuerto)},
                'ENTREGA_NO_CONFIRMADA', {literal(ultimo)}, {literal(objetivo)},
                {literal(prioridad)}, 'PENDIENTE_REVISION', 'PRUEBA');
            commit;
            """
        )

    # Caso 1 · visible: puntaje, evidencia y alerta posterior a la observación.
    insertar_puntaje("BAG-900101", "VUE-9001", "2024-01-01T09:00:00Z")
    insertar_evidencia("BAG-900101", "VUE-9001")
    insertar_alerta("CAS-90001", "ALT-90001", "BAG-900101", "VUE-9001", "now()")
    # Caso 2 · sin evidencia observada.
    insertar_puntaje("BAG-900201", "VUE-9002", "2024-01-01T09:00:00Z")
    insertar_alerta("CAS-90002", "ALT-90002", "BAG-900201", "VUE-9002", "now()")
    # Caso 3 · la alerta precede a la observación.
    insertar_puntaje("BAG-900301", "VUE-9003", "2024-01-01T09:00:00Z")
    insertar_evidencia("BAG-900301", "VUE-9003")
    insertar_alerta(
        "CAS-90003",
        "ALT-90003",
        "BAG-900301",
        "VUE-9003",
        "(select pb.observado_en - interval '1 second' "
        "from public.publicacion_puntaje_riesgo pb "
        "where pb.equipaje_id = 'BAG-900301' and pb.vuelo_id = 'VUE-9003')",
        prioridad="ALTA",
    )
    # Caso 4 · par sin puntaje (la alerta no tiene fila que leer).
    insertar_alerta("CAS-90004", "ALT-90004", "BAG-900401", "VUE-9004", "now()")

    return [
        ("visible", "ALT-90001", OPERADOR_SCL, None),
        ("visible otro aeropuerto", "ALT-90001", OPERADOR_LIM, None),
        ("visible pasajero", "ALT-90001", PASAJERO, None),
        ("visible presentador", "ALT-90001", PRESENTADOR, None),
        ("visible rol fuera de catálogo", "ALT-90001", ROL_DESCONOCIDO, None),
        ("visible solo user_metadata", "ALT-90001", SOLO_USER_METADATA, None),
        (
            "visible fuera del corte",
            "ALT-90001",
            OPERADOR_SCL,
            "(select fecha_alerta_utc - interval '1 second' "
            "from public.alerta where alerta_id = 'ALT-90001')",
        ),
        ("sin evidencia", "ALT-90002", OPERADOR_SCL, None),
        ("alerta anterior a la observación", "ALT-90003", OPERADOR_SCL, None),
        ("par sin puntaje", "ALT-90004", OPERADOR_SCL, None),
        ("identificador inválido", "ALT-0001", OPERADOR_SCL, None),
        ("identificador inexistente", "ALT-99999", OPERADOR_SCL, None),
    ]


# -- Arranque y cierre de la base desechable ------------------------------

_pg: PostgresLocal | None = None
_error_preparacion: str = ""


def _preparar_base(
    pg: PostgresLocal,
    base: str,
    migraciones: tuple[str, ...],
) -> None:
    """Aplica ``migraciones`` a ``base`` y falla con el primer error real.

    Los default ACL son **por base**, así que se reproducen en cada base
    desechable después de ``001`` (que crea ``api_app``) y antes del resto. Los
    roles de Supabase se crean en la primera base y quedan para el clúster.
    """
    if not migraciones or migraciones[0] != "001_esquema.sql":
        raise RuntimeError("la cadena de migraciones debe empezar por 001_esquema.sql")
    aplicadas = pg.aplicar_migraciones(("001_esquema.sql",), base=base)
    if aplicadas["001_esquema.sql"].codigo != 0:
        raise RuntimeError(
            f"001_esquema.sql: {aplicadas['001_esquema.sql'].error.strip()}"
        )
    privilegios = pg.simular_privilegios_por_defecto(base=base)
    if privilegios.codigo != 0:
        raise RuntimeError(f"privilegios por defecto: {privilegios.error.strip()}")
    resto = migraciones[1:]
    aplicadas = pg.aplicar_migraciones(resto, base=base)
    for nombre in resto:
        resultado = aplicadas.get(nombre)
        if resultado is None or resultado.codigo != 0:
            raise RuntimeError(
                f"{nombre}: {'' if resultado is None else resultado.error.strip()}"
            )


def setUpModule() -> None:
    global _pg, _error_preparacion
    if not MIGRACION_SIMULACION.is_file():
        _error_preparacion = f"falta la migración {MIGRACION_SIMULACION}"
        return
    try:
        _pg = PostgresLocal()
        _pg.iniciar()
        BaseSimulacion.pg = _pg
        PruebasDiferencialOffline.pg = _pg

        # Base principal: cadena real (sin 008/014, que exigen pg_cron) + 019.
        _preparar_base(_pg, BASE, MIGRACIONES_CADENA)
        _pg.psql(
            """
            do $$
            begin
                if not exists (select 1 from pg_roles where rolname = 'lote_offline') then
                    create role lote_offline login bypassrls in role service_role;
                end if;
                if not exists (select 1 from pg_roles where rolname = 'api_login') then
                    create role api_login login in role api_app;
                end if;
            end
            $$;
            grant usage on schema public to lote_offline, api_login;
            grant select on public.equipaje to lote_offline, api_login;
            """
        )
        relojes = _pg.psql(sql_relojes(), base=BASE)
        if relojes.codigo != 0:
            raise RuntimeError(f"relojes sintéticos: {relojes.error.strip()}")

        # Base limpia del selector: el barrido no debe verse contaminado por
        # los fixtures del publicador y del lector.
        creada = _pg.crear_base(BASE_SELECTOR)
        if creada.codigo != 0:
            raise RuntimeError(f"base del selector: {creada.error.strip()}")
        _preparar_base(_pg, BASE_SELECTOR, MIGRACIONES_CADENA)
        relojes = _pg.psql(sql_relojes(), base=BASE_SELECTOR)
        if relojes.codigo != 0:
            raise RuntimeError(f"relojes del selector: {relojes.error.strip()}")

        # Diferencial: estado base de 007 y estado con 019, misma matriz.
        for nombre in (BASE_DIFERENCIAL_007, BASE_DIFERENCIAL_019):
            creada = _pg.crear_base(nombre)
            if creada.codigo != 0:
                raise RuntimeError(f"base diferencial {nombre}: {creada.error.strip()}")
        _preparar_base(_pg, BASE_DIFERENCIAL_007, MIGRACIONES_BASE_007)
        _preparar_base(_pg, BASE_DIFERENCIAL_019, MIGRACIONES_CADENA)
    except Exception as error:
        _error_preparacion = str(error)
        return

    try:
        _CASOS_DIFERENCIAL[:] = _sembrar_diferencial(_pg, BASE_DIFERENCIAL_007)
        _sembrar_diferencial(_pg, BASE_DIFERENCIAL_019)
    except Exception as error:
        _error_preparacion = f"matriz diferencial: {error}"


def tearDownModule() -> None:
    if _pg is not None:
        _pg.detener()


if __name__ == "__main__":
    unittest.main(verbosity=2)
