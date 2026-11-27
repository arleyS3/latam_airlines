#!/usr/bin/env python3
"""Pruebas del generador vivo de simulación en SQL (T13/T14 · S8).

Cubren las reglas verificables de la capacidad *live generator* de
``api/migraciones/010_generador.sql`` sobre una base desechable:

- **Un solo camino de generación.** ``public.avanzar_simulacion_generador`` es
  la única entrada que inserta filas; delega el reloj de demostración en la
  función commiteada ``public.avanzar_simulacion`` (``004``) y conserva su
  cerrojo, su idempotencia por clave y su estado terminal.
- **Ventana viva anclada al reloj real.** El ancla se fija en el primer avance
  (despliegue) y la semilla nunca se re-datar: los CSV quedan como historia
  congelada y las filas nuevas se marcan como ``GENERADOR``.
- **Determinismo por paso.** Las decisiones se derivan de ``hashtext`` de la
  semilla, la franja y los identificadores; dos historias idénticas producen
  las mismas filas y los mismos instantes.
- **Ciclo canónico y coherencia de aeropuerto.** Cada maleta generada recorre
  ``CHECKIN``, ``CLASIFICACION_ORIGEN``, ``CARGA_CONFIRMADA``,
  ``DESCARGA_CONFIRMADA``, ``CLASIFICACION_DESTINO`` e ``INGRESO_FAJA``, en ese
  orden, con nodos del aeropuerto de origen o destino del vuelo y solo aristas
  ``disponible`` cuando corresponde.
- **Cupos de incidencia.** La generación ya **no** decide alertas: nunca crea
  `caso_busqueda` ni `alerta`. Los cupos de 3 `ALTA` y 6 `ALTA+MEDIA` abiertas se
  mudaron al detector (`api/migraciones/015_detector_alertas.sql`,
  `api/pruebas/detector_db/`), que deriva la cola del flujo de eventos.
- **Contadores reales.** ``eventos_generados`` y ``alertas_generadas`` informan
  las filas realmente insertadas y la respuesta guardada coincide;
  ``alertas_generadas`` vale 0 porque la generación ya no inserta alertas.
- **Catch-up acotado.** Una llamada materializa como mucho 24 h de pasos y, si
  está más atrás, avanza el reloj marcando el hueco de forma explícita.
- **Semilla intacta y verdad poblada.** Ni los CSV ni la verdad de la semilla
  cambian (huellas antes y después de una generación **confirmada**); la verdad
  de cada maleta generada la escribe el generador, en la misma transacción que el
  hecho, y con ella se clasifican las alertas del detector.
- **Idempotencia y roles.** Repetir una clave no inserta; ``api_app`` solo
  ejecuta con contexto de operador y no escribe tablas; ``service_role`` agenda
  el cron; ``anon``, ``authenticated`` y ``PUBLIC`` quedan sin privilegios.

Cada observación es **una sola línea**: las consultas de la prueba agregan sus
filas con ``string_agg`` y separan los registros con ``' ; '``, de modo que el
resultado de cada sentencia se pueda indexar sin ambigüedad.

Ejecución (solo la biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/generador_db -v

La base es un Postgres 16 desechable en Docker, sin red y sin puertos; si no
está disponible, las pruebas se omiten con motivo explícito. Los CSV de
``datasets/`` se leen en solo lectura: nunca se escribe en el árbol de trabajo.
"""

from __future__ import annotations

import csv
import json
import re
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pg_local import (
    BASE,
    BASE_LIBRE,
    BASE_PAR,
    BASE_TARDIA,
    MIGRACION_VERDAD,
    MIGRACIONES_GENERADOR,
    MIGRACIONES_PREVIAS,
    PostgresLocal,
)

RAIZ = Path(__file__).resolve().parents[3]
DIR_DATOS = RAIZ / "datasets"

SIM = "SIM-PILOTO-2026"
PRINCIPAL = "3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f"
CLAVE_1 = "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"
CLAVE_2 = "5b2f7c1d-9a3e-4c6b-8d0f-2e4a6b8c0d1f"
CLAVE_3 = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"

SQLSTATE_PERMISO = "42501"
SQLSTATE_CANCELADO = "57014"
SQLSTATE_CHECK = "23514"

#: Ancla arbitraria y redonda del reloj real de la prueba (nunca ``now()``).
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

#: Aeropuerto de cada etapa canónica del ciclo de una maleta.
AEROPUERTO_ETAPA = (
    ("CHECKIN", "origen"),
    ("CLASIFICACION_ORIGEN", "origen"),
    ("CARGA_CONFIRMADA", "origen"),
    ("DESCARGA_CONFIRMADA", "destino"),
    ("CLASIFICACION_DESTINO", "destino"),
    ("INGRESO_FAJA", "destino"),
)


def _iso(instante: datetime) -> str:
    return instante.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(instante: datetime) -> int:
    return int(instante.timestamp())


# -- CSV reales, en solo lectura --------------------------------------------


def _leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


VUELOS_COLUMNAS, VUELOS = _leer_csv("base", "vuelos.csv")
EQUIPAJES_COLUMNAS, EQUIPAJES = _leer_csv("base", "equipajes.csv")
NODOS_COLUMNAS, NODOS = _leer_csv("busqueda", "nodos.csv")
CONEXIONES_COLUMNAS, CONEXIONES = _leer_csv("busqueda", "conexiones.csv")
ESCANEOS_COLUMNAS, ESCANEOS = _leer_csv("base", "eventos_escaneo.csv")
INCIDENCIAS_COLUMNAS, INCIDENCIAS = _leer_csv("base", "incidencias.csv")
CASOS_COLUMNAS, CASOS = _leer_csv("busqueda", "casos_busqueda.csv")
ALERTAS_COLUMNAS, ALERTAS = _leer_csv("agentes", "alertas.csv")

NODOS_POR_AEROPUERTO: dict[str, set[str]] = {}
for _nodo in NODOS:
    NODOS_POR_AEROPUERTO.setdefault(_nodo["aeropuerto"], set()).add(_nodo["nodo_id"])

#: Aristas disponibles: las únicas que el generador puede usar al caminar.
ARISTAS: dict[str, set[str]] = {}
for _arco in CONEXIONES:
    if _arco["disponible"].strip().lower() in ("true", "t", "1"):
        ARISTAS.setdefault(_arco["nodo_origen"], set()).add(_arco["nodo_destino"])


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
    """Carga la semilla real completa que necesita el generador.

    Respeta el orden de claves foráneas de §7.2: vuelo → equipaje → nodo →
    conexion → evento_escaneo → incidencia → caso_busqueda → alerta. Las filas
    se insertan **sin** la columna de marca, así que quedan con el valor por
    defecto de la semilla (``SEMILLA``).
    """
    partes = [
        _insertar("vuelo", VUELOS_COLUMNAS, VUELOS),
        _insertar("equipaje", EQUIPAJES_COLUMNAS, EQUIPAJES),
        _insertar("nodo", NODOS_COLUMNAS, NODOS),
        _insertar("conexion", CONEXIONES_COLUMNAS, CONEXIONES),
        _insertar("evento_escaneo", ESCANEOS_COLUMNAS, ESCANEOS),
        _insertar(
            "incidencia", INCIDENCIAS_COLUMNAS, INCIDENCIAS,
            nulos=("fecha_resolucion_utc",),
        ),
        _insertar("caso_busqueda", CASOS_COLUMNAS, CASOS),
        _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
    ]
    return "\n".join(["begin;", *partes, "commit;"])


SQL_SEMILLA = sql_semilla()

# -- Consultas de observación: cada una devuelve **una** línea ---------------

CONTEO_GENERADO_SQL = """
select (select count(*) from public.vuelo where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.equipaje where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.evento_escaneo where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.incidencia where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.caso_busqueda where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.alerta where origen_generacion = 'GENERADOR')::text;
"""

#: Huella de todo lo generado: identificadores, atributos e instantes.
HUELLA_GENERADO_SQL = """
select coalesce(md5(string_agg(linea, E'\\n' order by linea)), 'vacio') from (
    select 'V|' || vuelo_id || '|' || origen || '|' || destino || '|' ||
           extract(epoch from salida_programada_utc)::bigint::text || '|' ||
           extract(epoch from salida_real_utc)::bigint::text || '|' ||
           extract(epoch from llegada_real_utc)::bigint::text || '|' ||
           cantidad_equipajes::text as linea
      from public.vuelo where origen_generacion = 'GENERADOR'
    union all
    select 'B|' || equipaje_id || '|' || vuelo_id || '|' ||
           extract(epoch from fecha_checkin_utc)::bigint::text || '|' ||
           peso_kg::text || '|' || tipo_equipaje || '|' || anticipacion_checkin_min::text
      from public.equipaje where origen_generacion = 'GENERADOR'
    union all
    select 'E|' || evento_id || '|' || equipaje_id || '|' || nodo_id || '|' || aeropuerto ||
           '|' || tipo_evento || '|' || tecnologia || '|' ||
           extract(epoch from fecha_hora_utc)::bigint::text
      from public.evento_escaneo where origen_generacion = 'GENERADOR'
    union all
    select 'I|' || incidencia_id || '|' || equipaje_id || '|' ||
           extract(epoch from fecha_reporte_utc)::bigint::text || '|' ||
           estado_incidencia || '|' || ultimo_nodo_confirmado
      from public.incidencia where origen_generacion = 'GENERADOR'
    union all
    select 'C|' || caso_id || '|' || equipaje_id || '|' || aeropuerto || '|' ||
           tipo_alerta || '|' || ultimo_nodo_confirmado || '|' || nodo_objetivo || '|' ||
           extract(epoch from fecha_alerta_utc)::bigint::text
      from public.caso_busqueda where origen_generacion = 'GENERADOR'
    union all
    select 'A|' || alerta_id || '|' || caso_id || '|' || equipaje_id || '|' ||
           prioridad || '|' || origen_alerta || '|' ||
           extract(epoch from fecha_alerta_utc)::bigint::text
      from public.alerta where origen_generacion = 'GENERADOR'
) filas;
"""

