#!/usr/bin/env python3
"""Pruebas del detector de alertas en SQL (T31 · S8).

Cubren las reglas verificables de ``api/migraciones/015_detector_alertas.sql``
sobre una base desechable con ``pg_cron`` real:

- **El generador ya no decide la cola.** ``public.avanzar_simulacion_generador``
  sigue materializando vuelos, maletas, escaneos e incidencias, pero no crea
  ``caso_busqueda`` ni ``alerta`` (esa inversión se prueba en
  ``api/pruebas/generador_db/``).
- **Horizonte propio, nunca ``now()``.** El detector evalúa solo filas con fecha
  en o antes del mayor de los dos relojes de la simulación (el replay de la
  semilla y la ventana viva del generador). Las pruebas colocan el horizonte en
  2040, muy por delante del reloj del sistema.
- **``CARGA_SIN_ESCANEO`` (``ALTA``).** Maleta generada con ``CHECKIN`` en ``T``,
  sin ``CARGA_CONFIRMADA`` en o antes del horizonte y horizonte ≥ ``T + 20 min``.
- **``ENTREGA_NO_CONFIRMADA`` (``MEDIA``).** Llegada real ≤ horizonte − 100 min y
  ninguna lectura ``INGRESO_FAJA`` en o antes del horizonte.
- **Caso y alerta.** La detección crea el caso con los siete campos copiados, el
  último nodo confirmado derivado del flujo y un destino de verificación del
  mismo aeropuerto.
- **Sin duplicados.** Reejecutar no crea nada: una alerta por maleta y regla.
- **Semilla intacta.** Una fila ``SEMILLA`` que cumple las dos reglas nunca se
  alerta.
- **Cupos.** Como mucho 3 ``ALTA`` abiertas y 6 ``ALTA``+``MEDIA`` abiertas,
  contando solo alertas generadas; cerrar una alerta con la decisión humana de
  ``011`` libera cupo en la corrida siguiente.
- **Agenda.** El tercer trabajo ``latam-detectar-alertas`` convive con
  ``latam-avanzar-simulacion`` (``008``) y ``latam-asignar-alertas`` (``014``),
  con la misma identidad confiable y activación idempotente.

Ejecución (solo la biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/detector_db -v

La base es un Postgres 17 desechable en Docker con ``pg_cron`` real, sin red y
sin puertos; si no está disponible, las pruebas se omiten con motivo explícito.
Los CSV de ``datasets/`` se leen en solo lectura: nunca se escribe en el árbol de
trabajo.
"""

from __future__ import annotations

import csv
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pg_local import BASE, DIR_DATOS, PostgresDetector

SIM = "SIM-PILOTO-2026"
OPERADOR = "3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f"
CLAVE = "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"
HUELLA = "a" * 64
DIA = "2040-01-01"

SQLSTATE_PERMISO = "42501"
SQLSTATE_MIGRACION = "LAT03"

#: Ventana sintética del reloj: sin escenario completo, la suite fija el horizonte
#: al minuto exacto de cada umbral y lo deja en el futuro lejano. Que el horizonte
#: supere el reloj real es la prueba de que el detector nunca usa ``now()``.
INICIO = datetime(2039, 12, 1, 0, 0, tzinfo=timezone.utc)
FIN = datetime(2040, 3, 1, 0, 0, tzinfo=timezone.utc)


# -- Utilidades SQL ---------------------------------------------------------


