#!/usr/bin/env python3
"""Pruebas del avance de simulación en SQL (T13 · S8).

Cubren las reglas verificables de ``S8`` y de ``AGENT.md`` §7.4, §5.5, §2 y §8
sobre una base desechable:

- **Inicialización explícita después de la semilla.** El reloj de demostración
  arranca en el límite de 5 minutos anterior a la primera lectura o alerta (si
  esa primera fila cae justo en un límite, un paso completo antes, para que la
  fila quede estrictamente después del reloj) y termina en el mayor instante del
  escenario (escaneo, alerta, reporte o resolución de incidencia). Sin semilla,
  sin alertas o sin las tablas requeridas falla con un error explícito en vez de
  inventar una línea de tiempo; una segunda inicialización se rechaza.
- **Pasos de 5 minutos.** Cada llamada avanza intervalos de 5 minutos, con
  ``p_pasos`` como presupuesto, recortados por el final del escenario y por
  ``hasta_utc`` (tope, no salto). ``paso`` cuenta los intervalos efectivamente
  recorridos, incluido el último intervalo parcial recortado por el tope. Un
  ``hasta_utc`` anterior al reloj se rechaza y uno igual no avanza.
- **Campos heredados.** ``eventos_generados`` y ``alertas_generadas`` cuentan
  los escaneos confirmados y las alertas que *pasan a ser visibles* en
  ``(reloj_anterior, reloj_nuevo]``; no son filas generadas por el simulador.
- **Estado terminal.** Al llegar al final el estado es ``TERMINAL``, el reloj y
  ``paso`` se congelan, ``proximo_paso_utc`` es ``null`` y las llamadas nuevas
  son no-ops idempotentes que igual registran su clave.
- **Idempotencia, conflicto y concurrencia.** Un ``pg_advisory_xact_lock`` por
  simulación serializa; repetir alcance + clave devuelve el mismo ``datos`` con
  ``idempotente: true`` sin escribir; la misma clave con otra carga produce un
  conflicto determinista (``LAT01``, futuro 409); el alcance del principal es el
  de la ruta para ``MANUAL`` y un espacio confiable aparte para el cron.
- **Sin escrituras de semilla ni de verdad.** La simulación solo mueve su propio
  reloj: ni inserta ni actualiza ``evento_escaneo``, ``alerta``, ``incidencia``,
  ``caso_busqueda``, ``equipaje`` o ``interno.verdad_simulacion``.
- **Mínimo privilegio.** ``api_app`` solo ejecuta el avance; no inicializa ni
  escribe tablas. ``anon``, ``authenticated`` y ``PUBLIC`` no conservan
  privilegios (incluidos los que Supabase concede por defecto a objetos nuevos)
  y los objetos ajenos al piloto mantienen los suyos.

Ejecución (solo la biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/simulacion_db -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito. Los CSV de
``datasets/`` se leen en solo lectura: nunca se escribe en el árbol de trabajo.
"""

from __future__ import annotations

import csv
import json
import re
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pg_local import BASE, BASE_PATRON, MIGRACION_SIMULACION, MIGRACIONES_PREVIAS, PostgresLocal

RAIZ = Path(__file__).resolve().parents[3]
DIR_DATOS = RAIZ / "datasets"

SIM = "SIM-PILOTO-2026"
#: Principal ya autenticado por la guarda de la ruta (§8): el ``sub`` del JWT.
PRINCIPAL = "3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f"
PRINCIPAL_OTRO = "7b1d2f4a-5c6e-4a8b-9c0d-1e2f3a4b5c6d"
CLAVE_1 = "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"
CLAVE_2 = "5b2f7c1d-9a3e-4c6b-8d0f-2e4a6b8c0d1f"
CLAVE_CRON = "cron:202611181410"

SQLSTATE_CONFLICTO = "LAT01"
SQLSTATE_RELOJ = "LAT02"
SQLSTATE_SIN_INICIALIZAR = "LAT03"
SQLSTATE_YA_INICIALIZADA = "LAT04"
SQLSTATE_SEMILLA = "LAT05"
SQLSTATE_PERMISO = "42501"
SQLSTATE_CANCELADO = "57014"

PASAJERO = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

CORTE_TODAS = "2026-10-02T00:00:00Z"


def _claims(sub: str, rol: str, aeropuerto: str | None = None) -> dict:
    app_metadata = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return {"sub": sub, "app_metadata": app_metadata}


CLAIMS_PASAJERO = _claims(PASAJERO, "pasajero", "SCL")
CLAIMS_OPERADOR_SCL = _claims(OPERADOR, "operador", "SCL")
CLAIMS_OPERADOR_LIM = _claims(OPERADOR, "operador", "LIM")
CLAIMS_PRESENTADOR = _claims(PRESENTADOR, "presentador")
#: Claims que fija la ruta ya autenticada para el avance manual (§8).
CLAIMS_SIMULACION = _claims(PRINCIPAL, "operador", "SCL")
#: Sentinela: ``avanzar`` deduce los claims del alcance del operador.
AUTO = object()


def claims_de_operador(
    principal: str | None = PRINCIPAL, aeropuerto: str | None = "SCL"
) -> dict:
    """Claims de un operador ya verificado, con el ``sub`` como alcance."""
    return _claims(principal or PRINCIPAL, "operador", aeropuerto)


# -- CSV reales, en solo lectura --------------------------------------------


def _leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


VUELOS_COLUMNAS, VUELOS = _leer_csv("base", "vuelos.csv")
EQUIPAJES_COLUMNAS, EQUIPAJES = _leer_csv("base", "equipajes.csv")
NODOS_COLUMNAS, NODOS = _leer_csv("busqueda", "nodos.csv")
ESCANEOS_COLUMNAS, ESCANEOS = _leer_csv("base", "eventos_escaneo.csv")
INCIDENCIAS_COLUMNAS, INCIDENCIAS = _leer_csv("base", "incidencias.csv")
CASOS_COLUMNAS, CASOS = _leer_csv("busqueda", "casos_busqueda.csv")
ALERTAS_COLUMNAS, ALERTAS = _leer_csv("agentes", "alertas.csv")


def _instante(valor: str) -> datetime:
    return datetime.fromisoformat(valor.replace("Z", "+00:00"))


def _epoch(instante: datetime) -> int:
    return int(instante.timestamp())


def _iso(instante: datetime) -> str:
    return instante.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _literal(valor: str | None) -> str:
    if valor is None:
        return "null"
    return "'" + valor.replace("'", "''") + "'"