ESTADO_VIVO_SQL = f"""
select extract(epoch from ancla_utc)::bigint || '|' ||
       extract(epoch from reloj_utc)::bigint || '|' || paso::text
  from public.generador_estado where simulacion_id = '{SIM}';
"""

HUECOS_SQL = """
select coalesce(string_agg(
           motivo || '|' || pasos::text || '|' ||
           extract(epoch from desde_utc)::bigint || '|' ||
           extract(epoch from hasta_utc)::bigint,
           ' ; ' order by desde_utc), '')
  from public.generador_ventana_omitida;
"""

VUELOS_SQL = """
select coalesce(string_agg(
           vuelo_id || '|' || origen || '|' || destino || '|' ||
           extract(epoch from salida_programada_utc)::bigint || '|' ||
           cantidad_equipajes::text || '|' || fecha_operacion::text,
           ' ; ' order by vuelo_id), '')
  from public.vuelo where origen_generacion = 'GENERADOR';
"""

EVENTOS_SQL = """
select coalesce(string_agg(
           evento_id || '|' || equipaje_id || '|' || vuelo_id || '|' || nodo_id || '|' ||
           aeropuerto || '|' || tipo_evento || '|' || tecnologia || '|' ||
           resultado_lectura || '|' || extract(epoch from fecha_hora_utc)::bigint,
           ' ; ' order by equipaje_id, fecha_hora_utc, evento_id), '')
  from public.evento_escaneo where origen_generacion = 'GENERADOR';
"""

INCIDENCIAS_ESTADO_SQL = """
select coalesce(string_agg(estado_incidencia || ':' || n::text, ',' order by estado_incidencia), '')
  from (
    select estado_incidencia, count(*) as n
      from public.incidencia
     where origen_generacion = 'GENERADOR'
     group by estado_incidencia
  ) por_estado;
"""

RANGOS_SQL = """
select coalesce(string_agg(linea, ' ; ' order by linea), '') from (
    select 'vuelo_generado|' || count(*) as linea from public.vuelo
     where origen_generacion = 'GENERADOR' and vuelo_id !~ '^VUE-9[0-9]{10}$'
    union all select 'vuelo_semilla|' || count(*) from public.vuelo
     where origen_generacion = 'SEMILLA' and vuelo_id ~ '^VUE-9[0-9]{10}$'
    union all select 'equipaje_generado|' || count(*) from public.equipaje
     where origen_generacion = 'GENERADOR' and equipaje_id !~ '^BAG-9[0-9]{12}$'
    union all select 'equipaje_semilla|' || count(*) from public.equipaje
     where origen_generacion = 'SEMILLA' and equipaje_id ~ '^BAG-9[0-9]{12}$'
    union all select 'evento_generado|' || count(*) from public.evento_escaneo
     where origen_generacion = 'GENERADOR' and evento_id !~ '^EVT-9[0-9]{13}$'
    union all select 'evento_semilla|' || count(*) from public.evento_escaneo
     where origen_generacion = 'SEMILLA' and evento_id ~ '^EVT-9[0-9]{13}$'
    union all select 'incidencia_generado|' || count(*) from public.incidencia
     where origen_generacion = 'GENERADOR' and incidencia_id !~ '^INC-9[0-9]{12}$'
    union all select 'incidencia_semilla|' || count(*) from public.incidencia
     where origen_generacion = 'SEMILLA' and incidencia_id ~ '^INC-9[0-9]{12}$'
    union all select 'caso_generado|' || count(*) from public.caso_busqueda
     where origen_generacion = 'GENERADOR' and caso_id !~ '^CAS-9[0-9]{12}$'
    union all select 'caso_semilla|' || count(*) from public.caso_busqueda
     where origen_generacion = 'SEMILLA' and caso_id ~ '^CAS-9[0-9]{12}$'
    union all select 'alerta_generado|' || count(*) from public.alerta
     where origen_generacion = 'GENERADOR' and alerta_id !~ '^ALT-9[0-9]{12}$'
    union all select 'alerta_semilla|' || count(*) from public.alerta
     where origen_generacion = 'SEMILLA' and alerta_id ~ '^ALT-9[0-9]{12}$'
) marcas;
"""

#: Escaneos por maleta generada: todas deben tener exactamente el ciclo completo.
CICLO_COMPLETO_SQL = """
select coalesce(string_agg(equipaje_id || ':' || n::text, ',' order by equipaje_id), '')
  from (
    select e.equipaje_id,
           (select count(*) from public.evento_escaneo ev
             where ev.equipaje_id = e.equipaje_id) as n
      from public.equipaje e
     where e.origen_generacion = 'GENERADOR'
  ) por_equipaje
 where n <> 6;
"""

NO_CONFIRMADOS_SQL = """
select coalesce(string_agg(evento_id, ',' order by evento_id), '')
  from public.evento_escaneo
 where origen_generacion = 'GENERADOR' and resultado_lectura <> 'CONFIRMADO';
"""

#: Semilla congelada: identificadores, atributos e instantes de sus filas, y la
#: verdad de la simulación que ya existía antes de generar (la semilla nunca se
#: re-etiqueta). La verdad de las maletas ``GENERADOR`` la escribe el generador y
#: se mide aparte en :class:`PruebasVerdadSimulacion`.
HUELLA_SEMILLA_SQL = """
select (select count(*) from public.vuelo
         where origen_generacion = 'SEMILLA')::text || '|' ||
       (select md5(coalesce(string_agg(vuelo_id || ':' || salida_programada_utc::text ||
                                       ':' || cantidad_equipajes::text,
                                       ',' order by vuelo_id), ''))
          from public.vuelo where origen_generacion = 'SEMILLA') || '|' ||
       (select count(*) from public.equipaje
         where origen_generacion = 'SEMILLA')::text || '|' ||
       (select md5(coalesce(string_agg(equipaje_id || ':' || fecha_checkin_utc::text ||
                                       ':' || peso_kg::text,
                                       ',' order by equipaje_id), ''))
          from public.equipaje where origen_generacion = 'SEMILLA') || '|' ||
       (select count(*) from public.evento_escaneo
         where origen_generacion = 'SEMILLA')::text || '|' ||
       (select md5(coalesce(string_agg(evento_id || ':' || nodo_id || ':' ||
                                       fecha_hora_utc::text,
                                       ',' order by evento_id), ''))
          from public.evento_escaneo where origen_generacion = 'SEMILLA') || '|' ||
       (select count(*) from public.incidencia
         where origen_generacion = 'SEMILLA')::text || '|' ||
       (select md5(coalesce(string_agg(incidencia_id || ':' || estado_incidencia || ':' ||
                                       coalesce(fecha_resolucion_utc::text, '-'),
                                       ',' order by incidencia_id), ''))
          from public.incidencia where origen_generacion = 'SEMILLA') || '|' ||
       (select count(*) from public.caso_busqueda
         where origen_generacion = 'SEMILLA')::text || '|' ||
       (select md5(coalesce(string_agg(caso_id || ':' || fecha_alerta_utc::text,
                                       ',' order by caso_id), ''))
          from public.caso_busqueda where origen_generacion = 'SEMILLA') || '|' ||
       (select count(*) from public.alerta
         where origen_generacion = 'SEMILLA')::text || '|' ||
       (select md5(coalesce(string_agg(alerta_id || ':' || origen_alerta || ':' ||
                                       estado_alerta, ',' order by alerta_id), ''))
          from public.alerta where origen_generacion = 'SEMILLA') || '|' ||
       (select count(*) from interno.verdad_simulacion t
         where not exists (select 1 from public.equipaje e
                            where e.equipaje_id = t.equipaje_id
                              and e.origen_generacion = 'GENERADOR'))::text || '|' ||
       (select md5(coalesce(string_agg(t.equipaje_id || ':' || t.verdad::text || ':' ||
                                       t.generado_en::text,
                                       ',' order by t.equipaje_id), ''))
          from interno.verdad_simulacion t
         where not exists (select 1 from public.equipaje e
                            where e.equipaje_id = t.equipaje_id
                              and e.origen_generacion = 'GENERADOR'));
"""

#: Semilla que conserva el formato original (preservación del comportamiento).
FORMATO_SEMILLA_SQL = """
select count(*)::text from public.vuelo
 where origen_generacion = 'SEMILLA' and vuelo_id ~ '^VUE-[0-9]{4}$';
"""

RESPUESTA_GUARDADA_SQL = f"""
select respuesta::text from public.simulacion_ejecucion
 where simulacion_id = '{SIM}' and clave_idempotencia = '{CLAVE_2}'
   and origen = 'MANUAL';
"""

#: Verdad del simulador que el generador escribe, en la misma transacción, por
#: cada maleta que fabrica: 
#:
#: 1. maletas ``GENERADOR``
#: 2. verdades de esas maletas
#: 3. verdades sin ninguna maleta (nunca debe haber filas huérfanas)
#: 4. maletas ``GENERADOR`` sin verdad (nunca debe faltar la etiqueta)
#: 5. incidencias ``GENERADOR``
#: 6. verdades que declaran una incidencia simulada
#:
#: Las filas del canario (``BAG-000001``, semilla) no se cuentan: la verdad se
#: compara contra las maletas marcadas ``GENERADOR``.
VERDAD_CONTEO_SQL = """
select (select count(*) from public.equipaje
         where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from interno.verdad_simulacion t
          join public.equipaje e on e.equipaje_id = t.equipaje_id
         where e.origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from interno.verdad_simulacion t
         where not exists (select 1 from public.equipaje e
                            where e.equipaje_id = t.equipaje_id))::text || '|' ||
       (select count(*) from public.equipaje e
         where e.origen_generacion = 'GENERADOR'
           and not exists (select 1 from interno.verdad_simulacion t
                            where t.equipaje_id = e.equipaje_id))::text || '|' ||
       (select count(*) from public.incidencia
         where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from interno.verdad_simulacion t
          join public.equipaje e on e.equipaje_id = t.equipaje_id
         where e.origen_generacion = 'GENERADOR'
           and t.verdad->'incidencia' <> 'null'::jsonb)::text;
"""