def _iso(instante: datetime) -> str:
    return instante.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _q(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _epoch(instante: datetime) -> int:
    return int(instante.timestamp())


# -- Construcción de escenarios --------------------------------------------


def vuelo(
    vuelo_id: str,
    fecha_operacion: str,
    origen: str,
    destino: str,
    salida: datetime,
    llegada_real: datetime,
    cantidad: int = 1,
    generacion: str = "GENERADOR",
) -> str:
    llegada_programada = llegada_real - timedelta(minutes=5)
    return (
        "insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino, "
        "salida_programada_utc, salida_real_utc, llegada_programada_utc, "
        "llegada_real_utc, retraso_salida_min, retraso_llegada_min, "
        "cantidad_equipajes, origen_generacion) values ("
        f"{_q(vuelo_id)}, {_q(fecha_operacion)}, {_q(origen)}, {_q(destino)}, "
        f"{_q(_iso(salida))}::timestamptz, {_q(_iso(salida))}::timestamptz, "
        f"{_q(_iso(llegada_programada))}::timestamptz, "
        f"{_q(_iso(llegada_real))}::timestamptz, 0, 5, {cantidad}, {_q(generacion)});"
    )


def equipaje(
    equipaje_id: str,
    vuelo_id: str,
    checkin: datetime,
    generacion: str = "GENERADOR",
) -> str:
    return (
        "insert into public.equipaje (equipaje_id, vuelo_id, pasajero_id, "
        "fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje, "
        "origen_generacion) values ("
        f"{_q(equipaje_id)}, {_q(vuelo_id)}, null, "
        f"{_q(_iso(checkin))}::timestamptz, 120, 12.50, 'Regular', {_q(generacion)});"
    )


def evento(
    evento_id: str,
    equipaje_id: str,
    vuelo_id: str,
    nodo: str,
    aeropuerto: str,
    tipo: str,
    instante: datetime,
    generacion: str = "GENERADOR",
) -> str:
    return (
        "insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id, "
        "nodo_id, aeropuerto, tipo_evento, fecha_hora_utc, tecnologia, "
        "resultado_lectura, origen_generacion) values ("
        f"{_q(evento_id)}, {_q(equipaje_id)}, {_q(vuelo_id)}, {_q(nodo)}, "
        f"{_q(aeropuerto)}, {_q(tipo)}, {_q(_iso(instante))}::timestamptz, "
        f"'QR', 'CONFIRMADO', {_q(generacion)});"
    )


def bloque_carga(
    slot: str,
    cuantas: int,
    checkin: datetime,
    *,
    fecha_operacion: str = DIA,
    salida: datetime | None = None,
) -> tuple[str, list[str], list[str]]:
    """Un vuelo y ``cuantas`` maletas sin ``CARGA_CONFIRMADA`` (candidatas ``ALTA``).

    Cada maleta tiene ``CHECKIN`` en ``SCL02`` y ``CLASIFICACION_ORIGEN`` en
    ``SCL03`` diez minutos después: el último nodo confirmado en origen es
    ``SCL03`` y el destino de verificación será ``SCL04``.
    """
    salida = salida or datetime(2040, 1, 1, 12, 0, tzinfo=timezone.utc)
    vuelo_id = f"VUE-9{slot}"
    sentencias = [
        vuelo(
            vuelo_id, fecha_operacion, "SCL", "LIM", salida,
            salida + timedelta(minutes=225), cuantas,
        )
    ]
    maletas: list[str] = []
    for ordinal in range(1, cuantas + 1):
        maleta = f"BAG-9{slot}{ordinal:02d}"
        maletas.append(maleta)
        sentencias += [
            equipaje(maleta, vuelo_id, checkin),
            evento(
                f"EVT-9{slot}{ordinal:02d}0", maleta, vuelo_id,
                "SCL02", "SCL", "CHECKIN", checkin,
            ),
            evento(
                f"EVT-9{slot}{ordinal:02d}1", maleta, vuelo_id,
                "SCL03", "SCL", "CLASIFICACION_ORIGEN",
                checkin + timedelta(minutes=10),
            ),
        ]
    return vuelo_id, maletas, sentencias


def bloque_entrega(
    slot: str,
    cuantas: int,
    llegada_real: datetime,
    *,
    fecha_operacion: str = DIA,
) -> tuple[str, list[str], list[str]]:
    """Un vuelo y ``cuantas`` maletas con carga pero sin ``INGRESO_FAJA``.

    Tienen ``CHECKIN`` y ``CARGA_CONFIRMADA`` en origen (así la regla de carga no
    las marca) y ``DESCARGA_CONFIRMADA`` en ``LIM03``: el último nodo confirmado
    en destino es ``LIM03`` y el destino de verificación será ``LIM04``.
    """
    salida = llegada_real - timedelta(minutes=225)
    vuelo_id = f"VUE-9{slot}"
    sentencias = [vuelo(vuelo_id, fecha_operacion, "SCL", "LIM", salida, llegada_real, cuantas)]
    maletas: list[str] = []
    for ordinal in range(1, cuantas + 1):
        maleta = f"BAG-9{slot}{ordinal:02d}"
        maletas.append(maleta)
        checkin = salida - timedelta(minutes=120)
        sentencias += [
            equipaje(maleta, vuelo_id, checkin),
            evento(
                f"EVT-9{slot}{ordinal:02d}0", maleta, vuelo_id,
                "SCL02", "SCL", "CHECKIN", checkin,
            ),
            evento(
                f"EVT-9{slot}{ordinal:02d}1", maleta, vuelo_id,
                "SCL03", "SCL", "CARGA_CONFIRMADA", salida + timedelta(minutes=10),
            ),
            evento(
                f"EVT-9{slot}{ordinal:02d}2", maleta, vuelo_id,
                "LIM03", "LIM", "DESCARGA_CONFIRMADA", llegada_real + timedelta(minutes=5),
            ),
        ]
    return vuelo_id, maletas, sentencias


# -- Observaciones: cada consulta devuelve una línea -----------------------


CONTEO_SQL = """
select (select count(*) from public.alerta where origen_generacion = 'GENERADOR')::text
       || '|' ||
       (select count(*) from public.caso_busqueda
         where origen_generacion = 'GENERADOR')::text
       || '|' ||
       (select count(*) from public.alerta)::text
       || '|' ||
       (select count(*) from public.caso_busqueda)::text;
"""

DETALLE_SQL = """
select coalesce(string_agg(
           a.alerta_id || '|' || c.caso_id || '|' || a.equipaje_id || '|' ||
           a.vuelo_id || '|' || a.tipo_alerta || '|' || a.prioridad || '|' ||
           a.aeropuerto || '|' || a.ultimo_nodo_confirmado || '|' ||
           a.nodo_objetivo || '|' ||
           extract(epoch from a.fecha_alerta_utc)::bigint || '|' ||
           a.estado_alerta || '|' || a.origen_alerta || '|' ||
           a.origen_generacion || '|' || c.estado_caso || '|' ||
           extract(epoch from c.fecha_alerta_utc)::bigint || '|' ||
           c.aeropuerto || '|' || c.tipo_alerta,
           ' ; ' order by a.alerta_id), '')
  from public.alerta a
  join public.caso_busqueda c on c.caso_id = a.caso_id
 where a.origen_generacion = 'GENERADOR';
"""

CUPOS_SQL = """
select (count(*) filter (where prioridad = 'ALTA'))::text || '|' || count(*)::text
  from public.alerta
 where origen_generacion = 'GENERADOR'
   and estado_alerta in ('PENDIENTE_REVISION', 'EN_REVISION');
"""

ESTADOS_SQL = """
select coalesce(string_agg(estado_alerta || ':' || n::text, ',' order by estado_alerta), '')
  from (
    select estado_alerta, count(*) as n
      from public.alerta
     where origen_generacion = 'GENERADOR'
     group by estado_alerta
  ) por_estado;
"""

TRABAJOS_SQL = """
select coalesce(string_agg(
           jobname || '~' || schedule || '~' || username || '~' || database ||
           '~' || active::text || '~' || command,
           ' ; ' order by jobname), '')
  from cron.job;
"""


def lineas(salida: str) -> list[str]:
    """Líneas de psql, conservando los resultados vacíos."""
    partes = salida.split("\n")
    if partes and partes[-1] == "":
        partes.pop()
    return partes


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


def claims_operador(aeropuerto: str = "SCL") -> str:
    carga = json.dumps(
        {"sub": OPERADOR, "app_metadata": {"rol": "operador", "aeropuerto": aeropuerto}},
        separators=(",", ":"),
    )
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def decision(alerta_id: str | None = None) -> str:
    """Decisión humana por la interfaz pública de ``011`` (cierra la alerta)."""
    objetivo = (
        _q(alerta_id) if alerta_id is not None
        else "(select alerta_id from public.alerta where origen_generacion = "
             "'GENERADOR' order by alerta_id limit 1)"
    )
    return (
        "select (public.decidir_alerta("
        f"p_alerta_id => {objetivo}, "
        "p_decision => 'CONFIRMADA', "
        "p_motivo => 'verificado en rampa', "
        f"p_clave_idempotencia => {_q(CLAVE)}, "
        f"p_alcance => {_q(OPERADOR + ':rampa.decision:' + CLAVE)}, "
        f"p_huella => {_q(HUELLA)}, "
        "p_ruta_minutos => 6.526, "
        "p_ruta_pasos => '[\"SCL03\",\"SCL04\"]'::jsonb, "
        "p_riesgo_mostrado => false))::text;"
    )


def detectar() -> str:
    return "select (public.detectar_alertas())::text;"


def horizonte(instante: datetime) -> str:
    """Fija el reloj del replay; ``estado`` respeta el CHECK de ``004``."""
    valor = f"{_q(_iso(instante))}::timestamptz"
    return (
        "update public.simulacion set "
        f"reloj_utc = {valor}, "
        f"estado = case when {valor} = fin_utc then 'TERMINAL' else 'EN_CURSO' end "
        f"where simulacion_id = {_q(SIM)};"
    )


# -- Grafo real de nodos y conexiones (solo lectura) ------------------------


def _leer_csv(nombre: str) -> tuple[list[str], list[dict[str, str]]]:
    with (DIR_DATOS / nombre).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


def _insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(_q(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


NODOS_COLUMNAS, NODOS = _leer_csv("nodos.csv")
CONEXIONES_COLUMNAS, CONEXIONES = _leer_csv("conexiones.csv")

SQL_GRAFO = "\n".join([
    "begin;",
    _insertar("nodo", NODOS_COLUMNAS, NODOS),
    _insertar("conexion", CONEXIONES_COLUMNAS, CONEXIONES),
    "commit;",
])


# -- Preparación del módulo -------------------------------------------------

pg = PostgresDetector()
_error_preparacion: str | None = None


def setUpModule() -> None:  # noqa: N802 (nombre que exige unittest)
    global _error_preparacion
    try:
        pg.iniciar()
        pg.preparar(SQL_GRAFO)
    except Exception as error:  # noqa: BLE001 - se reporta como fallo, no como error
        _error_preparacion = f"no se pudo preparar la base desechable: {error}"
        pg.detener()


def tearDownModule() -> None:  # noqa: N802
    pg.detener()


class DetectorBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable creado en ``setUpModule``."""

    pg = pg

    def setUp(self) -> None:
        if _error_preparacion:
            self.fail(_error_preparacion)

    def psql_ok(self, sql: str) -> str:
        resultado = self.pg.psql(sql, base=BASE)
        if resultado.codigo != 0:
            self.fail(f"la sentencia debía aceptarse: {resultado.error.strip()}")
        return resultado.salida

    def correr(self, *sentencias: str) -> list[str]:
        """Ejecuta sentencias en una transacción que siempre se revierte.

        Así cada prueba construye su escenario sin alterar el estado compartido y
        sin que los trabajos agendados lleguen a ejecutarse (``pg_cron`` solo ve
        ``cron.job`` confirmados).
        """
        return lineas(self.psql_ok("\n".join(["begin;", *sentencias, "rollback;"])))

    def falla(
        self, sentencia: str, *despues: str, preparacion: tuple[str, ...] = ()
    ) -> tuple[str, list[str]]:
        """Ejecuta ``sentencia`` esperando un error y recupera la transacción.

        ``preparacion`` corre antes del savepoint (su efecto sigue vivo en
        ``despues``); lo anterior al savepoint se revierte al final. ``despues``
        corre ya con la transacción sana, como el dueño de las migraciones.
        """
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            *preparacion,
            "savepoint antes;",
            sentencia,
            "rollback to savepoint antes;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql, base=BASE)
        salidas = lineas(resultado.salida)
        return resultado.error, (salidas[-len(despues):] if despues else [])

    def error_de(self, usuario: str, sentencia: str) -> str:
        """Conecta con ``usuario`` y devuelve el error de una sentencia que falla."""
        resultado = self.pg.psql_como(usuario, "\\set VERBOSITY verbose\n" + sentencia)
        self.assertNotEqual(
            resultado.codigo, 0,
            f"{usuario} no debía ejecutar la sentencia: {resultado.salida.strip()}",
        )
        return resultado.error


# -- Umbrales de las dos reglas --------------------------------------------


class PruebasUmbrales(DetectorBase):
    def test_carga_sin_escaneo_no_alerta_antes_del_umbral_y_si_al_cumplirlo(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        _, maletas, fixture = bloque_carga("4001011200", 1, checkin)

        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=19)),
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )
        self.assertEqual(salidas[1], "0|0|0|0")

        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=20)),
            detectar(),
            CONTEO_SQL,
            DETALLE_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 1, "skipped_by_cap": 0, "evaluated": 1},
        )
        self.assertEqual(salidas[1], "1|1|1|1")
        self.assertIn(maletas[0], salidas[2])

    def test_entrega_no_confirmada_no_alerta_antes_del_umbral_y_si_al_cumplirlo(self):
        llegada = datetime(2040, 1, 1, 5, 0, tzinfo=timezone.utc)
        _, maletas, fixture = bloque_entrega("4001010500", 1, llegada)

        salidas = self.correr(
            *fixture,
            horizonte(llegada + timedelta(minutes=99)),
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )
        self.assertEqual(salidas[1], "0|0|0|0")

        salidas = self.correr(
            *fixture,
            horizonte(llegada + timedelta(minutes=100)),
            detectar(),
            DETALLE_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 1, "skipped_by_cap": 0, "evaluated": 1},
        )
        (alerta_id, caso_id, equipaje_id, _, tipo, prioridad, aeropuerto, ultimo,
         objetivo, epoch, estado, origen, generacion, estado_caso,
         epoch_caso, aeropuerto_caso, tipo_caso) = salidas[1].split("|")
        self.assertEqual(equipaje_id, maletas[0])
        self.assertEqual(tipo, "ENTREGA_NO_CONFIRMADA")
        self.assertEqual(tipo_caso, "ENTREGA_NO_CONFIRMADA")
        self.assertEqual(prioridad, "MEDIA")
        self.assertEqual(aeropuerto, "LIM")
        self.assertEqual(aeropuerto_caso, "LIM")
        self.assertEqual(ultimo, "LIM03")
        self.assertEqual(objetivo, "LIM04")
        self.assertEqual(int(epoch), _epoch(llegada + timedelta(minutes=100)))
        self.assertEqual(int(epoch_caso), int(epoch))
        self.assertEqual(estado, "PENDIENTE_REVISION")
        self.assertEqual(estado_caso, "PENDIENTE_VERIFICACION")
        self.assertEqual(origen, "DETECTOR")
        self.assertEqual(generacion, "GENERADOR")
        self.assertRegex(alerta_id, r"^ALT-9[0-9]{4}$")
        self.assertEqual(caso_id, "CAS-" + alerta_id.split("-", 1)[1])
        self.assertGreaterEqual(int(alerta_id.split("-", 1)[1]), 90001)
        self.assertLessEqual(int(alerta_id.split("-", 1)[1]), 99999)


# -- Caso y alerta derivados ------------------------------------------------


class PruebasCasoDerivado(DetectorBase):
    def test_la_alerta_de_carga_copia_los_campos_del_caso(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        vuelo_id, maletas, fixture = bloque_carga("4001011200", 1, checkin)
        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=20)),
            detectar(),
            DETALLE_SQL,
        )
        (alerta_id, caso_id, equipaje_id, vuelo_leido, tipo, prioridad, aeropuerto,
         ultimo, objetivo, epoch, estado, origen, generacion, estado_caso,
         epoch_caso, aeropuerto_caso, tipo_caso) = salidas[1].split("|")
        self.assertEqual(equipaje_id, maletas[0])
        self.assertEqual(vuelo_leido, vuelo_id)
        self.assertEqual(tipo, "CARGA_SIN_ESCANEO")
        self.assertEqual(tipo_caso, "CARGA_SIN_ESCANEO")
        self.assertEqual(prioridad, "ALTA")
        self.assertEqual(aeropuerto, "SCL")
        self.assertEqual(aeropuerto_caso, "SCL")
        # Último nodo **confirmado** del flujo, no una ubicación inventada (§2).
        self.assertEqual(ultimo, "SCL03")
        self.assertEqual(objetivo, "SCL04")
        self.assertEqual(int(epoch), _epoch(checkin + timedelta(minutes=20)))
        self.assertEqual(int(epoch_caso), int(epoch))
        self.assertEqual(estado, "PENDIENTE_REVISION")
        self.assertEqual(estado_caso, "PENDIENTE_VERIFICACION")
        self.assertEqual(origen, "DETECTOR")
        self.assertEqual(generacion, "GENERADOR")
        self.assertRegex(alerta_id, r"^ALT-9[0-9]{4}$")
        self.assertEqual(caso_id, "CAS-" + alerta_id.split("-", 1)[1])

    def test_una_maleta_tiene_a_lo_sumo_una_alerta_por_regla(self):
        # Sin CARGA_CONFIRMADA y sin INGRESO_FAJA: cumple las dos reglas.
        llegada = datetime(2040, 1, 1, 5, 0, tzinfo=timezone.utc)
        salida = llegada - timedelta(minutes=225)
        checkin = salida - timedelta(minutes=30)
        slot = "4001010500"
        vuelo_id = f"VUE-9{slot}"
        maleta = f"BAG-9{slot}01"
        fixture = [
            vuelo(vuelo_id, DIA, "SCL", "LIM", salida, llegada, 1),
            equipaje(maleta, vuelo_id, checkin),
            evento(f"EVT-9{slot}010", maleta, vuelo_id, "SCL02", "SCL",
                   "CHECKIN", checkin),
            evento(f"EVT-9{slot}012", maleta, vuelo_id, "LIM03", "LIM",
                   "DESCARGA_CONFIRMADA", llegada + timedelta(minutes=5)),
        ]

        salidas = self.correr(
            *fixture,
            horizonte(llegada + timedelta(minutes=100)),
            detectar(),
            DETALLE_SQL,
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 2, "skipped_by_cap": 0, "evaluated": 2},
        )
        registros = [linea.split("|") for linea in salidas[1].split(" ; ") if linea]
        self.assertEqual(len(registros), 2)
        self.assertEqual({fila[4] for fila in registros},
                         {"CARGA_SIN_ESCANEO", "ENTREGA_NO_CONFIRMADA"})
        self.assertEqual({fila[5] for fila in registros}, {"ALTA", "MEDIA"})
        self.assertEqual({fila[2] for fila in registros}, {maleta})
        self.assertEqual(salidas[2], "2|2|2|2")

        # Repetir la detección no duplica: la deduplicación es por maleta y regla.
        salidas = self.correr(
            *fixture,
            horizonte(llegada + timedelta(minutes=100)),
            detectar(),
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 2, "skipped_by_cap": 0, "evaluated": 2},
        )
        self.assertEqual(
            json.loads(salidas[1]),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )
        self.assertEqual(salidas[2], "2|2|2|2")

    def test_reejecutar_no_duplica(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        _, _, fixture = bloque_carga("4001011200", 1, checkin)
        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=30)),
            detectar(),
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(json.loads(salidas[0])["created"], 1)
        self.assertEqual(
            json.loads(salidas[1]),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )
        self.assertEqual(salidas[2], "1|1|1|1")


# -- Semilla intacta --------------------------------------------------------


class PruebasSemilla(DetectorBase):
    def test_las_filas_semilla_nunca_se_alertan(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        salida = datetime(2040, 1, 1, 12, 0, tzinfo=timezone.utc)
        llegada = salida + timedelta(minutes=225)
        # La maleta SEMILLA cumple las dos reglas (sin carga y sin ingreso). Si
        # el detector no filtrara por `origen_generacion`, aquí crearía dos.
        fixture = [
            vuelo("VUE-0001", DIA, "SCL", "LIM", salida, llegada, 1, "SEMILLA"),
            equipaje("BAG-000001", "VUE-0001", checkin, "SEMILLA"),
            evento("EVT-0000001", "BAG-000001", "VUE-0001", "SCL02", "SCL",
                   "CHECKIN", checkin, "SEMILLA"),
            "insert into public.caso_busqueda (caso_id, equipaje_id, vuelo_id, "
            "fecha_alerta_utc, aeropuerto, tipo_alerta, ultimo_nodo_confirmado, "
            "nodo_objetivo, estado_caso, origen_generacion) values "
            f"('CAS-0001', 'BAG-000001', 'VUE-0001', "
            f"{_q(_iso(checkin))}::timestamptz, 'SCL', 'CARGA_SIN_ESCANEO', "
            "'SCL02', 'SCL06', 'PENDIENTE_VERIFICACION', 'SEMILLA');",
            "insert into public.alerta (alerta_id, caso_id, equipaje_id, vuelo_id, "
            "fecha_alerta_utc, aeropuerto, tipo_alerta, ultimo_nodo_confirmado, "
            "nodo_objetivo, prioridad, estado_alerta, origen_alerta, "
            "origen_generacion) values "
            f"('ALT-00001', 'CAS-0001', 'BAG-000001', 'VUE-0001', "
            f"{_q(_iso(checkin))}::timestamptz, 'SCL', 'CARGA_SIN_ESCANEO', "
            "'SCL02', 'SCL06', 'MEDIA', 'PENDIENTE_REVISION', "
            "'REGLA_SIMULADA', 'SEMILLA');",
        ]
        salidas = self.correr(
            *fixture,
            horizonte(datetime(2040, 1, 1, 23, 0, tzinfo=timezone.utc)),
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )
        # 0 generadas de 0 casos y 1 alerta/1 caso de la semilla intactos.
        self.assertEqual(salidas[1], "0|0|1|1")


# -- Cupos ------------------------------------------------------------------


class PruebasCupos(DetectorBase):
    def test_el_cupo_de_tres_alertas_alta_se_respeta(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        _, _, fixture = bloque_carga("4001011200", 7, checkin)
        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=30)),
            detectar(),
            CUPOS_SQL,
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 3, "skipped_by_cap": 4, "evaluated": 7},
        )
        self.assertEqual(salidas[1], "3|3")
        self.assertEqual(salidas[2], "3|3|3|3")

    def test_el_cupo_total_de_seis_se_respeta(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        llegada = datetime(2040, 1, 1, 5, 0, tzinfo=timezone.utc)
        _, _, carga = bloque_carga("4001011200", 3, checkin)
        _, _, entrega = bloque_entrega("4001010500", 4, llegada)
        salidas = self.correr(
            *carga,
            *entrega,
            horizonte(checkin + timedelta(minutes=30)),
            detectar(),
            CUPOS_SQL,
            ESTADOS_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 6, "skipped_by_cap": 1, "evaluated": 7},
        )
        self.assertEqual(salidas[1], "3|6")
        self.assertEqual(salidas[2], "PENDIENTE_REVISION:6")

    def test_el_cupo_se_libera_al_cerrar_una_alerta(self):
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        _, _, fixture = bloque_carga("4001011200", 7, checkin)
        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=30)),
            detectar(),
            CUPOS_SQL,
            claims_operador("SCL"),
            # La alerta se elige dentro de la misma transacción: cada corrida
            # revierte su escenario y los identificadores no se reutilizan.
            decision(),
            CUPOS_SQL,
            ESTADOS_SQL,
            detectar(),
            CUPOS_SQL,
            ESTADOS_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 3, "skipped_by_cap": 4, "evaluated": 7},
        )
        self.assertEqual(salidas[1], "3|3")
        decision_datos = json.loads(salidas[2])
        self.assertEqual(decision_datos["decision"], "CONFIRMADA")
        # Cerrada una ALTA, la corrida siguiente crea una sola más y vuelve a 3.
        self.assertEqual(salidas[3], "2|2")
        self.assertEqual(salidas[4], "CONFIRMADA:1,PENDIENTE_REVISION:2")
        self.assertEqual(
            json.loads(salidas[5]),
            {"created": 1, "skipped_by_cap": 3, "evaluated": 4},
        )
        self.assertEqual(salidas[6], "3|3")
        self.assertEqual(salidas[7], "CONFIRMADA:1,PENDIENTE_REVISION:3")


# -- Horizonte y reloj real -------------------------------------------------


class PruebasHorizonte(DetectorBase):
    def test_no_usa_el_reloj_del_sistema(self):
        # Todo el escenario está en 2040: un detector que mirara `now()` no
        # evaluaría ninguna fila (el reloj real es muy anterior).
        checkin = datetime(2040, 1, 1, 10, 0, tzinfo=timezone.utc)
        _, _, fixture = bloque_carga("4001011200", 1, checkin)
        salidas = self.correr(
            *fixture,
            horizonte(checkin + timedelta(minutes=20)),
            detectar(),
            DETALLE_SQL,
        )
        self.assertEqual(json.loads(salidas[0])["created"], 1)
        campos = salidas[1].split("|")
        self.assertEqual(int(campos[9]), _epoch(checkin + timedelta(minutes=20)))

    def test_no_evalua_filas_posteriores_al_horizonte(self):
        checkin = datetime(2040, 1, 2, 10, 0, tzinfo=timezone.utc)
        salida = datetime(2040, 1, 2, 12, 0, tzinfo=timezone.utc)
        slot = "4001021200"
        vuelo_id = f"VUE-9{slot}"
        maleta = f"BAG-9{slot}01"
        fixture = [
            vuelo(vuelo_id, "2040-01-02", "SCL", "LIM", salida,
                  salida + timedelta(minutes=225), 1),
            equipaje(maleta, vuelo_id, checkin),
            evento(f"EVT-9{slot}010", maleta, vuelo_id, "SCL02", "SCL",
                   "CHECKIN", checkin),
        ]
        salidas = self.correr(
            *fixture,
            horizonte(datetime(2040, 1, 1, 10, 20, tzinfo=timezone.utc)),
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )
        self.assertEqual(salidas[1], "0|0|0|0")

    def test_el_horizonte_es_el_mayor_de_los_dos_relojes(self):
        # Reloj del replay: 2040-01-01. Reloj vivo del generador: 2040-01-02.
        # La maleta es de la operación del 2040-01-02 y solo el reloj vivo la
        # alcanza: si el detector usara solo `public.simulacion`, no habría nada.
        checkin = datetime(2040, 1, 1, 20, 0, tzinfo=timezone.utc)
        salida = datetime(2040, 1, 2, 12, 0, tzinfo=timezone.utc)
        slot = "4001021200"
        vuelo_id = f"VUE-9{slot}"
        maleta = f"BAG-9{slot}01"
        fixture = [
            vuelo(vuelo_id, "2040-01-02", "SCL", "LIM", salida,
                  salida + timedelta(minutes=225), 1),
            equipaje(maleta, vuelo_id, checkin),
            evento(f"EVT-9{slot}010", maleta, vuelo_id, "SCL02", "SCL",
                   "CHECKIN", checkin),
            evento(f"EVT-9{slot}011", maleta, vuelo_id, "SCL03", "SCL",
                   "CLASIFICACION_ORIGEN", checkin + timedelta(minutes=10)),
        ]
        salidas = self.correr(
            *fixture,
            horizonte(datetime(2040, 1, 1, 0, 0, tzinfo=timezone.utc)),
            "insert into public.generador_estado (simulacion_id, ancla_utc, "
            "reloj_utc, paso) values ("
            f"{_q(SIM)}, '2040-01-02T00:00:00Z'::timestamptz, "
            "'2040-01-02T00:00:00Z'::timestamptz, 288);",
            detectar(),
            CONTEO_SQL,
        )
        self.assertEqual(
            json.loads(salidas[0]),
            {"created": 1, "skipped_by_cap": 0, "evaluated": 1},
        )
        self.assertEqual(salidas[1], "1|1|1|1")


# -- Operación viva del generador -------------------------------------------


class PruebasGeneradorVivo(DetectorBase):
    def test_deriva_alertas_de_la_operacion_que_genera_el_cron(self):
        # Una plantilla SEMILLA con tres horas de retraso: las maletas del vuelo
        # generado ya hicieron CHECKIN pero su CARGA_CONFIRMADA está en el futuro
        # respecto del horizonte, que es justo el caso de CARGA_SIN_ESCANEO.
        salida = datetime(2040, 1, 1, 12, 0, tzinfo=timezone.utc)
        plantilla = (
            "insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino, "
            "salida_programada_utc, salida_real_utc, llegada_programada_utc, "
            "llegada_real_utc, retraso_salida_min, retraso_llegada_min, "
            "cantidad_equipajes, origen_generacion) values ("
            f"'VUE-0001', {_q(DIA)}, 'SCL', 'LIM', "
            f"{_q(_iso(salida))}::timestamptz, "
            f"{_q(_iso(salida + timedelta(hours=3)))}::timestamptz, "
            f"{_q(_iso(salida + timedelta(minutes=220)))}::timestamptz, "
            f"{_q(_iso(salida + timedelta(minutes=400)))}::timestamptz, "
            "180, 180, 40, 'SEMILLA');"
        )
        generar = (
            "select (public.avanzar_simulacion_generador(p_pasos => 1, "
            "p_clave_idempotencia => {clave}, p_origen => 'CRON', "
            "p_ahora_utc => {ahora}::timestamptz))::text;"
        )
        salidas = self.correr(
            plantilla,
            # La primera llamada solo fija el ancla; la segunda materializa la
            # franja, como el cron cada cinco minutos.
            generar.format(
                clave=_q("cron:204001011155"),
                ahora=_q("2040-01-01T11:55:00Z"),
            ),
            generar.format(
                clave=_q("cron:204001011200"),
                ahora=_q("2040-01-01T12:00:00Z"),
            ),
            detectar(),
            CONTEO_SQL,
            "select count(*) from public.equipaje "
            "where origen_generacion = 'GENERADOR';",
            "select coalesce(string_agg(distinct prioridad, ','), '') "
            "from public.alerta where origen_generacion = 'GENERADOR';",
        )
        primera, segunda = json.loads(salidas[0]), json.loads(salidas[1])
        self.assertEqual(primera["eventos_generados"], 0)
        self.assertGreater(segunda["eventos_generados"], 0)
        # El generador ya no alerta: la cola la deriva el detector del flujo.
        self.assertEqual(segunda["alertas_generadas"], 0)

        maletas = int(salidas[4])
        self.assertGreater(maletas, 3)
        datos = json.loads(salidas[2])
        self.assertEqual(datos["created"], 3)  # cupo de ALTA
        self.assertEqual(datos["evaluated"], maletas)
        self.assertEqual(datos["skipped_by_cap"], maletas - 3)
        self.assertEqual(salidas[3], "3|3|3|3")
        self.assertEqual(salidas[5], "ALTA")


# -- Identidad y privilegios ------------------------------------------------


class PruebasIdentidad(DetectorBase):
    def test_solo_el_planificador_confiable_ejecuta_el_detector(self):
        for rol in ("anon", "authenticated", "api_app"):
            self.assertEqual(
                self.pg.escalar(
                    "select has_function_privilege("
                    f"'{rol}', 'public.detectar_alertas()', 'EXECUTE')"
                ),
                "f",
                rol,
            )
        self.assertEqual(
            self.pg.escalar(
                "select has_function_privilege('service_role', "
                "'public.detectar_alertas()', 'EXECUTE')"
            ),
            "t",
        )
        self.assertEqual(
            self.pg.escalar(
                "select has_function_privilege('api_app', "
                "'public.detectar_alertas()', 'EXECUTE')"
            ),
            "f",
        )

    def test_el_login_del_api_no_ejecuta_el_detector(self):
        error = self.error_de("api_login", detectar())
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(
            self.pg.escalar("select count(*) from public.alerta"), "0"
        )

    def test_la_guarda_rechaza_una_sesion_no_confiable(self):
        # Aun concediendo EXECUTE al login del API, la guarda de identidad lo
        # rechaza: no basta con el privilegio.
        self.psql_ok(
            "grant execute on function public.detectar_alertas() to api_login;"
        )
        try:
            error = self.error_de("api_login", detectar())
        finally:
            self.psql_ok(
                "revoke execute on function public.detectar_alertas() from api_login;"
            )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertIn("identidad de sesión confiable", error)
        self.assertEqual(
            self.pg.escalar("select count(*) from public.alerta"), "0"
        )

    def test_una_identidad_de_service_role_si_detecta(self):
        resultado = self.pg.psql_como("cron_login", detectar())
        self.assertEqual(
            resultado.codigo, 0, resultado.error.strip()
        )
        self.assertEqual(
            json.loads(resultado.salida.strip()),
            {"created": 0, "skipped_by_cap": 0, "evaluated": 0},
        )


# -- Agenda: tercer trabajo -------------------------------------------------


class PruebasAgenda(DetectorBase):
    def test_los_tres_trabajos_conviven_y_la_activacion_es_idempotente(self):
        salidas = self.correr(
            "select (public.activar_cron_simulacion())::text;",
            "select (public.activar_cron_asignacion())::text;",
            "select (public.activar_cron_deteccion())::text;",
            TRABAJOS_SQL,
            "select (public.activar_cron_deteccion())::text;",
            TRABAJOS_SQL,
            "select count(*) from cron.job;",
        )
        detector = json.loads(salidas[2])
        self.assertEqual(detector["trabajo"], "latam-detectar-alertas")
        self.assertEqual(detector["agenda"], "2-59/5 * * * *")
        self.assertTrue(detector["creado"])
        self.assertEqual(detector["funcion"], "public.detectar_alertas")
        self.assertEqual(detector["comando"], "select public.detectar_alertas()")

        trabajos = {}
        for bloque in salidas[3].split(" ; "):
            nombre, agenda, usuario, base, activo, comando = bloque.split("~")
            trabajos[nombre] = {
                "agenda": agenda, "usuario": usuario, "base": base,
                "activo": activo, "comando": comando,
            }
        self.assertEqual(set(trabajos), {
            "latam-avanzar-simulacion",
            "latam-asignar-alertas",
            "latam-detectar-alertas",
        })
        # Orden de los tres trabajos: generador, despacho y detector en minutos
        # distintos de la misma rejilla de cinco.
        self.assertEqual(trabajos["latam-avanzar-simulacion"]["agenda"], "*/5 * * * *")
        self.assertEqual(trabajos["latam-asignar-alertas"]["agenda"], "1-59/5 * * * *")
        self.assertEqual(trabajos["latam-detectar-alertas"]["agenda"], "2-59/5 * * * *")
        identidades = {trabajo["usuario"] for trabajo in trabajos.values()}
        self.assertEqual(len(identidades), 1, identidades)
        bases = {trabajo["base"] for trabajo in trabajos.values()}
        self.assertEqual(bases, {BASE})
        self.assertEqual({trabajo["activo"] for trabajo in trabajos.values()}, {"true"})
        self.assertEqual(
            trabajos["latam-avanzar-simulacion"]["comando"],
            "select public.avanzar_simulacion_generador(1, 'cron:' || "
            "to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')",
        )
        self.assertEqual(
            trabajos["latam-asignar-alertas"]["comando"],
            "select public.asignar_alertas()",
        )

        # Reactivar actualiza el mismo trabajo: sigue habiendo tres.
        repetido = json.loads(salidas[4])
        self.assertFalse(repetido["creado"])
        self.assertEqual(repetido["jobid"], detector["jobid"])
        self.assertEqual(salidas[5], salidas[3])
        self.assertEqual(salidas[6], "3")

    def test_la_agenda_exige_la_simulacion_inicializada(self):
        error, salidas = self.falla(
            "select (public.activar_cron_deteccion())::text;",
            "select count(*) from cron.job;",
            preparacion=(
                "delete from public.generador_ventana_omitida;",
                "delete from public.generador_estado;",
                f"delete from public.simulacion where simulacion_id = {_q(SIM)};",
            ),
        )
        self.assertEqual(sqlstate(error), SQLSTATE_MIGRACION)
        self.assertIn("no está inicializada", error)
        self.assertEqual(salidas[-1], "0")

    def test_el_login_del_api_no_activa_la_agenda(self):
        error = self.error_de(
            "api_login", "select (public.activar_cron_deteccion())::text"
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(self.pg.escalar("select count(*) from cron.job"), "0")

    def test_la_migracion_no_toca_otras_agendas(self):
        # Aplicar la migración no agenda nada: el trabajo se enciende solo con
        # la activación explícita.
        self.assertEqual(self.pg.escalar("select count(*) from cron.job"), "0")


if __name__ == "__main__":
    unittest.main()