def _insertar(
    tabla: str,
    columnas: list[str],
    filas: list[dict[str, str]],
    nulos: tuple[str, ...] = (),
) -> str:
    def valor(columna: str, fila: dict[str, str]) -> str:
        dato = fila[columna]
        return "null" if columna in nulos and dato == "" else _literal(dato)

    valores = ",\n".join(
        "(" + ", ".join(valor(columna, fila) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def sql_semilla() -> str:
    """Carga la semilla real completa que necesita la línea de tiempo.

    Respeta el orden de claves foráneas de §7.2 para las tablas que participan:
    vuelo → equipaje → nodo → evento_escaneo → incidencia → caso_busqueda →
    alerta. No usa el importador (esta prueba comprueba el esquema y el avance,
    no T04) y no toca ``conexion`` ni ``lote_importacion``, que no intervienen
    en el reloj de demostración.
    """
    partes = [
        _insertar("vuelo", VUELOS_COLUMNAS, VUELOS),
        _insertar("equipaje", EQUIPAJES_COLUMNAS, EQUIPAJES),
        _insertar("nodo", NODOS_COLUMNAS, NODOS),
        _insertar("evento_escaneo", ESCANEOS_COLUMNAS, ESCANEOS),
        _insertar("incidencia", INCIDENCIAS_COLUMNAS, INCIDENCIAS,
                  nulos=("fecha_resolucion_utc",)),
        _insertar("caso_busqueda", CASOS_COLUMNAS, CASOS),
        _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
    ]
    return "\n".join(["begin;", *partes, "commit;"])


SQL_SEMILLA = sql_semilla()

# -- Valores esperados de la línea de tiempo, derivados de los CSV ----------

ESCANEO_MIN = min(_instante(fila["fecha_hora_utc"]) for fila in ESCANEOS)
ESCANEO_MAX = max(_instante(fila["fecha_hora_utc"]) for fila in ESCANEOS)
ALERTA_MIN = min(_instante(fila["fecha_alerta_utc"]) for fila in ALERTAS)
ALERTA_MAX = max(_instante(fila["fecha_alerta_utc"]) for fila in ALERTAS)
INCIDENCIAS_FIN = max(
    [_instante(fila["fecha_reporte_utc"]) for fila in INCIDENCIAS]
    + [
        _instante(fila["fecha_resolucion_utc"])
        for fila in INCIDENCIAS
        if fila["fecha_resolucion_utc"]
    ]
)
FIN = max(ESCANEO_MAX, ALERTA_MAX, INCIDENCIAS_FIN)


def _limite_5min(instante: datetime) -> datetime:
    return instante.replace(minute=instante.minute - instante.minute % 5,
                            second=0, microsecond=0)


def _inicio_esperado(primera: datetime) -> datetime:
    limite = _limite_5min(primera)
    # Si la primera fila cae justo en el límite, se arranca un paso completo
    # antes: así queda estrictamente después del reloj y su intervalo la cuenta.
    return limite - timedelta(minutes=5) if limite == primera else limite


INICIO = _inicio_esperado(min(ESCANEO_MIN, ALERTA_MIN))
PASOS_HASTA_FIN = -(-int((FIN - INICIO).total_seconds()) // 300)


def _ventana(desde: datetime, hasta: datetime) -> tuple[int, int]:
    """Escaneos confirmados y alertas que pasan a ser visibles en ``(desde, hasta]``."""
    escaneos = sum(
        1
        for fila in ESCANEOS
        if fila["resultado_lectura"] == "CONFIRMADO"
        and desde < _instante(fila["fecha_hora_utc"]) <= hasta
    )
    alertas = sum(
        1
        for fila in ALERTAS
        if desde < _instante(fila["fecha_alerta_utc"]) <= hasta
    )
    return escaneos, alertas


# -- SQL compartido ---------------------------------------------------------

ESTADO_SQL = (
    "select paso || '|' || extract(epoch from reloj_utc)::bigint::text || '|' || "
    "estado || '|' || extract(epoch from inicio_utc)::bigint::text || '|' || "
    "extract(epoch from fin_utc)::bigint::text "
    f"from public.simulacion where simulacion_id = '{SIM}';"
)

CONTEO_SQL = "select count(*) from public.simulacion;"
EJECUCIONES_SQL = "select count(*) from public.simulacion_ejecucion;"

HUELLA_SEMILLA_SQL = """
select (select count(*) from public.evento_escaneo)::text || '|' ||
       (select md5(string_agg(evento_id || fecha_hora_utc::text, ',' order by evento_id))
          from public.evento_escaneo) || '|' ||
       (select count(*) from public.equipaje)::text || '|' ||
       (select count(*) from public.alerta)::text || '|' ||
       (select md5(string_agg(alerta_id, ',' order by alerta_id)) from public.alerta) || '|' ||
       (select count(*) from public.incidencia)::text || '|' ||
       (select count(*) from public.caso_busqueda)::text || '|' ||
       (select md5(coalesce(string_agg(equipaje_id || verdad::text || generado_en::text,
                                      ',' order by equipaje_id), ''))
          from interno.verdad_simulacion);
"""


def llamada(
    *,
    pasos: int | None = 1,
    clave: str | None = None,
    origen: str | None = "MANUAL",
    alcance: str | None = PRINCIPAL,
    hasta: str | None = None,
) -> str:
    """Construye la llamada a ``public.avanzar_simulacion`` con argumentos nombrados."""
    argumentos: list[str] = []
    if pasos is not None:
        argumentos.append(f"p_pasos => {pasos}")
    if clave is not None:
        argumentos.append(f"p_clave_idempotencia => {_literal(clave)}")
    if origen is not None:
        argumentos.append(f"p_origen => {_literal(origen)}")
    if alcance is not None:
        argumentos.append(f"p_alcance => {_literal(alcance)}")
    if hasta is not None:
        argumentos.append(f"p_hasta_utc => {_literal(hasta)}::timestamptz")
    return "public.avanzar_simulacion(" + ", ".join(argumentos) + ")"


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


def bloque_claims(claims: dict | None) -> str:
    """Fija los claims como el API lo hace (§8), solo para la transacción."""
    carga = "" if claims is None else json.dumps(
        claims, separators=(",", ":"), ensure_ascii=False
    )
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def bloque_corte(corte: str) -> str:
    return (
        "do $corte$ begin perform set_config('request.corte_utc', "
        f"$valor${corte}$valor$, true); end $corte$;"
    )


def _en_hilo(pg: PostgresLocal, sql: str, destino: dict, clave: str) -> None:
    destino[clave] = pg.psql(sql)


# -- Preparación del módulo -------------------------------------------------

pg = PostgresLocal()
_error_preparacion: str | None = None


def setUpModule() -> None:  # noqa: N802 (nombre que exige unittest)
    global _error_preparacion
    try:
        pg.iniciar()
        pg.crear_base(BASE_PATRON)
        for base in (BASE, BASE_PATRON):
            aplicadas = pg.aplicar_migraciones(MIGRACIONES_PREVIAS, base=base)
            for nombre, resultado in aplicadas.items():
                if resultado.codigo != 0:
                    raise RuntimeError(
                        f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
                    )
            for paso in (pg.simular_privilegios_por_defecto(base),
                         pg.crear_objetos_ajenos(base),
                         pg.cargar_semilla(SQL_SEMILLA, base=base)):
                if paso.codigo != 0:
                    raise RuntimeError(
                        f"la preparación de {base} falló: {paso.error.strip()}"
                    )
    except Exception as error:  # noqa: BLE001 - se reporta como fallo, no como error
        _error_preparacion = f"no se pudo preparar la base desechable: {error}"
        pg.detener()
        return

    aplicada = pg.aplicar_migraciones((MIGRACION_SIMULACION.name,))[MIGRACION_SIMULACION.name]
    if aplicada.codigo != 0:
        _error_preparacion = (
            "la migración 004_simulacion.sql no se pudo aplicar: "
            f"{aplicada.error.strip()}"
        )
        pg.detener()
        return

    # Identidades de login reales: el API (miembro de api_app) y el planificador
    # (miembro de service_role). Solo existen en la base desechable.
    sesiones = pg.crear_sesiones_confiables(BASE)
    if sesiones.codigo != 0:
        _error_preparacion = (
            "no se pudieron crear las identidades de sesión de prueba: "
            f"{sesiones.error.strip()}"
        )
        pg.detener()
        return

    concesion = pg.conceder_inicializador_a_sesion_no_confiable(BASE)
    if concesion.codigo != 0:
        _error_preparacion = (
            "no se pudo preparar la concesión del inicializador: "
            f"{concesion.error.strip()}"
        )
        pg.detener()
        return

    inicializada = pg.psql("select public.inicializar_simulacion();")
    if inicializada.codigo != 0:
        _error_preparacion = (
            "la inicialización de la simulación falló: "
            f"{inicializada.error.strip()}"
        )
        pg.detener()
        return

    # Canario de la verdad del simulador: si el avance la escribiera, la huella
    # de la semilla cambiaría. Se carga una sola vez, como propietario.
    canario = pg.psql(
        "insert into interno.verdad_simulacion (equipaje_id, verdad, generado_en) "
        "values ('BAG-000001', '{\"canario\": true}'::jsonb, "
        "'2026-01-01T00:00:00Z') on conflict (equipaje_id) do nothing;"
    )
    if canario.codigo != 0:
        _error_preparacion = f"no se pudo cargar el canario: {canario.error.strip()}"
        pg.detener()


def tearDownModule() -> None:  # noqa: N802
    pg.detener()


class SimulacionBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable creado en ``setUpModule``."""

    pg = pg

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    # -- consultas como propietario (rol de migraciones) --------------------
    def psql_ok(self, sql: str, base: str = BASE) -> str:
        resultado = self.pg.psql(sql, base=base)
        if resultado.codigo != 0:
            self.fail(f"la sentencia debía aceptarse: {resultado.error.strip()}")
        return resultado.salida

    def filas(self, sql: str, base: str = BASE) -> list[str]:
        return self.pg.filas(sql, base=base)

    def estado(self, base: str = BASE) -> dict:
        paso, reloj, estado, inicio, fin = self.pg.escalar(ESTADO_SQL, base=base).split("|")
        return {
            "paso": int(paso),
            "reloj": int(reloj),
            "estado": estado,
            "inicio": int(inicio),
            "fin": int(fin),
        }

    def ejecuciones(self, base: str = BASE) -> int:
        return int(self.pg.escalar(EJECUCIONES_SQL, base=base))

    # -- avance dentro de una transacción que se revierte -------------------
    def avanzar(
        self,
        *consultas: str,
        base: str = BASE,
        claims=AUTO,
        **kwargs,
    ) -> tuple[dict, list[str]]:
        """Ejecuta el avance y las consultas pedidas, y revierte todo al final.

        Así cada prueba observa el avance y el estado resultante sin alterar el
        estado compartido del módulo: una transacción por avance, verificado.
        Para ``MANUAL`` fija, como la ruta, los claims del operador ya
        verificado en la misma transacción; ``claims=None`` los omite y
        ``claims={...}`` permite cualquier otro contexto.
        """
        contexto = claims
        if contexto is AUTO:
            alcance = kwargs.get("alcance", PRINCIPAL)
            origen = kwargs.get("origen", "MANUAL")
            contexto = claims_de_operador(alcance) if origen == "MANUAL" else None
        sentencias = [bloque_claims(contexto)] if contexto is not None else []
        sentencias += [f"select ({llamada(**kwargs)})::text;", *consultas]
        salida = self.psql_ok("\n".join(["begin;", *sentencias, "rollback;"]), base=base)
        lineas = [linea for linea in salida.splitlines() if linea != ""]
        return json.loads(lineas[0]), lineas[1:]

    # -- sentencias que deben fallar sin dejar rastro ----------------------
    def con_error(
        self,
        preparacion: str,
        sentencia: str,
        *despues: str,
        base: str = BASE,
        claims: dict | None = None,
    ) -> tuple[str, list[str]]:
        """Ejecuta ``preparacion`` y luego la sentencia que debe fallar.

        Deja un ``SAVEPOINT`` después de la preparación, revierte hasta él y
        comprueba ``despues`` en la misma transacción antes del ``ROLLBACK``:
        el rechazo no puede dejar cambios a medias. ``claims`` fija el contexto
        de operador en la transacción, igual que la ruta.
        """
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            *( [bloque_claims(claims)] if claims is not None else [] ),
            preparacion,
            "savepoint antes_de_la_sentencia;",
            sentencia,
            "rollback to savepoint antes_de_la_sentencia;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql, base=base)
        lineas = [linea for linea in resultado.salida.splitlines() if linea != ""]
        # Solo interesan las comprobaciones posteriores al rechazo: la
        # preparación también puede imprimir su respuesta.
        salidas = lineas[-len(despues):] if despues else []
        return resultado.error, salidas

    def falla(
        self,
        sentencia: str,
        *despues: str,
        base: str = BASE,
        claims: dict | None = None,
    ) -> tuple[str, list[str]]:
        return self.con_error("", sentencia, *despues, base=base, claims=claims)

    # -- límite de identidad de sesión --------------------------------------
    def identidad_rechazada(
        self, usuario: str, sentencia: str, *despues: str
    ) -> tuple[str, list[str]]:
        """Ejecuta ``sentencia`` con ``session_user = usuario`` y la espera rechazada.

        Cambia la identidad **de sesión** (``set session authorization``), no
        solo ``current_user``: es la frontera real que verifica esta unidad. El
        cambio es transaccional, así que se deshace con el ``ROLLBACK`` y la
        base compartida no cambia. Las comprobaciones ``despues`` corren ya con
        el propietario, para leer el reloj.
        """
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            "savepoint antes_de_la_identidad;",
            f"set session authorization {usuario};",
            sentencia,
            "rollback to savepoint antes_de_la_identidad;",
            "reset session authorization;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        lineas = [linea for linea in resultado.salida.splitlines() if linea != ""]
        salidas = lineas[-len(despues):] if despues else []
        return resultado.error, salidas

    def identidad_exitosa(self, usuario: str, *sentencias: str) -> list[str]:
        """Ejecuta ``sentencias`` con ``session_user = usuario`` y exige éxito."""
        sql = "\n".join([
            "begin;",
            f"set session authorization {usuario};",
            *sentencias,
            "rollback;",
        ])
        salida = self.psql_ok(sql)
        return [linea for linea in salida.splitlines() if linea != ""]

    # -- sentencias por rol -------------------------------------------------
    def permite_como(self, rol: str, *sentencias: str) -> str:
        sql = "\n".join(["begin;", f"set local role {rol};", *sentencias, "rollback;"])
        return self.psql_ok(sql)

    def deniega_como(self, rol: str, *sentencias: str) -> str:
        sql = "\n".join([
            r"\set VERBOSITY verbose", "begin;", f"set local role {rol};",
            *sentencias, "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertNotEqual(
            resultado.codigo, 0, f"{rol} debía ser rechazado y se aceptó"
        )
        return resultado.error

    def leer_alertas_como(self, claims: dict | None, filtro: str = "true",
                         base: str = BASE) -> int:
        sql = "\n".join([
            "begin;", bloque_claims(claims), bloque_corte(CORTE_TODAS),
            "set local role api_app;",
            f"select count(*) from public.alerta where {filtro};",
            "rollback;",
        ])
        salida = self.psql_ok(sql, base=base)
        return int([linea for linea in salida.splitlines() if linea != ""][0])


# -- Inicialización ---------------------------------------------------------


class PruebasInicializacion(SimulacionBase):
    def test_arranca_en_el_limite_de_5_min_anterior_a_la_primera_fila(self):
        estado = self.estado()
        self.assertEqual(estado["reloj"], _epoch(INICIO))
        self.assertEqual(estado["inicio"], _epoch(INICIO))
        self.assertEqual(estado["paso"], 0)
        self.assertEqual(estado["estado"], "EN_CURSO")
        self.assertEqual(estado["reloj"] % 300, 0)

    def test_el_limite_terminal_es_el_ultimo_instante_del_escenario(self):
        self.assertEqual(self.estado()["fin"], _epoch(FIN))
        self.assertEqual(FIN, max(ESCANEO_MAX, ALERTA_MAX, INCIDENCIAS_FIN))

    def test_la_primera_fila_queda_estrictamente_despues_del_reloj(self):
        primera = min(ESCANEO_MIN, ALERTA_MIN)
        self.assertLess(self.estado()["reloj"], _epoch(primera))
        self.assertLessEqual(_epoch(primera), self.estado()["reloj"] + 300)

    def test_la_primera_fila_en_un_limite_exacto_retrasa_un_paso_completo(self):
        """Con la fila justo en un límite, el reloj arranca un paso antes."""
        sql = "\n".join([
            "begin;",
            "delete from public.simulacion_ejecucion;",
            "delete from public.simulacion;",
            "insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id, "
            "nodo_id, aeropuerto, tipo_evento, fecha_hora_utc, tecnologia, "
            "resultado_lectura) select 'EVT-0999999', equipaje_id, vuelo_id, "
            "nodo_id, aeropuerto, tipo_evento, '2026-06-01T00:00:00Z', "
            "tecnologia, resultado_lectura from public.evento_escaneo limit 1;",
            "select ((public.inicializar_simulacion() ->> 'reloj_utc'))::text;",
            "rollback;",
        ])
        salida = self.psql_ok(sql)
        self.assertEqual(
            [linea for linea in salida.splitlines() if linea != ""],
            ["2026-05-31T23:55:00Z"],
        )

    def test_la_primera_fila_fuera_de_un_limite_conserva_su_intervalo(self):
        sql = "\n".join([
            "begin;",
            "delete from public.simulacion_ejecucion;",
            "delete from public.simulacion;",
            "insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id, "
            "nodo_id, aeropuerto, tipo_evento, fecha_hora_utc, tecnologia, "
            "resultado_lectura) select 'EVT-0999999', equipaje_id, vuelo_id, "
            "nodo_id, aeropuerto, tipo_evento, '2026-06-01T00:03:00Z', "
            "tecnologia, resultado_lectura from public.evento_escaneo limit 1;",
            "select ((public.inicializar_simulacion() ->> 'reloj_utc'))::text;",
            "rollback;",
        ])
        salida = self.psql_ok(sql)
        self.assertEqual(
            [linea for linea in salida.splitlines() if linea != ""],
            ["2026-06-01T00:00:00Z"],
        )

    def test_rechaza_una_segunda_inicializacion(self):
        antes = self.estado()
        error, salidas = self.falla(
            "select public.inicializar_simulacion();", ESTADO_SQL, CONTEO_SQL
        )
        self.assertEqual(sqlstate(error), SQLSTATE_YA_INICIALIZADA)
        self.assertIn("ya está inicializada", error)
        self.assertEqual(salidas[0], f"0|{antes['reloj']}|EN_CURSO|{antes['inicio']}|{antes['fin']}")
        self.assertEqual(salidas[1], "1")

    def test_falla_sin_escaneos_sin_inventar_linea_de_tiempo(self):
        error, salidas = self.falla(
            "truncate public.evento_escaneo; select public.inicializar_simulacion();",
            ESTADO_SQL,
            CONTEO_SQL,
            "select (select count(*) from public.evento_escaneo)::text;",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_SEMILLA)
        self.assertIn("escaneos", error)
        self.assertEqual(salidas[1], "1")
        self.assertEqual(salidas[2], str(len(ESCANEOS)))

    def test_falla_sin_alertas_sin_inventar_linea_de_tiempo(self):
        error, salidas = self.falla(
            "truncate public.alerta; select public.inicializar_simulacion();",
            ESTADO_SQL,
            CONTEO_SQL,
            "select (select count(*) from public.alerta)::text;",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_SEMILLA)
        self.assertIn("alertas", error)
        self.assertEqual(salidas[1], "1")
        self.assertEqual(salidas[2], str(len(ALERTAS)))

    def test_falla_si_falta_la_carga_de_alertas(self):
        error, salidas = self.falla(
            "drop table public.alerta; select public.inicializar_simulacion();",
            ESTADO_SQL,
            "select (select count(*) from public.alerta)::text;",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_SEMILLA)
        self.assertIn("003_alerta.sql", error)
        self.assertEqual(salidas[1], str(len(ALERTAS)))


# -- Avance del reloj -------------------------------------------------------


class PruebasAvance(SimulacionBase):
    def test_avanza_un_paso_de_cinco_minutos_y_cuenta_el_intervalo(self):
        esperados = _ventana(INICIO, INICIO + timedelta(minutes=5))
        datos, (fila,) = self.avanzar(ESTADO_SQL, pasos=1, clave=CLAVE_1)
        self.assertEqual(datos["simulacion_id"], SIM)
        self.assertEqual(datos["paso"], 1)
        self.assertEqual(datos["reloj_utc"], _iso(INICIO + timedelta(minutes=5)))
        self.assertEqual(datos["estado"], "EN_CURSO")
        self.assertFalse(datos["idempotente"])
        self.assertEqual(datos["proximo_paso_utc"], _iso(INICIO + timedelta(minutes=10)))
        self.assertGreater(esperados[0], 0)
        self.assertEqual(
            (datos["eventos_generados"], datos["alertas_generadas"]), esperados
        )
        self.assertEqual(
            fila,
            f"1|{_epoch(INICIO) + 300}|EN_CURSO|{_epoch(INICIO)}|{_epoch(FIN)}",
        )

    def test_paso_cuenta_los_intervalos_recorridos_y_su_ventana(self):
        esperados = _ventana(INICIO, INICIO + timedelta(minutes=15))
        datos, (fila,) = self.avanzar(ESTADO_SQL, pasos=3, clave=CLAVE_1)
        self.assertEqual(datos["paso"], 3)
        self.assertEqual(datos["reloj_utc"], _iso(INICIO + timedelta(minutes=15)))
        self.assertEqual((datos["eventos_generados"], datos["alertas_generadas"]), esperados)
        self.assertEqual(fila.split("|")[0], "3")

    def test_un_paso_no_salta_al_tope_hasta_utc(self):
        datos, (fila,) = self.avanzar(
            ESTADO_SQL, pasos=1, clave=CLAVE_1,
            hasta=_iso(INICIO + timedelta(minutes=60)),
        )
        self.assertEqual(datos["paso"], 1)
        self.assertEqual(datos["reloj_utc"], _iso(INICIO + timedelta(minutes=5)))
        self.assertEqual(datos["eventos_generados"],
                         _ventana(INICIO, INICIO + timedelta(minutes=5))[0])
        self.assertEqual(fila.split("|")[1], str(_epoch(INICIO) + 300))

    def test_el_tope_hasta_utc_recorta_el_ultimo_paso_y_lo_cuenta(self):
        hasta = INICIO + timedelta(minutes=12)
        esperados = _ventana(INICIO, hasta)
        datos, (fila,) = self.avanzar(
            ESTADO_SQL, pasos=10, clave=CLAVE_1, hasta=_iso(hasta)
        )
        # 5 + 5 minutos completos y un tercer intervalo parcial de 2 minutos.
        self.assertEqual(datos["paso"], 3)
        self.assertEqual(datos["reloj_utc"], _iso(hasta))
        self.assertEqual(datos["estado"], "EN_CURSO")
        self.assertEqual(datos["proximo_paso_utc"], _iso(hasta + timedelta(minutes=5)))
        self.assertEqual((datos["eventos_generados"], datos["alertas_generadas"]),
                         esperados)
        self.assertEqual(fila.split("|")[1], str(_epoch(hasta)))

    def test_hasta_utc_igual_al_reloj_no_avanza(self):
        datos, (fila, ejecuciones) = self.avanzar(
            ESTADO_SQL, EJECUCIONES_SQL, pasos=4, clave=CLAVE_1, hasta=_iso(INICIO)
        )
        self.assertEqual(datos["paso"], 0)
        self.assertEqual(datos["reloj_utc"], _iso(INICIO))
        self.assertEqual(datos["estado"], "EN_CURSO")
        self.assertFalse(datos["idempotente"])
        self.assertEqual((datos["eventos_generados"], datos["alertas_generadas"]), (0, 0))
        self.assertEqual(datos["proximo_paso_utc"], _iso(INICIO + timedelta(minutes=5)))
        self.assertEqual(fila.split("|"), ["0", str(_epoch(INICIO)), "EN_CURSO",
                                          str(_epoch(INICIO)), str(_epoch(FIN))])
        self.assertEqual(ejecuciones, "1")

    def test_rechaza_hasta_utc_anterior_al_reloj_en_curso(self):
        error, salidas = self.falla(
            f"select ({llamada(pasos=1, clave=CLAVE_1, hasta=_iso(INICIO - timedelta(minutes=5)))})::text;",
            ESTADO_SQL,
            EJECUCIONES_SQL,
            claims=CLAIMS_SIMULACION,
        )
        self.assertEqual(sqlstate(error), SQLSTATE_RELOJ)
        self.assertIn("anterior al reloj", error)
        self.assertEqual(salidas[0], f"0|{_epoch(INICIO)}|EN_CURSO|{_epoch(INICIO)}|{_epoch(FIN)}")
        self.assertEqual(salidas[1], "0")

    def test_avanza_hasta_el_final_y_congela_la_simulacion(self):
        esperados = _ventana(INICIO, FIN)
        datos, (fila,) = self.avanzar(ESTADO_SQL, pasos=100000, clave=CLAVE_1)
        self.assertEqual(datos["estado"], "TERMINAL")
        self.assertEqual(datos["reloj_utc"], _iso(FIN))
        self.assertEqual(datos["paso"], PASOS_HASTA_FIN)
        self.assertIsNone(datos["proximo_paso_utc"])
        self.assertEqual((datos["eventos_generados"], datos["alertas_generadas"]),
                         esperados)
        self.assertEqual(fila, f"{PASOS_HASTA_FIN}|{_epoch(FIN)}|TERMINAL|"
                               f"{_epoch(INICIO)}|{_epoch(FIN)}")

    def test_rechaza_pasos_fuera_de_rango(self):
        for pasos in (0, -1, 100001):
            error, salidas = self.falla(
                f"select ({llamada(pasos=pasos, clave=CLAVE_1)})::text;",
                ESTADO_SQL,
                EJECUCIONES_SQL,
            )
            self.assertEqual(sqlstate(error), "22023", f"pasos={pasos}")
            self.assertEqual(salidas[0], f"0|{_epoch(INICIO)}|EN_CURSO|"
                                         f"{_epoch(INICIO)}|{_epoch(FIN)}")
            self.assertEqual(salidas[1], "0")

    def test_la_falla_de_la_transaccion_revierte_el_avance(self):
        antes = self.estado()
        ejecuciones = self.ejecuciones()
        self.psql_ok("\n".join([
            "begin;",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=3, clave=CLAVE_1)})::text;",
            "rollback;",
        ]))
        self.assertEqual(self.estado(), antes)
        self.assertEqual(self.ejecuciones(), ejecuciones)


# -- Semilla y verdad intactas ---------------------------------------------


class PruebasAislamiento(SimulacionBase):
    def test_el_avance_no_escribe_la_semilla_ni_la_verdad(self):
        esperadas = self.psql_ok(HUELLA_SEMILLA_SQL).strip()
        # No vacuo: la huella arranca con el conteo real de escaneos.
        self.assertTrue(esperadas.startswith(f"{len(ESCANEOS)}|"), esperadas[:40])
        _, (despues, ejecuciones) = self.avanzar(
            HUELLA_SEMILLA_SQL, EJECUCIONES_SQL, pasos=3, clave=CLAVE_1
        )
        self.assertEqual(despues, esperadas)
        self.assertEqual(ejecuciones, "1")

    def test_los_campos_heredados_cuentan_filas_visibles_no_generadas(self):
        """``eventos_generados`` no crea filas: el conteo total no cambia."""
        conteo = self.psql_ok(
            "select count(*) from public.evento_escaneo;"
        ).strip()
        datos, (total,) = self.avanzar(
            "select count(*) from public.evento_escaneo;", pasos=6, clave=CLAVE_1
        )
        self.assertGreaterEqual(datos["eventos_generados"], 1)
        self.assertEqual(total, conteo)

    def test_la_simulacion_tiene_una_sola_fila_y_ocho_campos_en_datos(self):
        datos, (filas,) = self.avanzar(CONTEO_SQL, pasos=1, clave=CLAVE_1)
        self.assertEqual(filas, "1")
        self.assertEqual(
            sorted(datos),
            sorted([
                "simulacion_id", "paso", "reloj_utc", "estado", "idempotente",
                "eventos_generados", "alertas_generadas", "proximo_paso_utc",
            ]),
        )


# -- Idempotencia ----------------------------------------------------------


class PruebasIdempotencia(SimulacionBase):
    def test_repite_la_clave_sin_volver_a_avanzar(self):
        sql = "\n".join([
            "begin;",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
            ESTADO_SQL,
            EJECUCIONES_SQL,
            "rollback;",
        ])
        lineas = [linea for linea in self.psql_ok(sql).splitlines() if linea != ""]
        primera, segunda = json.loads(lineas[0]), json.loads(lineas[1])
        self.assertFalse(primera["idempotente"])
        self.assertTrue(segunda["idempotente"])
        self.assertEqual({**primera, "idempotente": True}, segunda)
        self.assertEqual(lineas[2], f"1|{_epoch(INICIO) + 300}|EN_CURSO|"
                                    f"{_epoch(INICIO)}|{_epoch(FIN)}")
        self.assertEqual(lineas[3], "1")

    def test_la_misma_clave_con_otra_carga_es_un_conflicto_determinista(self):
        preparacion = f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;"
        conflictiva = f"select ({llamada(pasos=2, clave=CLAVE_1)})::text;"
        primero, salidas = self.con_error(preparacion, conflictiva, ESTADO_SQL,
                                          EJECUCIONES_SQL, claims=CLAIMS_SIMULACION)
        segundo, _ = self.con_error(preparacion, conflictiva,
                                    claims=CLAIMS_SIMULACION)
        self.assertEqual(sqlstate(primero), SQLSTATE_CONFLICTO)
        self.assertIn("otra carga", primero)
        self.assertEqual(primero, segundo)
        self.assertEqual(salidas[0], f"1|{_epoch(INICIO) + 300}|EN_CURSO|"
                                     f"{_epoch(INICIO)}|{_epoch(FIN)}")
        self.assertEqual(salidas[1], "1")

    def test_registra_la_carga_canonica_y_su_huella(self):
        hasta = _iso(INICIO + timedelta(minutes=10))
        _, (carga, coherencia, alcance, origen, clave) = self.avanzar(
            "select carga::text from public.simulacion_ejecucion;",
            "select (huella_carga = encode(sha256(convert_to(carga::text, 'UTF8')), 'hex'))::text"
            " || '|' || (huella_carga ~ '^[0-9a-f]{64}$')::text"
            " || '|' || ((carga - array['pasos', 'hasta_utc']) = '{}'::jsonb)::text"
            " from public.simulacion_ejecucion;",
            "select alcance from public.simulacion_ejecucion;",
            "select origen from public.simulacion_ejecucion;",
            "select clave_idempotencia from public.simulacion_ejecucion;",
            pasos=2, clave=CLAVE_1, hasta=hasta,
        )
        self.assertEqual(
            json.loads(carga), {"pasos": 2, "hasta_utc": "2026-07-01T16:05:00.000000Z"}
        )
        self.assertEqual(coherencia, "true|true|true")
        self.assertEqual(alcance, PRINCIPAL)
        self.assertEqual(origen, "MANUAL")
        self.assertEqual(clave, CLAVE_1)

    def test_claves_distintas_del_mismo_principal_no_se_pisan(self):
        sql = "\n".join([
            "begin;",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
            f"select ({llamada(pasos=1, clave=CLAVE_2)})::text;",
            ESTADO_SQL,
            EJECUCIONES_SQL,
            "rollback;",
        ])
        lineas = [linea for linea in self.psql_ok(sql).splitlines() if linea != ""]
        self.assertEqual(json.loads(lineas[0])["paso"], 1)
        self.assertEqual(json.loads(lineas[1])["paso"], 2)
        self.assertFalse(json.loads(lineas[1])["idempotente"])
        self.assertEqual(lineas[2].split("|")[0], "2")
        self.assertEqual(lineas[3], "2")

    def test_el_cron_usa_su_propio_espacio_y_no_choca_con_el_manual(self):
        sql = "\n".join([
            "begin;",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
            f"select ({llamada(pasos=1, clave=CLAVE_1, origen='CRON', alcance=None)})::text;",
            ESTADO_SQL,
            "select origen || '|' || alcance || '|' || clave_idempotencia "
            "from public.simulacion_ejecucion order by ejecucion_id;",
            "rollback;",
        ])
        lineas = [linea for linea in self.psql_ok(sql).splitlines() if linea != ""]
        self.assertEqual(json.loads(lineas[0])["paso"], 1)
        self.assertEqual(json.loads(lineas[1])["paso"], 2)
        self.assertFalse(json.loads(lineas[1])["idempotente"])
        self.assertEqual(lineas[2].split("|")[0], "2")
        self.assertEqual(
            lineas[3:], [f"MANUAL|{PRINCIPAL}|{CLAVE_1}", f"CRON|cron|{CLAVE_1}"]
        )

    def test_el_manual_exige_un_principal_uuid_ya_autenticado(self):
        for alcance in (None, "", "  ", "cron", "usuario-1",
                        "3f0c0e0a0b7d4b3e9d2f1a2b3c4d5e6f",
                        "{3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f}"):
            kwargs = {"pasos": 1, "clave": CLAVE_1, "alcance": alcance}
            error, salidas = self.falla(
                f"select ({llamada(**kwargs)})::text;", EJECUCIONES_SQL
            )
            self.assertEqual(sqlstate(error), "22023", f"alcance={alcance!r}")
            self.assertEqual(salidas, ["0"])

    def test_normaliza_el_principal_a_minusculas(self):
        datos, (alcance,) = self.avanzar(
            "select alcance from public.simulacion_ejecucion;",
            pasos=1, clave=CLAVE_1, alcance=PRINCIPAL.upper(),
            claims=CLAIMS_SIMULACION,
        )
        self.assertFalse(datos["idempotente"])
        self.assertEqual(alcance, PRINCIPAL)

    def test_la_llamada_del_cron_de_la_spec_funciona_sin_duplicar_logica(self):
        """La llamada posicional de §7.4 (``1, clave, 'CRON'``) es la del cron."""
        sql = "\n".join([
            "begin;",
            "select (public.avanzar_simulacion(1, 'cron:202610010000', 'CRON'))::text;",
            "select origen || '|' || alcance || '|' || clave_idempotencia "
            "from public.simulacion_ejecucion;",
            "rollback;",
        ])
        lineas = [linea for linea in self.psql_ok(sql).splitlines() if linea != ""]
        datos = json.loads(lineas[0])
        self.assertEqual(datos["paso"], 1)
        self.assertEqual(datos["estado"], "EN_CURSO")
        self.assertFalse(datos["idempotente"])
        self.assertEqual(lineas[1], "CRON|cron|cron:202610010000")

    def test_el_cron_no_acepta_un_alcance_de_principal(self):
        error, salidas = self.falla(
            f"select ({llamada(pasos=1, clave=CLAVE_CRON, origen='CRON', alcance=PRINCIPAL)})::text;",
            EJECUCIONES_SQL,
        )
        self.assertEqual(sqlstate(error), "22023")
        self.assertIn("CRON", error)
        self.assertEqual(salidas, ["0"])

    def test_rechaza_un_origen_fuera_del_catalogo(self):
        error, salidas = self.falla(
            f"select ({llamada(pasos=1, clave=CLAVE_1, origen='API')})::text;",
            EJECUCIONES_SQL,
        )
        self.assertEqual(sqlstate(error), "22023")
        self.assertEqual(salidas, ["0"])


# -- Estado terminal -------------------------------------------------------


class PruebasTerminal(SimulacionBase):
    def _hasta_el_final(self, clave: str) -> dict:
        datos, _ = self.avanzar(pasos=100000, clave=clave)
        self.assertEqual(datos["estado"], "TERMINAL")
        return datos

    def test_terminal_es_un_no_op_idempotente(self):
        sql = "\n".join([
            "begin;",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=100000, clave=CLAVE_1)})::text;",
            f"select ({llamada(pasos=7, clave=CLAVE_2)})::text;",
            ESTADO_SQL,
            EJECUCIONES_SQL,
            f"select ({llamada(pasos=7, clave=CLAVE_2)})::text;",
            "rollback;",
        ])
        lineas = [linea for linea in self.psql_ok(sql).splitlines() if linea != ""]
        final, no_op, repetido = (json.loads(lineas[0]), json.loads(lineas[1]),
                                 json.loads(lineas[4]))
        self.assertEqual(final["paso"], PASOS_HASTA_FIN)
        self.assertFalse(final["idempotente"])
        self.assertEqual(no_op["paso"], PASOS_HASTA_FIN)
        self.assertEqual(no_op["reloj_utc"], _iso(FIN))
        self.assertEqual(no_op["estado"], "TERMINAL")
        self.assertTrue(no_op["idempotente"])
        self.assertIsNone(no_op["proximo_paso_utc"])
        self.assertEqual((no_op["eventos_generados"], no_op["alertas_generadas"]), (0, 0))
        self.assertEqual(repetido, no_op)
        self.assertEqual(lineas[2], f"{PASOS_HASTA_FIN}|{_epoch(FIN)}|TERMINAL|"
                                    f"{_epoch(INICIO)}|{_epoch(FIN)}")
        self.assertEqual(lineas[3], "2")

    def test_el_no_op_terminal_registra_la_clave_y_detecta_otra_carga(self):
        preparacion = "\n".join([
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=100000, clave=CLAVE_1)})::text;",
            f"select ({llamada(pasos=1, clave=CLAVE_2)})::text;",
        ])
        error, salidas = self.con_error(
            preparacion,
            f"select ({llamada(pasos=2, clave=CLAVE_2)})::text;",
            ESTADO_SQL,
            EJECUCIONES_SQL,
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CONFLICTO)
        self.assertEqual(salidas[0], f"{PASOS_HASTA_FIN}|{_epoch(FIN)}|TERMINAL|"
                                     f"{_epoch(INICIO)}|{_epoch(FIN)}")
        self.assertEqual(salidas[1], "2")

    def test_el_terminal_ignora_el_tope_anterior_al_reloj(self):
        sql = "\n".join([
            "begin;",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=100000, clave=CLAVE_1)})::text;",
            f"select ({llamada(pasos=1, clave=CLAVE_2, hasta=_iso(INICIO))})::text;",
            "rollback;",
        ])
        lineas = [linea for linea in self.psql_ok(sql).splitlines() if linea != ""]
        no_op = json.loads(lineas[1])
        self.assertEqual(no_op["estado"], "TERMINAL")
        self.assertTrue(no_op["idempotente"])
        self.assertEqual(no_op["paso"], PASOS_HASTA_FIN)


# -- Concurrencia y cerrojo ------------------------------------------------


class PruebasConcurrencia(SimulacionBase):
    def setUp(self) -> None:
        super().setUp()
        self._estado = self.estado()
        self._ultima_ejecucion = int(
            self.pg.escalar("select coalesce(max(ejecucion_id), 0) from public.simulacion_ejecucion;")
        )

    def tearDown(self) -> None:
        if not hasattr(self, "_estado"):
            return
        # Los avances concurrentes confirman; se devuelve la base compartida a
        # su estado inicial para que las demás pruebas no dependan del orden.
        self.pg.psql("\n".join([
            "begin;",
            f"delete from public.simulacion_ejecucion "
            f"where ejecucion_id > {self._ultima_ejecucion};",
            "update public.simulacion set "
            f"paso = {self._estado['paso']}, "
            f"reloj_utc = to_timestamp({self._estado['reloj']}), "
            f"estado = '{self._estado['estado']}', actualizado_en = now() "
            f"where simulacion_id = '{SIM}';",
            "commit;",
        ]))

    def test_el_cerrojo_es_el_de_la_simulacion_y_bloquea_al_segundo(self):
        resultados: dict = {}
        cerrojo = threading.Thread(
            target=_en_hilo,
            args=(self.pg, "\n".join([
                "begin;",
                "select pg_advisory_xact_lock(hashtext('latam.simulacion'), "
                f"hashtext('{SIM}'));",
                "select pg_sleep(3);",
                "rollback;",
            ]), resultados, "cerrojo"),
        )
        cerrojo.start()
        try:
            threading.Event().wait(1.0)
            bloqueado = self.pg.psql("\n".join([
                r"\set VERBOSITY verbose",
                "begin;",
                "set local statement_timeout = '500ms';",
                bloque_claims(CLAIMS_SIMULACION),
                f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
                "rollback;",
            ]))
        finally:
            cerrojo.join(60)
        self.assertNotEqual(bloqueado.codigo, 0, "el avance debía esperar el cerrojo")
        self.assertEqual(sqlstate(bloqueado.error), SQLSTATE_CANCELADO)
        self.assertEqual(resultados["cerrojo"].codigo, 0)

        # Sin el cerrojo tomado, el mismo avance se acepta.
        datos, _ = self.avanzar(pasos=1, clave=CLAVE_1)
        self.assertEqual(datos["paso"], self._estado["paso"] + 1)

    def test_dos_avances_simultaneos_no_pierden_la_actualizacion(self):
        resultados: dict = {}
        hilos = []
        for clave, principal in (("a", PRINCIPAL), ("b", PRINCIPAL_OTRO)):
            hilos.append(threading.Thread(
                target=_en_hilo,
                args=(self.pg, "\n".join([
                    r"\set VERBOSITY verbose",
                    "begin;",
                    bloque_claims(claims_de_operador(principal)),
                    f"select ({llamada(pasos=1, clave=CLAVE_1, alcance=principal)})::text;",
                    "commit;",
                ]), resultados, clave),
            ))
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(60)
        for hilo in hilos:
            self.assertFalse(hilo.is_alive(), "un avance concurrente no terminó")

        pasos = set()
        for clave in ("a", "b"):
            self.assertEqual(resultados[clave].codigo, 0,
                             f"el avance concurrente {clave} falló: "
                             f"{resultados[clave].error.strip()}")
            datos = json.loads([linea for linea in resultados[clave].salida.splitlines()
                                if linea != ""][0])
            pasos.add(datos["paso"])
        self.assertEqual(pasos, {self._estado["paso"] + 1, self._estado["paso"] + 2})
        self.assertEqual(self.estado()["paso"], self._estado["paso"] + 2)
        self.assertEqual(self.estado()["reloj"], self._estado["reloj"] + 600)
        self.assertEqual(self.ejecuciones(), self._ultima_ejecucion + 2)


# -- Permisos y roles ------------------------------------------------------


class PruebasPermisos(SimulacionBase):
    def test_api_app_ejecuta_el_avance(self):
        salida = self.permite_como(
            "api_app",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
        )
        datos = json.loads([linea for linea in salida.splitlines() if linea != ""][0])
        self.assertEqual(datos["paso"], 1)

    def test_api_app_no_inicializa_ni_escribe_las_tablas(self):
        error = self.deniega_como("api_app", "select public.inicializar_simulacion();")
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        for sentencia in (
            "select * from public.simulacion;",
            "select * from public.simulacion_ejecucion;",
            "insert into public.simulacion (simulacion_id, paso, estado, reloj_utc, "
            "inicio_utc, fin_utc) values ('X', 0, 'EN_CURSO', now(), now(), now() + interval '1 day');",
            "update public.simulacion set paso = 0;",
            "delete from public.simulacion_ejecucion;",
        ):
            error = self.deniega_como("api_app", sentencia)
            self.assertEqual(sqlstate(error), SQLSTATE_PERMISO, sentencia)

    def test_anon_y_authenticated_no_ejecutan_ni_leen(self):
        for rol in ("anon", "authenticated"):
            for sentencia in (
                f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
                "select public.inicializar_simulacion();",
                "select * from public.simulacion;",
                "select * from public.simulacion_ejecucion;",
            ):
                error = self.deniega_como(rol, sentencia)
                self.assertEqual(sqlstate(error), SQLSTATE_PERMISO, f"{rol}: {sentencia}")

    def test_service_role_conserva_el_avance_y_la_carga(self):
        """El rol de servicio conserva ``EXECUTE`` en ambas funciones.

        La prueba de la *identidad* del planificador (que ``current_user`` no
        distingue) está en ``PruebasIdentidadDeSesion``, con un rol de login
        real: ``SET ROLE`` desde el propietario no cambia ``session_user``.
        """
        probe = """select
            has_function_privilege('service_role',
                'public.avanzar_simulacion(integer, text, text, text, timestamptz)',
                'EXECUTE')::text || '|' ||
            has_function_privilege('service_role', 'public.inicializar_simulacion()',
                'EXECUTE')::text || '|' ||
            has_function_privilege('api_app', 'public.inicializar_simulacion()',
                'EXECUTE')::text"""
        self.assertEqual(self.pg.escalar(probe).strip(), "true|true|false")

    def test_public_no_conserva_execute_en_las_funciones_nuevas(self):
        filas = self.filas("""
            select p.proname || '|' ||
                   (p.proacl is not null)::text || '|' ||
                   coalesce((
                       select count(*)::text from aclexplode(p.proacl) a
                        where a.grantee = 0 and a.privilege_type = 'EXECUTE'
                   ), 'sin_acl')
              from pg_proc p
             where p.pronamespace = 'public'::regnamespace
               and p.proname in ('inicializar_simulacion', 'avanzar_simulacion',
                                 'sesion_confiable')
             order by p.proname
        """)
        self.assertEqual(len(filas), 3)
        for fila in filas:
            nombre, tiene_acl, publicos = fila.split("|")
            self.assertEqual(tiene_acl, "true", f"{nombre} sin ACL explícita")
            self.assertEqual(publicos, "0", f"{nombre} conserva EXECUTE de PUBLIC")

    def test_las_funciones_son_definer_con_search_path_fijo(self):
        filas = self.filas("""
            select p.proname || '|' || p.prosecdef::text || '|' ||
                   (p.proowner <> (select oid from pg_roles where rolname = 'api_app'))::text || '|' ||
                   coalesce(array_to_string(p.proconfig, ','), 'sin_config')
              from pg_proc p
             where p.pronamespace = 'public'::regnamespace
               and p.proname in ('inicializar_simulacion', 'avanzar_simulacion')
             order by p.proname
        """)
        self.assertEqual(len(filas), 2)
        for fila in filas:
            nombre, definer, otro_dueno, config = fila.split("|")
            self.assertEqual(definer, "true", nombre)
            self.assertEqual(otro_dueno, "true", nombre)
            self.assertIn("search_path=pg_catalog, public, interno", config, nombre)

    def test_el_avance_funciona_con_un_search_path_ajeno(self):
        salida = self.permite_como(
            "api_app",
            "set local search_path = '';",
            f"select set_config('request.jwt.claims', $claims${json.dumps(CLAIMS_SIMULACION)}$claims$, true);",
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
        )
        # `set_config` imprime el valor: el `datos` de la función es la última línea.
        datos = json.loads([linea for linea in salida.splitlines() if linea != ""][-1])
        self.assertEqual(datos["paso"], 1)

    def test_el_avance_corre_con_los_privilegios_del_definer(self):
        """El principal no necesita privilegios de tabla: la función los aporta."""
        filas = self.pg.escalar("""
            select has_table_privilege('api_app', 'public.simulacion', 'SELECT')::text || '|' ||
                   has_table_privilege('api_app', 'public.simulacion_ejecucion', 'INSERT')::text || '|' ||
                   has_function_privilege('api_app', 'public.avanzar_simulacion(integer, text, text, text, timestamptz)', 'EXECUTE')::text || '|' ||
                   has_function_privilege('api_app', 'public.inicializar_simulacion()', 'EXECUTE')::text || '|' ||
                   has_function_privilege('api_app', 'public.sesion_confiable()', 'EXECUTE')::text
        """).strip()
        self.assertEqual(filas, "false|false|true|false|false")

    def test_los_objetos_ajenos_conservan_sus_privilegios(self):
        probe = """select
            has_table_privilege('anon', 'public.objeto_ajeno', 'SELECT')::text || '|' ||
            has_table_privilege('authenticated', 'public.objeto_ajeno', 'INSERT')::text || '|' ||
            has_table_privilege('service_role', 'public.objeto_ajeno', 'SELECT')::text || '|' ||
            has_table_privilege('api_app', 'public.objeto_ajeno', 'SELECT')::text || '|' ||
            has_sequence_privilege('anon', 'public.objeto_ajeno_seq', 'USAGE')::text || '|' ||
            has_function_privilege('anon', 'public.funcion_ajena()', 'EXECUTE')::text"""
        self.assertEqual(self.pg.escalar(probe).strip(), "true|true|true|true|true|true")

    def test_los_privilegios_por_defecto_del_proyecto_siguen_intactos(self):
        """La migración revoca sobre sus objetos concretos, no sobre el default ACL."""
        salida = self.psql_ok("\n".join([
            "begin;",
            "create table public.objeto_nuevo_ajeno (id integer);",
            "select has_table_privilege('anon', 'public.objeto_nuevo_ajeno', 'SELECT')::text;",
            "rollback;",
        ]))
        self.assertEqual([linea for linea in salida.splitlines() if linea != ""], ["true"])

    def test_la_verdad_del_simulador_sigue_fuera_del_alcance_del_api(self):
        probe = """select
            has_table_privilege('api_app', 'interno.verdad_simulacion', 'SELECT')::text || '|' ||
            has_table_privilege('anon', 'interno.verdad_simulacion', 'SELECT')::text || '|' ||
            has_schema_privilege('api_app', 'interno', 'USAGE')::text"""
        self.assertEqual(self.pg.escalar(probe).strip(), "false|false|false")

    def test_rls_activa_sin_politicas_en_las_tablas_nuevas(self):
        filas = self.filas("""
            select c.relname || '|' || c.relrowsecurity::text || '|' ||
                   c.relforcerowsecurity::text || '|' ||
                   (select count(*) from pg_policy p where p.polrelid = c.oid)::text
              from pg_class c
             where c.relnamespace = 'public'::regnamespace
               and c.relname in ('simulacion', 'simulacion_ejecucion')
             order by c.relname
        """)
        self.assertEqual(filas, ["simulacion|true|false|0",
                                 "simulacion_ejecucion|true|false|0"])


# -- Identidad de sesión: planificador frente a API ------------------------
#
# La frontera es ``session_user`` (el rol de login real): dentro de una función
# ``security definer`` ``current_user`` es el dueño, así que no distingue a
# nadie, y los claims los fija la propia sesión. Esta clase prueba el límite con
# identidades de sesión reales (``api_login`` miembro de ``api_app``,
# ``cron_login`` miembro de ``service_role``), no con ``SET ROLE``.


class PruebasIdentidadDeSesion(SimulacionBase):
    #: Estado del reloj antes de cualquier avance: nada confirmado fuera de la
    #: transacción de cada prueba.
    INICIAL = (f"0|{_epoch(INICIO)}|EN_CURSO|{_epoch(INICIO)}|{_epoch(FIN)}")

    def test_la_funcion_de_identidad_no_es_una_puerta_abierta(self):
        probe = """select p.prosecdef::text || '|' ||
                          coalesce(array_to_string(p.proconfig, ','), 'sin_config') || '|' ||
                          has_function_privilege('api_app', 'public.sesion_confiable()',
                                                 'EXECUTE')::text || '|' ||
                          has_function_privilege('anon', 'public.sesion_confiable()',
                                                 'EXECUTE')::text
                     from pg_proc p
                    where p.oid = 'public.sesion_confiable()'::regprocedure"""
        self.assertEqual(self.pg.escalar(probe).strip(),
                         "false|search_path=pg_catalog|false|false")

    def test_el_login_del_api_no_avanza_como_cron(self):
        error, salidas = self.identidad_rechazada(
            "api_login",
            f"select ({llamada(pasos=1, clave=CLAVE_1, origen='CRON', alcance=None)})::text;",
            ESTADO_SQL,
            EJECUCIONES_SQL,
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertIn("identidad de sesión confiable", error)
        self.assertEqual(salidas, [self.INICIAL, "0"])

    def test_los_claims_no_autorizan_el_cron(self):
        """Un contexto de operador perfecto no convierte al login del API en planificador."""
        error, salidas = self.identidad_rechazada(
            "api_login",
            "\n".join([
                bloque_claims(CLAIMS_SIMULACION),
                f"select ({llamada(pasos=1, clave=CLAVE_1, origen='CRON', alcance=None)})::text;",
            ]),
            ESTADO_SQL,
            EJECUCIONES_SQL,
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertIn("identidad de sesión confiable", error)
        self.assertEqual(salidas, [self.INICIAL, "0"])

    def test_el_login_del_api_avanza_manual_con_contexto_de_operador(self):
        lineas = self.identidad_exitosa(
            "api_login",
            bloque_claims(CLAIMS_SIMULACION),
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
        )
        datos = json.loads(lineas[0])
        self.assertEqual(datos["paso"], 1)
        self.assertEqual(datos["reloj_utc"], _iso(INICIO + timedelta(minutes=5)))
        self.assertFalse(datos["idempotente"])
        self.assertEqual(self.estado()["paso"], 0)

    def test_el_login_del_planificador_avanza_como_cron(self):
        """La identidad confiable del planificador ejecuta el cron sin privilegios nuevos."""
        lineas = self.identidad_exitosa(
            "cron_login",
            "select (public.avanzar_simulacion(1, 'cron:202610010000', 'CRON'))::text;",
            # El planificador no lee las tablas nuevas: RLS sin políticas es
            # fallo cerrado y la función definer basta. El registro se mira ya
            # con el propietario, en la misma transacción.
            "reset session authorization;",
            "select origen || '|' || alcance || '|' || clave_idempotencia "
            "from public.simulacion_ejecucion;",
        )
        datos = json.loads(lineas[0])
        self.assertEqual(datos["paso"], 1)
        self.assertFalse(datos["idempotente"])
        self.assertEqual(lineas[1], "CRON|cron|cron:202610010000")
        self.assertEqual(self.estado()["paso"], 0)

    def test_el_dueno_de_las_migraciones_sigue_siendo_confiable(self):
        """El rol de migraciones (dueño de la función) opera el reloj en local."""
        datos, _ = self.avanzar(pasos=1, clave=CLAVE_CRON, origen="CRON", alcance=None)
        self.assertEqual(datos["paso"], 1)
        self.assertEqual(datos["estado"], "EN_CURSO")

    def test_ni_con_execute_inicializa_una_sesion_no_confiable(self):
        """La guarda es defensa en profundidad: no depende solo del privilegio."""
        error, salidas = self.identidad_rechazada(
            "init_login",
            "select public.inicializar_simulacion();",
            ESTADO_SQL,
            CONTEO_SQL,
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertIn("identidad de sesión confiable", error)
        self.assertEqual(salidas, [self.INICIAL, "1"])

    def test_el_manual_sin_contexto_de_operador_verificado_se_rechaza(self):
        contextos = {
            "sin claims": None,
            "rol presentador": _claims(PRINCIPAL, "presentador"),
            "rol pasajero": _claims(PRINCIPAL, "pasajero", "SCL"),
            "rol fuera de catálogo": _claims(PRINCIPAL, "admin", "SCL"),
            "aeropuerto fuera de catálogo": _claims(PRINCIPAL, "operador", "EZE"),
            "sin aeropuerto": _claims(PRINCIPAL, "operador"),
            "sub distinto del alcance": _claims(PRINCIPAL_OTRO, "operador", "SCL"),
            "sin sub": {"app_metadata": {"rol": "operador", "aeropuerto": "SCL"}},
        }
        sentencia = f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;"
        for caso, claims in contextos.items():
            error, salidas = self.falla(sentencia, ESTADO_SQL, EJECUCIONES_SQL,
                                        claims=claims)
            self.assertEqual(sqlstate(error), SQLSTATE_PERMISO, caso)
            self.assertIn("operador ya verificado", error, caso)
            self.assertEqual(salidas, [self.INICIAL, "0"], caso)

    def test_un_rechazo_no_consume_la_clave_de_idempotencia(self):
        error, salidas = self.con_error(
            "",
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
            EJECUCIONES_SQL,
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(salidas, ["0"])

        # La misma clave, ahora con el contexto que fija la ruta, ejecuta: el
        # rechazo no dejó asociación ni respuesta cacheada.
        datos, (ejecuciones,) = self.avanzar(EJECUCIONES_SQL, pasos=1, clave=CLAVE_1)
        self.assertFalse(datos["idempotente"])
        self.assertEqual(datos["paso"], 1)
        self.assertEqual(ejecuciones, "1")

    def test_el_contexto_del_manual_coincide_con_el_limite_de_confianza_de_rls(self):
        """El mismo contexto que autoriza el avance es el que RLS reconoce.

        El conteo esperado se deriva de los CSV (alertas del aeropuerto del
        operador), no de un total fijo: la prueba no depende de los datos.
        """
        esperadas = sum(1 for fila in ALERTAS if fila["aeropuerto"] == "SCL")
        lineas = self.identidad_exitosa(
            "api_login",
            bloque_claims(CLAIMS_SIMULACION),
            bloque_corte(CORTE_TODAS),
            "select count(*) from public.alerta;",
            f"select ({llamada(pasos=1, clave=CLAVE_1)})::text;",
        )
        self.assertEqual(int(lineas[0]), esperadas)
        self.assertEqual(json.loads(lineas[1])["paso"], 1)


# -- Regresión de lo que ya existía (PRESERVE + diferencial) ---------------


PROBES_SQL = """
with roles(rolname) as (
        values ('api_app'), ('anon'), ('authenticated'), ('service_role')
     ),
     tablas(tabla) as (
        values ('vuelo'), ('equipaje'), ('nodo'), ('conexion'), ('evento_escaneo'),
               ('incidencia'), ('caso_busqueda'), ('lote_importacion'), ('alerta'),
               ('incidencia_visible'), ('objeto_ajeno')
     ),
     privilegios(privilegio) as (
        values ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE')
     )
select roles.rolname || '|tabla|' || tablas.tabla || '|' || privilegios.privilegio
       || '|' || has_table_privilege(roles.rolname, 'public.' || tablas.tabla,
                                      privilegios.privilegio)::text
  from roles, tablas, privilegios
union all
select roles.rolname || '|secuencia|objeto_ajeno_seq|' || privilegios.privilegio
       || '|' || has_sequence_privilege(roles.rolname, 'public.objeto_ajeno_seq',
                                         privilegios.privilegio)::text
  from roles,
       (values ('SELECT'), ('UPDATE'), ('USAGE')) privilegios(privilegio)
union all
select roles.rolname || '|funcion|' || funciones.firma || '|EXECUTE|'
       || has_function_privilege(roles.rolname, funciones.firma, 'EXECUTE')::text
  from roles,
       (values ('public.proteger_aeropuerto_nodo()'),
               ('public.validar_conexion_mismo_aeropuerto()'),
               ('public.funcion_ajena()'),
               ('seguridad.claims()'), ('seguridad.uid()'), ('seguridad.rol()'),
               ('seguridad.aeropuerto()'), ('seguridad.corte_utc()'),
               ('seguridad.equipaje_visible(text)'), ('seguridad.vuelo_visible(text)'),
               ('seguridad.nodo_local(text)'), ('seguridad.conexion_visible(text)')
       ) funciones(firma)
union all
select roles.rolname || '|esquema|' || esquemas.esquema || '|USAGE|'
       || has_schema_privilege(roles.rolname, esquemas.esquema, 'USAGE')::text
  from roles, (values ('public'), ('seguridad'), ('interno')) esquemas(esquema)
order by 1;
"""

CONTEO_SEMILLA_SQL = """
select (select count(*) from public.evento_escaneo)::text || '|' ||
       (select count(*) from public.equipaje)::text || '|' ||
       (select count(*) from public.vuelo)::text || '|' ||
       (select count(*) from public.incidencia)::text || '|' ||
       (select count(*) from public.caso_busqueda)::text || '|' ||
       (select count(*) from public.alerta)::text || '|' ||
       (select count(*) from public.nodo)::text;
"""


class PruebasRegresion(SimulacionBase):
    def test_conserva_los_conteos_de_la_semilla(self):
        self.assertEqual(
            self.pg.escalar(CONTEO_SEMILLA_SQL).strip(),
            f"{len(ESCANEOS)}|{len(EQUIPAJES)}|{len(VUELOS)}|{len(INCIDENCIAS)}|"
            f"{len(CASOS)}|{len(ALERTAS)}|{len(NODOS)}",
        )

    def test_conserva_la_lectura_de_alertas_por_rol(self):
        self.assertEqual(self.leer_alertas_como(CLAIMS_OPERADOR_SCL), 20)
        self.assertEqual(self.leer_alertas_como(CLAIMS_OPERADOR_LIM), 10)
        self.assertEqual(self.leer_alertas_como(CLAIMS_PRESENTADOR), 30)
        self.assertEqual(self.leer_alertas_como(CLAIMS_PASAJERO), 0)

    def test_el_diferencial_contra_la_base_sin_la_migracion_no_cambia(self):
        """Diferencial: ``001``–``003`` frente a ``001``–``004``, misma semilla."""
        for consulta, descripcion, minimo in (
            (CONTEO_SEMILLA_SQL, "conteos de la semilla", 1),
            (PROBES_SQL, "privilegios de los objetos existentes", 60),
        ):
            patron = self.pg.filas(consulta, base=BASE_PATRON)
            actual = self.pg.filas(consulta, base=BASE)
            # Diferencial no vacuo: cada sonda devuelve lo que debe devolver.
            self.assertGreaterEqual(len(patron), minimo, descripcion)
            self.assertTrue(all(linea for linea in patron), descripcion)
            self.assertEqual(actual, patron, descripcion)

        alertas_rol = {
            "operador_scl": 20, "operador_lim": 10,
            "presentador": 30, "pasajero": 0,
        }
        claims = {
            "operador_scl": CLAIMS_OPERADOR_SCL, "operador_lim": CLAIMS_OPERADOR_LIM,
            "presentador": CLAIMS_PRESENTADOR, "pasajero": CLAIMS_PASAJERO,
        }
        for clave, esperado in alertas_rol.items():
            self.assertEqual(
                self.leer_alertas_como(claims[clave], base=BASE_PATRON), esperado, clave
            )
            self.assertEqual(
                self.leer_alertas_como(claims[clave], base=BASE), esperado, clave
            )


if __name__ == "__main__":
    unittest.main()