#: Cobertura de la verdad: maletas ``GENERADOR``, maletas sin verdad, alertas
#: ``GENERADOR`` y alertas cuya maleta no tiene verdad.
COBERTURA_SQL = """
select (select count(*) from public.equipaje
         where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.equipaje e
         where e.origen_generacion = 'GENERADOR'
           and not exists (select 1 from interno.verdad_simulacion t
                            where t.equipaje_id = e.equipaje_id))::text || '|' ||
       (select count(*) from public.alerta
         where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.alerta a
         where a.origen_generacion = 'GENERADOR'
           and not exists (select 1 from interno.verdad_simulacion t
                            where t.equipaje_id = a.equipaje_id))::text;
"""

#: Procedencia declarada por la verdad: registro vivo del generador,
#: reconstrucción del backfill de ``018``, o ninguna (las filas de la semilla).
VERDAD_FUENTE_SQL = """
select (select count(*) from interno.verdad_simulacion
         where verdad->>'fuente' = 'GENERADOR')::text || '|' ||
       (select count(*) from interno.verdad_simulacion
         where verdad->>'fuente' = 'RECONSTRUCCION')::text || '|' ||
       (select count(*) from interno.verdad_simulacion
         where verdad->>'fuente' is null)::text;
"""

#: Forma de la verdad y acuerdo con el hecho fabricado. Cada motivo agrega las
#: maletas que lo incumplen; una verdad correcta no produce ningún motivo.
VERDAD_DISCREPANCIAS_SQL = """
with verdades as (
    select t.equipaje_id, t.verdad, e.vuelo_id
      from interno.verdad_simulacion t
      join public.equipaje e on e.equipaje_id = t.equipaje_id
     where e.origen_generacion = 'GENERADOR'
), problemas as (
    -- Claves exactas: la verdad no gana campos que el generador no decidió, y
    -- declara su procedencia (registro vivo o reconstrucción del backfill).
    select 'claves'::text as motivo, v.equipaje_id
      from verdades v
     where (select array_agg(k order by k) from jsonb_object_keys(v.verdad) as k)
           is distinct from array['ciclo', 'destino', 'fuente', 'incidencia',
                                  'origen', 'vuelo_id']
    union all
    select 'fuente', v.equipaje_id
      from verdades v
     where v.verdad->>'fuente' not in ('GENERADOR', 'RECONSTRUCCION')
    union all
    -- El vuelo y los dos aeropuertos son los del hecho fabricado.
    select 'vuelo', v.equipaje_id
      from verdades v
      join public.vuelo vu on vu.vuelo_id = v.vuelo_id
     where v.verdad->>'vuelo_id' is distinct from v.vuelo_id
        or v.verdad->>'origen' is distinct from vu.origen
        or v.verdad->>'destino' is distinct from vu.destino
    union all
    -- El ciclo son las seis etapas canónicas, en orden, con el instante y el
    -- nodo que el generador insertó en `evento_escaneo`.
    select 'ciclo', v.equipaje_id
      from verdades v
     where (
         select coalesce(string_agg(
                    (etapa->>'tipo_evento') || '|' ||
                    (etapa->>'instante_utc') || '|' ||
                    (etapa->>'nodo_id') || '|' ||
                    (etapa->>'aeropuerto'),
                    ',' order by orden), '')
           from jsonb_array_elements(v.verdad->'ciclo')
                with ordinality as c(etapa, orden)
       ) is distinct from (
         select coalesce(string_agg(
                    ev.tipo_evento || '|' ||
                    to_char(ev.fecha_hora_utc at time zone 'UTC',
                            'YYYY-MM-DD"T"HH24:MI:SS"Z"') || '|' ||
                    ev.nodo_id || '|' || ev.aeropuerto,
                    ',' order by ev.fecha_hora_utc, ev.evento_id), '')
           from public.evento_escaneo ev
          where ev.equipaje_id = v.equipaje_id
       )
    union all
    -- La incidencia declarada es exactamente la incidencia fabricada: ni de más
    -- (una maleta sin incidencia declara `null`) ni de menos.
    select 'incidencia', v.equipaje_id
      from verdades v
     where (case when v.verdad->'incidencia' = 'null'::jsonb then null
                 else v.verdad->'incidencia'->>'incidencia_id' end)
           is distinct from (
               select i.incidencia_id from public.incidencia i
                where i.equipaje_id = v.equipaje_id
                  and i.origen_generacion = 'GENERADOR')
    union all
    -- El reporte de la incidencia declarada es el instante fabricado.
    select 'incidencia_reporte', v.equipaje_id
      from verdades v
      join public.incidencia i on i.equipaje_id = v.equipaje_id
     where i.origen_generacion = 'GENERADOR'
       and v.verdad->'incidencia'->>'fecha_reporte_utc'
           is distinct from to_char(i.fecha_reporte_utc at time zone 'UTC',
                                    'YYYY-MM-DD"T"HH24:MI:SS"Z"')
)
select coalesce(string_agg(motivo || ':' || equipaje_id, ' ; ' order by motivo, equipaje_id), '')
  from problemas;
"""

#: Huella de la verdad escrita para las maletas generadas (sin `generado_en`,
#: que es `now()` y no forma parte de lo fabricado).
HUELLA_VERDAD_SQL = """
select coalesce(md5(string_agg(linea, E'\\n' order by linea)), 'vacio') from (
    select e.equipaje_id || '|' || t.verdad::text as linea
      from interno.verdad_simulacion t
      join public.equipaje e on e.equipaje_id = t.equipaje_id
     where e.origen_generacion = 'GENERADOR'
) filas;
"""

#: Clasificación de las alertas derivadas contra la verdad del simulador:
#:
#: 1. alertas ``GENERADOR`` derivadas por `detectar_alertas()`
#: 2. alertas cuya maleta no tiene verdad (la verdad no puede clasificarlas)
#: 3. alertas sobre una maleta **con** una incidencia fabricada (coincidencia con
#:    la incidencia, no causa de la alerta: ver `GENERADOR.md` §14.2)
#: 4. alertas sobre una maleta sin incidencia simulada (falso positivo)
#: 5. falsos positivos que la verdad **no** explica: la etapa que la regla echó de
#:    menos no está fabricada después del umbral de la alerta
ALERTAS_CLASIFICADAS_SQL = """
select (select count(*) from public.alerta
         where origen_generacion = 'GENERADOR')::text || '|' ||
       (select count(*) from public.alerta a
         where a.origen_generacion = 'GENERADOR'
           and not exists (select 1 from interno.verdad_simulacion t
                            where t.equipaje_id = a.equipaje_id))::text || '|' ||
       (select count(*) from public.alerta a
          join interno.verdad_simulacion t on t.equipaje_id = a.equipaje_id
         where a.origen_generacion = 'GENERADOR'
           and t.verdad->'incidencia' <> 'null'::jsonb)::text || '|' ||
       (select count(*) from public.alerta a
          join interno.verdad_simulacion t on t.equipaje_id = a.equipaje_id
         where a.origen_generacion = 'GENERADOR'
           and t.verdad->'incidencia' = 'null'::jsonb)::text || '|' ||
       (select count(*) from public.alerta a
          join interno.verdad_simulacion t on t.equipaje_id = a.equipaje_id
         where a.origen_generacion = 'GENERADOR'
           and t.verdad->'incidencia' = 'null'::jsonb
           and not exists (
               select 1 from jsonb_array_elements(t.verdad->'ciclo') as etapa
                where etapa->>'tipo_evento' = case a.tipo_alerta
                          when 'CARGA_SIN_ESCANEO' then 'CARGA_CONFIRMADA'
                          when 'ENTREGA_NO_CONFIRMADA' then 'INGRESO_FAJA'
                      end
                  and (etapa->>'instante_utc')::timestamptz > a.fecha_alerta_utc
           ))::text;
"""


def llamada(
    *,
    pasos: int | None = 1,
    clave: str | None = None,
    origen: str | None = "MANUAL",
    alcance: str | None = PRINCIPAL,
    hasta: str | None = None,
    ahora: datetime | str | None = None,
) -> str:
    """Construye la llamada al generador con argumentos nombrados."""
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
    if ahora is not None:
        instante = ahora if isinstance(ahora, str) else _iso(ahora)
        argumentos.append(f"p_ahora_utc => {_literal(instante)}::timestamptz")
    return "public.avanzar_simulacion_generador(" + ", ".join(argumentos) + ")"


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


def claims_operador(sub: str = PRINCIPAL, aeropuerto: str = "SCL") -> dict:
    return {"sub": sub, "app_metadata": {"rol": "operador", "aeropuerto": aeropuerto}}


def lineas(salida: str) -> list[str]:
    """Líneas de psql, conservando los resultados vacíos.

    Solo se descarta el salto final del script: un agregado sin filas imprime una
    línea vacía, de modo que cada consulta ocupa exactamente un elemento y las
    posiciones no se desplazan.
    """
    partes = salida.split("\n")
    if partes and partes[-1] == "":
        partes.pop()
    return partes


def registros(linea: str) -> list[dict]:
    """Separa una línea agregada (``' ; '``) en registros ``a|b|c``."""
    claves = ("vuelo_id", "origen", "destino", "slot", "bags", "fecha_operacion")
    return [
        dict(zip(claves, bloque.split("|")))
        for bloque in linea.split(" ; ") if bloque
    ]


# -- Preparación del módulo -------------------------------------------------

pg = PostgresLocal()
_error_preparacion: str | None = None


def _preparar_base(
    base: str, migraciones: tuple[str, ...] = MIGRACIONES_GENERADOR
) -> None:
    aplicadas = pg.aplicar_migraciones(MIGRACIONES_PREVIAS, base=base)
    for nombre, resultado in aplicadas.items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
            )
    for paso in (
        pg.simular_privilegios_por_defecto(base),
        pg.crear_objetos_ajenos(base),
        pg.cargar_semilla(SQL_SEMILLA, base=base),
    ):
        if paso.codigo != 0:
            raise RuntimeError(f"la preparación de {base} falló: {paso.error.strip()}")

    aplicadas = pg.aplicar_migraciones(migraciones, base=base)
    for nombre, resultado in aplicadas.items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} no se pudo aplicar en {base}: "
                f"{resultado.error.strip()}"
            )

    sesiones = pg.crear_sesiones_confiables(base)
    if sesiones.codigo != 0:
        raise RuntimeError(
            f"no se pudieron crear las identidades de sesión: {sesiones.error.strip()}"
        )

    inicializada = pg.psql("select public.inicializar_simulacion();", base=base)
    if inicializada.codigo != 0:
        raise RuntimeError(
            f"la inicialización de la simulación falló: {inicializada.error.strip()}"
        )

    # Canario de la verdad del simulador: si el generador la escribiera, la
    # huella de la semilla cambiaría. Se carga una sola vez, como propietario.
    canario = pg.psql(
        "insert into interno.verdad_simulacion (equipaje_id, verdad, generado_en) "
        "values ('BAG-000001', '{\"canario\": true}'::jsonb, "
        "'2026-01-01T00:00:00Z') on conflict (equipaje_id) do nothing;",
        base=base,
    )
    if canario.codigo != 0:
        raise RuntimeError(f"no se pudo cargar el canario: {canario.error.strip()}")


def _generar_antes_de_la_verdad() -> None:
    """Fabrica operación y deriva alertas en la base que todavía no tiene 018.

    Veinticuatro avances de 30 minutos con el detector entre ellos, como el
    cron: así quedan maletas ``GENERADOR`` y una cola de alertas derivada, todo
    **confirmado** en la base. Es el estado de la base del piloto: fabricó con
    ``015`` y nada escribió todavía en ``interno.verdad_simulacion``.
    """
    sentencias = ["begin;", bloque_claims(claims_operador())]
    for paso in range(24):
        momento = T0 + timedelta(minutes=30 * paso)
        sentencias.append(
            f"select ({llamada(ahora=momento, clave=f'tardia-{paso}')})::text;")
        sentencias.append("select public.detectar_alertas()::text;")
    sentencias.append("commit;")
    resultado = pg.psql("\n".join(sentencias), base=BASE_TARDIA)
    if resultado.codigo != 0:
        raise RuntimeError(
            f"la generación previa a 018 falló en {BASE_TARDIA}: {resultado.error.strip()}"
        )


def setUpModule() -> None:  # noqa: N802 (nombre que exige unittest)
    global _error_preparacion
    try:
        pg.iniciar()
        for base in (BASE_PAR, BASE_LIBRE, BASE_TARDIA):
            pg.crear_base(base)
        for base in (BASE, BASE_PAR, BASE_LIBRE):
            _preparar_base(base)
        # La base del piloto: generó con 015 y **sin** 018. El test de la verdad
        # retroactiva aplica después 018 sobre este mismo estado.
        _preparar_base(BASE_TARDIA, MIGRACIONES_GENERADOR[:-1])
        _generar_antes_de_la_verdad()
    except Exception as error:  # noqa: BLE001 - se reporta como fallo, no como error
        _error_preparacion = f"no se pudo preparar la base desechable: {error}"
        pg.detener()


def tearDownModule() -> None:  # noqa: N802
    pg.detener()


class GeneradorBase(unittest.TestCase):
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

    def escalar(self, sql: str, base: str = BASE) -> str:
        return self.pg.escalar(sql, base=base)

    def filas(self, sql: str, base: str = BASE) -> list[str]:
        return self.pg.filas(sql, base=base)

    # -- llamadas dentro de una transacción --------------------------------
    def generar_varias(
        self,
        pasos: list[dict],
        *consultas: str,
        base: str = BASE,
        claims=...,
        confirmar: bool = False,
    ) -> tuple[list[dict], list[str]]:
        """Encadena varias llamadas y consultas en una transacción.

        Todo ocurre dentro de la misma transacción, así que las consultas
        observan exactamente lo que las llamadas escribieron. Por defecto la
        transacción se revierte y ninguna prueba altera el estado compartido del
        módulo; ``confirmar=True`` la confirma para la prueba que necesita leer
        desde otra sesión.
        """
        contexto = claims_operador() if claims is ... else claims
        sentencias = [bloque_claims(contexto)] if contexto is not None else []
        sentencias += [f"select ({llamada(**paso)})::text;" for paso in pasos]
        sentencias += list(consultas)
        cierre = "commit;" if confirmar else "rollback;"
        salida = self.psql_ok("\n".join(["begin;", *sentencias, cierre]), base=base)
        partes = lineas(salida)
        respuestas = [json.loads(parte) for parte in partes[: len(pasos)]]
        return respuestas, partes[len(pasos):]

    # -- sentencias que deben fallar sin dejar rastro ----------------------
    def falla(self, sentencia: str, *despues: str, base: str = BASE) -> tuple[str, list[str]]:
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            bloque_claims(claims_operador()),
            "savepoint antes_de_la_sentencia;",
            sentencia,
            "rollback to savepoint antes_de_la_sentencia;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql, base=base)
        partes = lineas(resultado.salida)
        salidas = partes[-len(despues):] if despues else []
        return resultado.error, salidas

    def identidad_rechazada(
        self, usuario: str, sentencia: str, *despues: str
    ) -> tuple[str, list[str]]:
        """Ejecuta con ``session_user`` cambiado y espera un rechazo."""
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            bloque_claims(claims_operador()),
            "savepoint antes_de_la_identidad;",
            f"set session authorization {usuario};",
            sentencia,
            "rollback to savepoint antes_de_la_identidad;",
            "reset session authorization;",
            *despues,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        partes = lineas(resultado.salida)
        salidas = partes[-len(despues):] if despues else []
        return resultado.error, salidas

    def identidad_permite(
        self, usuario: str, *sentencias: str, despues: tuple[str, ...] = ()
    ) -> list[str]:
        """Ejecuta ``sentencias`` como ``usuario`` y luego lee como propietario."""
        sql = "\n".join([
            "begin;",
            f"set session authorization {usuario};",
            bloque_claims(claims_operador()),
            *sentencias,
            "reset session authorization;",
            *despues,
            "rollback;",
        ])
        return lineas(self.psql_ok(sql))

    # -- validaciones sobre las filas generadas ----------------------------


# -- Determinismo -----------------------------------------------------------


class PruebasDeterminismo(GeneradorBase):
    def test_dos_historias_identicas_producen_las_mismas_filas(self):
        pasos = [
            {"ahora": T0, "clave": CLAVE_1},
            {"ahora": T0 + timedelta(minutes=5), "clave": CLAVE_2},
            {"ahora": T0 + timedelta(hours=2), "clave": CLAVE_3},
        ]
        _, salidas_a = self.generar_varias(
            pasos, CONTEO_GENERADO_SQL, HUELLA_GENERADO_SQL, VUELOS_SQL, base=BASE
        )
        _, salidas_b = self.generar_varias(
            pasos, CONTEO_GENERADO_SQL, HUELLA_GENERADO_SQL, VUELOS_SQL, base=BASE_PAR
        )

        self.assertEqual(salidas_a, salidas_b)
        conteo = [int(parte) for parte in salidas_a[0].split("|")]
        # Cuatro franjas de vuelo (00:30, 01:00, 01:30, 02:00) en dos horas.
        self.assertEqual(conteo[0], 4)
        self.assertGreater(conteo[1], 0)
        self.assertEqual(conteo[2], conteo[1] * 6)
        self.assertEqual(len(registros(salidas_a[2])), 4)

    def test_repetir_la_clave_no_cambia_la_generacion(self):
        pasos = [
            {"ahora": T0, "clave": CLAVE_1},
            {"ahora": T0 + timedelta(minutes=30), "clave": CLAVE_2},
        ]
        respuestas, salidas = self.generar_varias(
            pasos + [pasos[1]], HUELLA_GENERADO_SQL, base=BASE_PAR
        )
        self.assertFalse(respuestas[1]["idempotente"])
        self.assertTrue(respuestas[2]["idempotente"])
        _, otra = self.generar_varias(pasos, HUELLA_GENERADO_SQL, base=BASE)
        self.assertEqual(salidas, otra)


# -- Marca, rangos reservados y ciclo canónico ------------------------------


class PruebasCicloCanonico(GeneradorBase):
    def test_marca_las_filas_generadas_y_respeta_los_rangos_reservados(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=2), "clave": CLAVE_2},
            ],
            RANGOS_SQL,
            CONTEO_GENERADO_SQL,
            FORMATO_SEMILLA_SQL,
        )

        infracciones = {
            linea.split("|")[0]: int(linea.split("|")[1])
            for linea in salidas[0].split(" ; ")
        }
        self.assertEqual(len(infracciones), 12)
        for nombre, cuantos in infracciones.items():
            self.assertEqual(cuantos, 0, nombre)

        conteo = [int(parte) for parte in salidas[1].split("|")]
        # Vuelos, maletas y escaneos son siempre muchos; la generación ya no
        # crea casos ni alertas: la cola se deriva del flujo de eventos.
        self.assertGreater(conteo[0], 0, conteo)
        self.assertGreater(conteo[1], 0, conteo)
        self.assertGreater(conteo[2], 0, conteo)
        self.assertEqual(conteo[4], 0, conteo)
        self.assertEqual(conteo[5], 0, conteo)
        self.assertEqual(salidas[2], "200")

    def test_ciclo_canonico_en_orden_y_con_coherencia_de_aeropuerto(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=1), "clave": CLAVE_2},
            ],
            VUELOS_SQL,
            EVENTOS_SQL,
            CICLO_COMPLETO_SQL,
            NO_CONFIRMADOS_SQL,
        )

        vuelos = {fila["vuelo_id"]: fila for fila in registros(salidas[0])}
        self.assertGreaterEqual(len(vuelos), 2)
        self.assertEqual(salidas[2], "")
        self.assertEqual(salidas[3], "")

        por_equipaje: dict[str, list[dict]] = {}
        for linea in salidas[1].split(" ; "):
            if linea == "":
                continue
            (
                evento_id, equipaje_id, vuelo_id, nodo, aeropuerto,
                tipo, tecnologia, resultado, epoch,
            ) = linea.split("|")
            por_equipaje.setdefault(equipaje_id, []).append({
                "evento_id": evento_id,
                "vuelo_id": vuelo_id,
                "nodo": nodo,
                "aeropuerto": aeropuerto,
                "tipo": tipo,
                "tecnologia": tecnologia,
                "resultado": resultado,
                "epoch": int(epoch),
            })

        self.assertTrue(por_equipaje)
        for equipaje_id, ciclo in por_equipaje.items():
            self.assertEqual(len(ciclo), len(AEROPUERTO_ETAPA), equipaje_id)
            vuelo = vuelos[ciclo[0]["vuelo_id"]]
            anterior = None
            for evento, (etapa, lado) in zip(ciclo, AEROPUERTO_ETAPA):
                self.assertEqual(evento["tipo"], etapa, equipaje_id)
                self.assertEqual(evento["resultado"], "CONFIRMADO", etapa)
                aeropuerto = vuelo[lado]
                self.assertEqual(evento["aeropuerto"], aeropuerto, (equipaje_id, etapa))
                self.assertIn(evento["nodo"], NODOS_POR_AEROPUERTO[aeropuerto], etapa)
                if anterior is not None:
                    self.assertGreater(evento["epoch"], anterior["epoch"], etapa)
                    if anterior["aeropuerto"] == evento["aeropuerto"] \
                            and anterior["nodo"] != evento["nodo"]:
                        self.assertIn(
                            evento["nodo"],
                            ARISTAS.get(anterior["nodo"], set()),
                            f"arista no disponible: {anterior['nodo']} -> {evento['nodo']}",
                        )
                anterior = evento


# -- Generación sin cola de alertas ----------------------------------------


class PruebasGeneracionSinAlertas(GeneradorBase):
    def test_la_generacion_no_crea_casos_ni_alertas(self):
        respuestas, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=24), "clave": CLAVE_2},
            ],
            CONTEO_GENERADO_SQL,
        )
        # La operación se materializa igual (vuelos, maletas, escaneos e
        # incidencias) pero la cola de alertas ya no sale del generador: la
        # deriva public.detectar_alertas() del flujo de eventos.
        conteo = [int(parte) for parte in salidas[0].split("|")]
        vuelos, maletas, escaneos, incidencias, casos, alertas = conteo
        self.assertGreater(vuelos, 0, conteo)
        self.assertGreater(maletas, 0, conteo)
        self.assertEqual(escaneos, maletas * 6, conteo)
        self.assertGreater(incidencias, 0, conteo)
        self.assertEqual(casos, 0, conteo)
        self.assertEqual(alertas, 0, conteo)
        self.assertEqual(respuestas[1]["alertas_generadas"], 0)

    def test_las_incidencias_siguen_creandose_y_resolviendose(self):
        # Preservación del barrido: la resolución por antigüedad determinista no
        # dependía de la alerta y sigue vigente.
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=48), "clave": CLAVE_2},
            ],
            INCIDENCIAS_ESTADO_SQL,
        )
        estados = dict(
            (nombre, int(cuantos))
            for nombre, cuantos in (
                linea.split(":") for linea in salidas[0].split(",") if linea
            )
        )
        self.assertGreater(estados.get("EN_INVESTIGACION", 0), 0, estados)
        self.assertGreater(estados.get("RESUELTA", 0), 0, estados)

    def test_calibracion_de_vuelos_maletas_e_incidencias(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=24), "clave": CLAVE_2},
                {"ahora": T0 + timedelta(hours=48), "clave": CLAVE_3},
            ],
            VUELOS_SQL,
            CONTEO_GENERADO_SQL,
        )
        vuelos = registros(salidas[0])
        # Un vuelo cada 30 minutos de tiempo vivo: 48 por día.
        self.assertEqual(len(vuelos), 96)
        for vuelo in vuelos:
            self.assertGreaterEqual(int(vuelo["bags"]), 8)
            self.assertLessEqual(int(vuelo["bags"]), 60)
            self.assertNotEqual(vuelo["origen"], vuelo["destino"])

        conteo = [int(parte) for parte in salidas[1].split("|")]
        _, maletas, _, incidencias, casos, alertas = conteo
        self.assertEqual(maletas, sum(int(vuelo["bags"]) for vuelo in vuelos))
        self.assertGreater(incidencias / maletas, 0.02)
        self.assertLess(incidencias / maletas, 0.05)
        # La cola ya no se decide aquí: ni casos ni alertas por generación.
        self.assertEqual(casos, 0)
        self.assertEqual(alertas, 0)


# -- Verdad retroactiva (la base que ya había generado sin 018) ------------------


class PruebasVerdadRetroactiva(GeneradorBase):
    """``018`` no deja sin etiqueta a las maletas que se fabricaron antes de él.

    La base ``latam_generador_tardia`` reprodujo el estado del piloto: ``001``–
    ``004``, la semilla, ``010`` y ``015``, con operación ya fabricada y alertas
    ya derivadas. Aplicar ``018`` ahí es el escenario que el verificador midió
    (1627 maletas y 3 alertas sin verdad): la migración **rellena** la verdad a
    partir de los hechos guardados en lugar de fallar cerrado, que la volvería
    inaplicable en la base viva.
    """

    def test_018_rellena_la_verdad_de_lo_que_ya_se_habia_fabricado(self):
        antes_semilla = self.escalar(HUELLA_SEMILLA_SQL, base=BASE_TARDIA)
        antes_hechos = self.escalar(HUELLA_GENERADO_SQL, base=BASE_TARDIA)

        maletas, sin_verdad, alertas, alertas_sin_verdad = (
            int(parte) for parte in self.escalar(COBERTURA_SQL, base=BASE_TARDIA).split("|")
        )
        # El bloqueo, tal cual: hay hechos y alertas, y nada de verdad.
        self.assertGreater(maletas, 0)
        self.assertGreater(alertas, 0)
        self.assertEqual(sin_verdad, maletas, "018 todavía no se aplicó")
        self.assertEqual(alertas_sin_verdad, alertas)

        aplicadas = self.pg.aplicar_migraciones((MIGRACION_VERDAD.name,), base=BASE_TARDIA)
        resultado = aplicadas[MIGRACION_VERDAD.name]
        self.assertEqual(resultado.codigo, 0, resultado.error.strip())

        maletas, sin_verdad, alertas, alertas_sin_verdad = (
            int(parte) for parte in self.escalar(COBERTURA_SQL, base=BASE_TARDIA).split("|")
        )
        self.assertEqual(sin_verdad, 0, "ninguna maleta anterior queda sin verdad")
        self.assertEqual(alertas_sin_verdad, 0, "ninguna alerta anterior queda sin verdad")

        # La reconstrucción reproduce los hechos guardados, no otros.
        self.assertEqual(self.escalar(VERDAD_DISCREPANCIAS_SQL, base=BASE_TARDIA), "")
        self.assertEqual(
            self.escalar(VERDAD_CONTEO_SQL, base=BASE_TARDIA).split("|")[1], str(maletas)
        )

        # Procedencia explícita: nada de lo reconstruido se declara registro vivo.
        generador, reconstruccion, sin_fuente = (
            int(parte) for parte in self.escalar(VERDAD_FUENTE_SQL, base=BASE_TARDIA).split("|")
        )
        self.assertEqual((generador, reconstruccion), (0, maletas))
        self.assertEqual(sin_fuente, 1, "el canario de la semilla no declara procedencia")

        # No pisa la verdad que ya existía ni toca ninguna otra tabla.
        self.assertEqual(
            self.escalar(
                "select verdad::text from interno.verdad_simulacion "
                "where equipaje_id = 'BAG-000001'",
                base=BASE_TARDIA,
            ),
            '{"canario": true}',
        )
        self.assertEqual(self.escalar(HUELLA_SEMILLA_SQL, base=BASE_TARDIA), antes_semilla)
        self.assertEqual(self.escalar(HUELLA_GENERADO_SQL, base=BASE_TARDIA), antes_hechos)

    def test_la_generacion_posterior_se_sigue_registrando_en_vivo(self):
        # Después del backfill, una franja nueva escribe verdad de la otra clase:
        # registro vivo, no reconstrucción. La migración se aplica aquí también
        # para que el caso corra solo: es idempotente.
        aplicadas = self.pg.aplicar_migraciones((MIGRACION_VERDAD.name,), base=BASE_TARDIA)
        resultado = aplicadas[MIGRACION_VERDAD.name]
        self.assertEqual(resultado.codigo, 0, resultado.error.strip())
        _, salidas = self.generar_varias(
            [{"ahora": T0 + timedelta(hours=13), "clave": "posterior-1"}],
            COBERTURA_SQL,
            VERDAD_FUENTE_SQL,
            base=BASE_TARDIA,
        )
        maletas, sin_verdad, _, alertas_sin_verdad = (
            int(parte) for parte in salidas[0].split("|")
        )
        self.assertEqual(sin_verdad, 0)
        self.assertEqual(alertas_sin_verdad, 0)
        generador, reconstruccion, sin_fuente = (
            int(parte) for parte in salidas[1].split("|")
        )
        self.assertGreater(generador, 0, "la franja nueva se registra en vivo")
        self.assertGreater(reconstruccion, 0, "lo anterior sigue siendo reconstrucción")
        # Una verdad por maleta generada; el canario de la semilla queda aparte.
        self.assertEqual(generador + reconstruccion, maletas)
        self.assertEqual(sin_fuente, 1)

    def test_api_app_no_puede_leer_la_verdad(self):
        # La verdad es interna: ni USAGE sobre el esquema ni SELECT sobre la tabla.
        self.assertEqual(
            self.escalar("select has_schema_privilege('api_app', 'interno', 'USAGE')::text"),
            "false",
        )
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('api_app', "
                "'interno.verdad_simulacion', 'SELECT')::text"
            ),
            "false",
        )

    def test_la_migracion_no_contiene_ddl(self):
        # Sin DDL: reaplicarla es seguro y no toca esquema ni datos ajenos. Los
        # cuerpos `$$…$$` (funciones y bloques) se enmascaran para no confundir
        # su SQL interno con DDL de la migración.
        texto = MIGRACION_VERDAD.read_text(encoding="utf-8")
        sin_cuerpos = re.sub(r"\$\$.*?\$\$", "$$$$", texto, flags=re.S)
        for prohibido in (
            "create table", "alter table", "create index", "drop ", "truncate",
        ):
            self.assertNotIn(prohibido, sin_cuerpos.lower(), prohibido)


# -- Verdad del simulador --------------------------------------------------


class PruebasVerdadSimulacion(GeneradorBase):
    """`interno.verdad_simulacion` la escribe el generador, no un cargador.

    La verdad etiqueta lo que el generador fabricó para cada maleta, en la
    misma transacción y desde las mismas variables que usó para insertar los
    hechos: la incidencia simulada y el ciclo de seis lecturas con sus
    instantes. Con eso una alerta derivada por `detectar_alertas()` se puede
    clasificar en `CON_INCIDENCIA_FABRICADA` (la maleta **además** tiene una
    incidencia fabricada: coincidencia, no causa) o `SIN_INCIDENCIA_FABRICADA`
    (la lectura que la regla echó de menos está fabricada después del umbral de
    la alerta).
    """

    def test_la_generacion_escribe_la_verdad_de_cada_maleta(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=2), "clave": CLAVE_2},
            ],
            VERDAD_CONTEO_SQL,
        )
        maletas, verdades, huerfanas, sin_verdad, incidencias, con_incidencia = (
            int(parte) for parte in salidas[0].split("|")
        )
        self.assertGreater(maletas, 0)
        self.assertEqual(verdades, maletas, "una verdad por maleta fabricada")
        self.assertEqual(huerfanas, 0, "ninguna verdad sin maleta")
        self.assertEqual(sin_verdad, 0, "ninguna maleta sin verdad")
        self.assertGreater(incidencias, 0)
        self.assertEqual(
            con_incidencia, incidencias,
            "la verdad declara una incidencia simulada por cada incidencia fabricada",
        )

    def test_la_verdad_tiene_la_forma_del_hecho_fabricado(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=2), "clave": CLAVE_2},
            ],
            VERDAD_DISCREPANCIAS_SQL,
            VERDAD_CONTEO_SQL,
        )
        self.assertEqual(salidas[0], "", "motivos de discrepancia")
        # Una incidencia confirmada por la verdad es la que la maleta tiene: el
        # conteo ya lo comprueba, aquí solo se fija que hubo ambas ramas.
        _, verdades, _, _, incidencias, con_incidencia = (
            int(parte) for parte in salidas[1].split("|")
        )
        self.assertGreater(verdades, incidencias)
        self.assertGreater(con_incidencia, 0)

    def test_la_verdad_es_determinista(self):
        pasos = [
            {"ahora": T0, "clave": CLAVE_1},
            {"ahora": T0 + timedelta(minutes=5), "clave": CLAVE_2},
            {"ahora": T0 + timedelta(hours=2), "clave": CLAVE_3},
        ]
        _, salidas_a = self.generar_varias(
            pasos, VERDAD_CONTEO_SQL, HUELLA_VERDAD_SQL, base=BASE
        )
        _, salidas_b = self.generar_varias(
            pasos, VERDAD_CONTEO_SQL, HUELLA_VERDAD_SQL, base=BASE_PAR
        )
        self.assertEqual(salidas_a, salidas_b)
        self.assertNotEqual(salidas_a[1], "vacio")

    def test_la_verdad_permite_clasificar_las_alertas_derivadas(self):
        """Control: cada alerta derivada se clasifica con la verdad.

        El detector se corre entre avances, como en el cron, para que evalúe
        cada franja en su propio horizonte.
        """
        sentencias = ["begin;", bloque_claims(claims_operador())]
        for paso in range(24):
            momento = T0 + timedelta(minutes=30 * paso)
            sentencias.append(
                f"select ({llamada(ahora=momento, clave=f'verdad-{paso}')})::text;")
            sentencias.append("select public.detectar_alertas()::text;")
        sentencias += [ALERTAS_CLASIFICADAS_SQL, "rollback;"]
        salidas = lineas(self.psql_ok("\n".join(sentencias)))

        total, sin_verdad, reales, falsos, sin_explicacion = (
            int(parte) for parte in salidas[-1].split("|")
        )
        self.assertGreater(total, 0, "el detector debe derivar alertas")
        self.assertEqual(sin_verdad, 0, "toda alerta tiene verdad que la clasifique")
        self.assertEqual(
            reales + falsos, total,
            "cada alerta queda con o sin incidencia fabricada, sin resto",
        )
        self.assertEqual(
            sin_explicacion, 0,
            "un falso positivo siempre tiene la lectura fabricada después del umbral",
        )

    def test_la_clasificacion_ve_una_incidencia_declarada_y_no_la_inventa(self):
        """El clasificador no puede ser ciego a una verdad siempre nula.

        Con la verdad tal como la escribe el generador, los dos ramos de la
        clasificación se ejercen: primero se comprueba que hay incidencias
        declaradas (una verdad siempre `null` falla aquí), después que un falso
        positivo con la lectura fabricada después del umbral se explica, y
        finalmente se declara una incidencia sobre una maleta **alertada** y se
        exige que el ramo `CON_INCIDENCIA_FABRICADA` cuente exactamente 1. Todo en
        una transacción revertida: no queda rastro.
        """
        sentencias = ["begin;", bloque_claims(claims_operador())]
        for paso in range(24):
            momento = T0 + timedelta(minutes=30 * paso)
            sentencias.append(
                f"select ({llamada(ahora=momento, clave=f'clasificar-{paso}')})::text;")
            sentencias.append("select public.detectar_alertas()::text;")
        sentencias += [ALERTAS_CLASIFICADAS_SQL, VERDAD_CONTEO_SQL, "rollback;"]
        salidas = lineas(self.psql_ok("\n".join(sentencias)))

        total, sin_verdad, reales, falsos, sin_explicacion = (
            int(parte) for parte in salidas[-2].split("|")
        )
        con_incidencia = int(salidas[-1].split("|")[5])
        self.assertGreater(total, 0)
        self.assertEqual(sin_verdad, 0)
        # El generador **sí** declara incidencias: una verdad siempre nula muere aquí.
        self.assertGreater(con_incidencia, 0, "la verdad declara incidencias fabricadas")
        # Y sin ninguna alerta sobre esas maletas, el ramo
        # CON_INCIDENCIA_FABRICADA no cuenta nada: el clasificador lee la
        # etiqueta, no la deduce.
        self.assertEqual((reales, falsos, sin_explicacion), (0, total, 0))

        # Se declara una incidencia sobre una maleta alertada: el ramo
        # CON_INCIDENCIA_FABRICADA debe pasar de 0 a 1, y el falso positivo
        # restante sigue explicado.
        mutacion = (
            "update interno.verdad_simulacion set verdad = jsonb_set(verdad, "
            "'{incidencia}', '{\"incidencia_id\": \"INC-SINTETICA\", "
            "\"tipo_incidencia\": \"NO_ENTREGADO_EN_PLAZO\", "
            "\"fecha_reporte_utc\": \"2026-12-01T00:00:00Z\"}'::jsonb) "
            "where equipaje_id = (select equipaje_id from public.alerta "
            "where origen_generacion = 'GENERADOR' order by alerta_id limit 1);"
        )
        clasificacion = self.psql_ok("\n".join([
            "begin;",
            *sentencias[1:-2],
            mutacion,
            ALERTAS_CLASIFICADAS_SQL,
            "rollback;",
        ]))
        total, sin_verdad, reales, falsos, sin_explicacion = (
            int(parte) for parte in lineas(clasificacion)[-1].split("|")
        )
        self.assertEqual(reales, 1, "una incidencia declarada se clasifica como CON_INCIDENCIA_FABRICADA")
        self.assertEqual(falsos, total - 1)
        self.assertEqual(sin_explicacion, 0)

        # Y si la verdad fuera siempre nula, el clasificador no inventa coincidencias
        # con incidencia fabricada: el ramo vuelve a 0 y todas las alertas son
        # falsos positivos.
        siempre_nula = self.psql_ok("\n".join([
            "begin;",
            *sentencias[1:-2],
            "update interno.verdad_simulacion "
            "set verdad = jsonb_set(verdad, '{incidencia}', 'null'::jsonb);",
            ALERTAS_CLASIFICADAS_SQL,
            "rollback;",
        ]))
        total, sin_verdad, reales, falsos, sin_explicacion = (
            int(parte) for parte in lineas(siempre_nula)[-1].split("|")
        )
        self.assertEqual((reales, sin_explicacion), (0, 0))
        self.assertEqual(falsos, total)

    def test_re_aplicar_la_migracion_es_seguro(self):
        # 018 no crea tablas, columnas ni índices: reemplaza la función y repite
        # revoques y concesiones. Aplicarla otra vez no falla, no duplica nada y
        # la verdad escrita no cambia.
        antes = self.escalar(HUELLA_VERDAD_SQL, base=BASE_LIBRE)
        for intento in range(2):
            aplicadas = self.pg.aplicar_migraciones(
                (MIGRACION_VERDAD.name,), base=BASE_LIBRE)
            resultado = aplicadas[MIGRACION_VERDAD.name]
            self.assertEqual(
                resultado.codigo, 0,
                f"reintento {intento + 1}: {resultado.error.strip()}",
            )
        self.assertEqual(self.escalar(HUELLA_VERDAD_SQL, base=BASE_LIBRE), antes)

        _, salidas = self.generar_varias(
            [
                {"ahora": T0 + timedelta(hours=7), "clave": "reintento-1"},
                {"ahora": T0 + timedelta(hours=8), "clave": "reintento-2"},
            ],
            VERDAD_CONTEO_SQL,
            base=BASE_LIBRE,
        )
        maletas, verdades, huerfanas, sin_verdad, _, _ = (
            int(parte) for parte in salidas[0].split("|")
        )
        self.assertGreater(maletas, 0)
        self.assertEqual(verdades, maletas)
        self.assertEqual(huerfanas, 0)
        self.assertEqual(sin_verdad, 0)

    def test_un_error_no_deja_hechos_sin_verdad(self):
        sql = "\n".join([
            r"\set VERBOSITY verbose",
            r"\set ON_ERROR_STOP off",
            "begin;",
            bloque_claims(claims_operador()),
            "savepoint antes_del_avance;",
            f"select ({llamada(ahora=T0 + timedelta(minutes=30), clave=CLAVE_1)})::text;",
            "select 1 / 0;",
            "rollback to savepoint antes_del_avance;",
            VERDAD_CONTEO_SQL,
            "rollback;",
        ])
        resultado = self.pg.psql(sql)
        self.assertIn("division by zero", resultado.error)
        conteo = [int(parte) for parte in lineas(resultado.salida)[-1].split("|")]
        self.assertEqual(conteo, [0, 0, 0, 0, 0, 0], "ni hecho ni verdad a medias")


# -- Catch-up acotado -------------------------------------------------------


class PruebasCatchUp(GeneradorBase):
    def test_una_llamada_materializa_como_mucho_24_horas(self):
        respuestas, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=48), "clave": CLAVE_2},
            ],
            ESTADO_VIVO_SQL,
            VUELOS_SQL,
            HUECOS_SQL,
        )

        ancla, reloj, paso = (int(parte) for parte in salidas[0].split("|"))
        self.assertEqual(ancla, _epoch(T0))
        self.assertEqual(reloj, _epoch(T0 + timedelta(hours=48)))
        self.assertEqual(paso, 48 * 12)

        # Solo se materializó la última ventana de 24 h: 48 franjas de vuelo.
        vuelos = registros(salidas[1])
        self.assertEqual(len(vuelos), 48)
        for vuelo in vuelos:
            self.assertGreaterEqual(
                int(vuelo["slot"]), _epoch(T0 + timedelta(hours=24)))

        self.assertEqual(
            salidas[2],
            f"ATRASO_MAYOR_A_24H|288|{_epoch(T0)}|{_epoch(T0 + timedelta(hours=24))}",
        )
        self.assertIs(respuestas[1]["idempotente"], False)

    def test_sin_atraso_no_marca_huecos(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=1), "clave": CLAVE_2},
            ],
            HUECOS_SQL,
            CONTEO_GENERADO_SQL,
        )
        self.assertEqual(salidas[0], "")
        self.assertEqual([int(parte) for parte in salidas[1].split("|")][0], 2)

    def test_el_reloj_vivo_nunca_retrocede(self):
        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=2), "clave": CLAVE_2},
                {"ahora": T0 + timedelta(hours=1), "clave": CLAVE_3},
            ],
            ESTADO_VIVO_SQL,
            CONTEO_GENERADO_SQL,
        )
        self.assertEqual(
            salidas[0],
            f"{_epoch(T0)}|{_epoch(T0 + timedelta(hours=2))}|24",
        )
        # Cuatro franjas de vuelo en dos horas, y el retroceso no añade ninguna.
        self.assertEqual([int(parte) for parte in salidas[1].split("|")][0], 4)


# -- Idempotencia, contadores y estado terminal ----------------------------


class PruebasIdempotencia(GeneradorBase):
    def test_repetir_la_clave_no_inserta_ni_recalcula(self):
        momentos = [
            {"ahora": T0, "clave": CLAVE_1},
            {"ahora": T0 + timedelta(minutes=30), "clave": CLAVE_2},
        ]
        respuestas, salidas = self.generar_varias(
            momentos + [momentos[1]], CONTEO_GENERADO_SQL
        )
        self.assertFalse(respuestas[1]["idempotente"])
        self.assertTrue(respuestas[2]["idempotente"])
        self.assertEqual(
            respuestas[2]["eventos_generados"], respuestas[1]["eventos_generados"]
        )
        self.assertEqual(
            respuestas[2]["alertas_generadas"], respuestas[1]["alertas_generadas"]
        )
        self.assertEqual(respuestas[2]["reloj_utc"], respuestas[1]["reloj_utc"])

    def test_misma_franja_con_otra_clave_no_inserta(self):
        respuestas, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(minutes=30), "clave": CLAVE_2},
                {"ahora": T0 + timedelta(minutes=30), "clave": CLAVE_3},
            ],
            CONTEO_GENERADO_SQL,
        )
        self.assertGreater(respuestas[1]["eventos_generados"], 0)
        self.assertEqual(respuestas[2]["eventos_generados"], 0)
        self.assertEqual(respuestas[2]["alertas_generadas"], 0)
        conteo = [int(parte) for parte in salidas[0].split("|")]
        self.assertEqual(conteo[2], respuestas[1]["eventos_generados"])

    def test_los_contadores_igualan_las_filas_insertadas(self):
        respuestas, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(minutes=30), "clave": CLAVE_2},
            ],
            CONTEO_GENERADO_SQL,
            RESPUESTA_GUARDADA_SQL,
        )
        conteo = [int(parte) for parte in salidas[0].split("|")]
        self.assertEqual(respuestas[1]["eventos_generados"], conteo[2])
        self.assertEqual(respuestas[1]["eventos_generados"], conteo[1] * 6)
        # El campo heredado se conserva en la respuesta, pero la generación ya
        # no inserta alertas: informa 0 filas reales.
        self.assertEqual(conteo[5], 0)
        self.assertEqual(respuestas[1]["alertas_generadas"], 0)

        guardado = json.loads(salidas[1])
        self.assertEqual(guardado["eventos_generados"], conteo[2])
        self.assertEqual(guardado["alertas_generadas"], 0)
        self.assertEqual(set(guardado), {
            "simulacion_id", "paso", "reloj_utc", "estado", "idempotente",
            "eventos_generados", "alertas_generadas", "proximo_paso_utc",
        })

    def test_el_reloj_terminal_no_detiene_la_generacion(self):
        respuestas, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1, "pasos": 100000},
                {"ahora": T0 + timedelta(minutes=30), "clave": CLAVE_2},
            ],
            CONTEO_GENERADO_SQL,
        )
        self.assertEqual(respuestas[0]["estado"], "TERMINAL")
        self.assertIsNone(respuestas[0]["proximo_paso_utc"])
        self.assertEqual(respuestas[1]["estado"], "TERMINAL")
        self.assertGreater(respuestas[1]["eventos_generados"], 0)
        self.assertEqual([int(parte) for parte in salidas[0].split("|")][0], 1)


# -- Semilla intacta (generación confirmada en una base propia) -------------


class PruebasSemillaIntacta(GeneradorBase):
    def test_no_toca_la_semilla_ni_la_verdad_de_la_semilla(self):
        antes = self.escalar(HUELLA_SEMILLA_SQL, base=BASE_LIBRE)

        _, salidas = self.generar_varias(
            [
                {"ahora": T0, "clave": CLAVE_1},
                {"ahora": T0 + timedelta(hours=6), "clave": CLAVE_2},
            ],
            CONTEO_GENERADO_SQL,
            FORMATO_SEMILLA_SQL,
            base=BASE_LIBRE,
            confirmar=True,
        )
        self.assertEqual(salidas[1], "200")
        self.assertEqual(self.escalar(HUELLA_SEMILLA_SQL, base=BASE_LIBRE), antes)

        # La verdad de la semilla —el canario, que ya existía con otro contenido—
        # no se pisa: el generador solo agrega la de sus propias maletas.
        self.assertEqual(
            self.escalar(
                "select verdad::text from interno.verdad_simulacion "
                "where equipaje_id = 'BAG-000001'",
                base=BASE_LIBRE,
            ),
            '{"canario": true}',
        )

        semilla = set(self.filas(
            "select vuelo_id from public.vuelo where origen_generacion = 'SEMILLA' "
            "union all select equipaje_id from public.equipaje "
            "where origen_generacion = 'SEMILLA'",
            base=BASE_LIBRE,
        ))
        generados = self.filas(
            "select vuelo_id from public.vuelo where origen_generacion = 'GENERADOR' "
            "union all select equipaje_id from public.equipaje "
            "where origen_generacion = 'GENERADOR'",
            base=BASE_LIBRE,
        )
        self.assertTrue(generados)
        self.assertEqual(semilla & set(generados), set())

        # Y la verdad de esas maletas nuevas está escrita, desde otra sesión.
        self.assertEqual(
            self.escalar(
                "select count(*) from public.equipaje e "
                "where e.origen_generacion = 'GENERADOR' "
                "and not exists (select 1 from interno.verdad_simulacion t "
                "where t.equipaje_id = e.equipaje_id)",
                base=BASE_LIBRE,
            ),
            "0",
        )


# -- Preservación del comportamiento previo --------------------------------


class PruebasPreservacion(GeneradorBase):
    def test_el_avance_commiteado_sigue_siendo_solo_reloj(self):
        _, salidas = self.generar_varias(
            [],
            "select (public.avanzar_simulacion(1, 'clave-de-reloj', 'MANUAL', "
            f"'{PRINCIPAL}'))::text;",
            CONTEO_GENERADO_SQL,
            claims=claims_operador(),
        )
        datos = json.loads(salidas[0])
        # 004 mantiene sus conteos de visibilidad (escaneos de la semilla en la
        # primera franja) y no genera ninguna fila nueva.
        self.assertGreater(datos["eventos_generados"], 0)
        self.assertEqual(
            [int(parte) for parte in salidas[1].split("|")], [0, 0, 0, 0, 0, 0]
        )
        self.assertEqual(
            self.escalar("select count(*) from public.generador_estado"), "0"
        )

    def test_el_formato_de_la_semilla_sigue_vigente(self):
        error, salidas = self.falla(
            "insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino, "
            "salida_programada_utc, salida_real_utc, llegada_programada_utc, "
            "llegada_real_utc, retraso_salida_min, retraso_llegada_min, "
            "cantidad_equipajes) values ('VUE-99999', '2026-12-01', 'SCL', 'LIM', "
            "'2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z', "
            "'2026-12-01T04:00:00Z', '2026-12-01T04:00:00Z', 0, 0, 10);",
            "select count(*) from public.vuelo where vuelo_id = 'VUE-99999';",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["0"])

    def test_una_fila_marcada_semilla_no_admite_el_formato_generado(self):
        error, salidas = self.falla(
            "insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino, "
            "salida_programada_utc, salida_real_utc, llegada_programada_utc, "
            "llegada_real_utc, retraso_salida_min, retraso_llegada_min, "
            "cantidad_equipajes, origen_generacion) values "
            "('VUE-92612010000', '2026-12-01', 'SCL', 'LIM', "
            "'2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z', "
            "'2026-12-01T04:00:00Z', '2026-12-01T04:00:00Z', 0, 0, 10, 'SEMILLA');",
            "select count(*) from public.vuelo where vuelo_id = 'VUE-92612010000';",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_CHECK)
        self.assertEqual(salidas, ["0"])


# -- Privilegios y cerrojo --------------------------------------------------


class PruebasPrivilegios(GeneradorBase):
    def test_api_app_ejecuta_con_contexto_de_operador(self):
        salidas = self.identidad_permite(
            "api_login", f"select ({llamada(clave=CLAVE_1)})::text;"
        )
        datos = json.loads(salidas[0])
        self.assertFalse(datos["idempotente"])
        self.assertEqual(datos["estado"], "EN_CURSO")

    def test_api_app_no_escribe_las_tablas(self):
        error, salidas = self.identidad_rechazada(
            "api_login",
            "insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id, "
            "nodo_id, aeropuerto, tipo_evento, fecha_hora_utc, tecnologia, "
            "resultado_lectura) values ('EVT-0000001', 'BAG-000001', 'VUE-0001', "
            "'SCL01', 'SCL', 'CHECKIN', '2026-12-01T00:00:00Z', 'QR', 'CONFIRMADO');",
        )
        self.assertEqual(sqlstate(error), "42501")
        self.assertEqual(salidas, [])

    def test_anon_y_authenticated_quedan_sin_privilegios(self):
        for rol in ("anon", "authenticated"):
            self.assertEqual(
                self.escalar(
                    "select has_function_privilege("
                    f"'{rol}', 'public.avanzar_simulacion_generador("
                    "integer, text, text, text, timestamptz, timestamptz)', 'EXECUTE')"
                ),
                "f",
                rol,
            )
            for tabla in ("generador_estado", "generador_ventana_omitida"):
                for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    self.assertEqual(
                        self.escalar(
                            f"select has_table_privilege('{rol}', "
                            f"'public.{tabla}', '{privilegio}')"
                        ),
                        "f",
                        f"{rol}:{tabla}:{privilegio}",
                    )

    def test_los_objetos_ajenos_conservan_sus_privilegios(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('anon', 'public.objeto_ajeno', 'SELECT')"
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select has_function_privilege('anon', 'public.funcion_ajena()', 'EXECUTE')"
            ),
            "t",
        )

    def test_solo_una_sesion_confiable_adelanta_el_reloj_real(self):
        error, salidas = self.identidad_rechazada(
            "api_login",
            f"select ({llamada(ahora=T0)})::text;",
            "select count(*) from public.generador_estado;",
        )
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertEqual(salidas, ["0"])

        salidas = self.identidad_permite(
            "cron_login",
            f"select ({llamada(ahora=T0, origen='CRON', alcance=None, clave=CLAVE_1)})::text;",
            f"select ({llamada(ahora=T0 + timedelta(hours=1), origen='CRON', alcance=None, clave=CLAVE_2)})::text;",
            despues=(
                "select count(*) from public.generador_estado;",
                "select count(*) from public.vuelo where origen_generacion = 'GENERADOR';",
                "select coalesce(string_agg(origen || ':' || alcance, ',' "
                "order by ejecucion_id), 'vacio') "
                "from public.simulacion_ejecucion;",
            ),
        )
        self.assertEqual(len(salidas), 5, salidas)
        datos = json.loads(salidas[1])
        self.assertGreater(datos["eventos_generados"], 0)
        self.assertEqual(salidas[2], "1")
        self.assertEqual(salidas[3], "2")
        self.assertEqual(salidas[4], "CRON:cron,CRON:cron")

    def test_el_cerrojo_serializa_las_llamadas(self):
        hilo = threading.Thread(
            target=self.pg.psql,
            args=(
                "begin; select pg_advisory_xact_lock(hashtext('latam.simulacion'), "
                f"hashtext('{SIM}')); select pg_sleep(3); rollback;",
            ),
        )
        hilo.start()
        time.sleep(0.8)
        try:
            sql = "\n".join([
                r"\set VERBOSITY verbose",
                r"\set ON_ERROR_STOP off",
                "begin;",
                "set local statement_timeout = '500ms';",
                bloque_claims(claims_operador()),
                f"select ({llamada(ahora=T0)})::text;",
                "rollback;",
            ])
            resultado = self.pg.psql(sql)
        finally:
            hilo.join()
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_CANCELADO)


# -- Verdad reconstruida: sondas de la foto del backfill ----------------------


BASE_RECONSTRUIDA = "latam_generador_reconstruida"


class PruebasVerdadReconstruida(GeneradorBase):
    """Sondas sobre bases que generaron con `015` y nunca aplicaron `018`.

    Cada caso construye su propia base desde cero —`001`–`004`, la semilla,
    `010`, `015` y operación real fabricada, **sin** `018`—, la muta a su manera
    y solo entonces aplica la migración. Son bases nuevas a propósito: el estado
    anterior a `018` no se puede recuperar después de aplicarlo y cada sonda
    necesita uno distinto.

    Fijan por escrito tres cosas que la revisión comprobó a mano: que el backfill
    no pisa una verdad previa, que una incidencia borrada se reconstruye como
    ausencia —límite del instrumento, no una virtud— y que la reconstrucción es
    una foto que no sigue a los hechos.
    """

    def nueva_base(self, sufijo: str, pasos: int = 3) -> str:
        """Crea y deja lista una base sin `018`, con operación ya fabricada."""
        base = f"{BASE_RECONSTRUIDA}_{sufijo}"
        self.pg.crear_base(base)
        _preparar_base(base, MIGRACIONES_GENERADOR[:-1])
        sentencias = ["begin;", bloque_claims(claims_operador())]
        for paso in range(pasos):
            momento = T0 + timedelta(minutes=30 * paso)
            sentencias.append(
                f"select ({llamada(ahora=momento, clave=f'reconstruida-{paso}')})::text;")
        sentencias.append("commit;")
        self.psql_ok("\n".join(sentencias), base=base)
        return base

    def aplicar(self, base: str) -> None:
        aplicadas = self.pg.aplicar_migraciones((MIGRACION_VERDAD.name,), base=base)
        resultado = aplicadas[MIGRACION_VERDAD.name]
        self.assertEqual(resultado.codigo, 0, resultado.error.strip())

    def test_el_backfill_no_pisa_una_verdad_previa_de_una_maleta_generador(self):
        base = self.nueva_base("previa")
        equipaje = self.escalar(
            "select min(equipaje_id) from public.equipaje "
            "where origen_generacion = 'GENERADOR'",
            base=base,
        )
        self.assertNotEqual(equipaje, "")
        self.psql_ok(
            "insert into interno.verdad_simulacion (equipaje_id, verdad) "
            f"values ('{equipaje}', '{{\"mio\": true}}'::jsonb);",
            base=base,
        )
        fila = (
            "select equipaje_id || '|' || verdad::text || '|' || generado_en::text "
            f"from interno.verdad_simulacion where equipaje_id = '{equipaje}'"
        )
        antes = self.escalar(fila, base=base)
        self.assertIn('{"mio": true}', antes)

        self.aplicar(base)

        self.assertEqual(self.escalar(fila, base=base), antes, "la fila previa no cambia")
        maletas, sin_verdad = (
            int(parte) for parte in self.escalar(COBERTURA_SQL, base=base).split("|")[:2]
        )
        self.assertGreater(maletas, 1)
        self.assertEqual(sin_verdad, 0, "y ninguna maleta queda sin verdad")

    def test_una_incidencia_borrada_se_reconstruye_como_ausencia(self):
        # Límite del instrumento: la reconstrucción lee los hechos que encuentra,
        # así que un borrado posterior se registra como si nunca hubiera existido.
        # Veinticuatro avances para que existan incidencias fabricadas.
        base = self.nueva_base("sin_incidencia", pasos=24)
        equipaje = self.escalar(
            "select min(equipaje_id) from public.incidencia "
            "where origen_generacion = 'GENERADOR'",
            base=base,
        )
        self.assertNotEqual(equipaje, "", "la base debe tener incidencias fabricadas")
        self.psql_ok(
            "delete from public.incidencia "
            f"where equipaje_id = '{equipaje}' and origen_generacion = 'GENERADOR';",
            base=base,
        )

        self.aplicar(base)

        self.assertEqual(
            self.escalar(
                "select verdad->>'fuente' || '|' || (verdad->'incidencia')::text "
                f"from interno.verdad_simulacion where equipaje_id = '{equipaje}'",
                base=base,
            ),
            "RECONSTRUCCION|null",
        )
        self.assertEqual(
            self.escalar(
                "select case when verdad->'incidencia' = 'null'::jsonb "
                "then 'SIN' else 'CON' end "
                f"from interno.verdad_simulacion where equipaje_id = '{equipaje}'",
                base=base,
            ),
            "SIN",
        )

    def test_la_reconstruccion_es_una_foto_y_no_sigue_a_los_hechos(self):
        base = self.nueva_base("foto")
        self.aplicar(base)
        antes = self.escalar(HUELLA_VERDAD_SQL, base=base)
        self.assertNotEqual(antes, "vacio")

        self.psql_ok(
            "update public.evento_escaneo "
            "set fecha_hora_utc = fecha_hora_utc + interval '2 hours' "
            "where evento_id = (select min(evento_id) from public.evento_escaneo "
            "where origen_generacion = 'GENERADOR');",
            base=base,
        )
        self.aplicar(base)

        self.assertEqual(self.escalar(HUELLA_VERDAD_SQL, base=base), antes)
        # Y la foto quedó desactualizada respecto de los hechos: la discrepancia
        # con `evento_escaneo` se ve, la etiqueta vieja no se corrige sola.
        self.assertNotEqual(self.escalar(VERDAD_DISCREPANCIAS_SQL, base=base), "")


if __name__ == "__main__":
    unittest.main()
