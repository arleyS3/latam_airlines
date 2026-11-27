#!/usr/bin/env python3
"""Pruebas de comportamiento del almacenamiento de consultas del Copiloto (T12 · S3·S5·S8).

Cubren la rebanada de **solo SQL** de ``POST /api/v1/copiloto/consultas``
(``AGENT.md`` §4.2, §5.2, §7.1, §8; ``odd/tasks/backend-equipaje.md`` ``S3``,
``S5`` y ``S8``) sobre las migraciones commiteadas ``001_esquema.sql``,
``002_rls.sql`` y ``003_alerta.sql`` y la nueva ``006_consultas.sql``:

- **forma histórica exacta**: ``public.consulta`` tiene las ocho columnas de
  ``consultas.csv`` (``consulta_id``, ``equipaje_id``, ``fecha_hora_utc``,
  ``tipo_consulta``, ``canal``, ``alerta_id``, ``estado_atencion``,
  ``requiere_humano``), en ese orden, con la nulabilidad observada;
- **dominio**: catálogos de §2 (``tipo_consulta``, ``canal``), coherencia mutua
  entre ``tipo_consulta`` y ``alerta_id``, FK de equipaje y de la alerta del
  **mismo** equipaje;
- **idempotencia de transacción**: alcance ``(principal verificado, recurso,
  clave)``, huella normalizada de la petición y **instantánea segura** de la
  respuesta, escrita en la misma transacción que la fila de ``consulta``;
  repetición devuelve la instantánea guardada, clave con otra huella es
  conflicto, y un fallo no deja la clave reclamada;
- **privacidad**: no hay columna ni instantánea que pueda guardar la pregunta
  cruda, el JWT, credenciales ni datos de contacto, y los mensajes de error no
  repiten el contenido enviado;
- **ACL de fallo cerrado**: sin privilegios para ``api_app`` sobre las tablas y
  la secuencia, sin ``SELECT`` histórico para roles de aplicación, RLS activa y
  sin políticas, y una sola función ejecutable por el API;
- **preservación**: ``003_alerta.sql`` y ``002_rls.sql`` conservan sus
  restricciones y privilegios, y ``006`` no depende de ``004`` ni de ``005``.

El camino de petición usa ``api_login``: un rol de login sin privilegios de
súper usuario ni ``bypassrls`` que solo hereda ``api_app`` (el rol del API, §8).
Nunca se usa la conexión del propietario para simular una petición: esa
conexión solo prepara el escenario y comprueba, después, lo escrito.

Ejecución (necesita ``psycopg``; no se instala nada)::

    api/datos/.venv/bin/python -m unittest discover -s api/pruebas/consultas_db -v

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, las pruebas se omiten con
motivo explícito. El escenario es **sintético**: no se carga ningún CSV.
"""

from __future__ import annotations

import json
import sys
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from pg_local import (  # noqa: E402  (mismo directorio)
    LOGIN,
    MIGRACION_CONSULTAS,
    MIGRACION_FUENTE_OPCIONAL,
    MIGRACIONES_PREVIAS,
    SIN_ROL,
    PostgresLocal,
)

# -- identidades del vocabulario de §2 --------------------------------------

PASAJERO = "11111111-1111-4111-8111-111111111111"
OTRO_PASAJERO = "22222222-2222-4222-8222-222222222222"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

#: Firma de la función de almacenamiento y de su validador de instantánea.
FIRMA_REGISTRAR = (
    "public.registrar_consulta(text, text, text, text, text, jsonb, text, "
    "timestamp with time zone)"
)
FIRMA_VALIDADOR = "public.consulta_snapshot_seguro(jsonb)"
FIRMA_TEXTO = "public.consulta_texto_seguro(jsonb, integer)"

#: Objetos que instala la migración de la unidad.
TABLAS = ("consulta", "consulta_idempotencia")
SECUENCIA = "public.consulta_numero_seq"
#: Privilegios de tabla que ningún rol de aplicación debe tener aquí.
PRIVILEGIOS_TABLA = ("select", "insert", "update", "delete", "truncate", "references")
#: Privilegios de secuencia que ningún rol de aplicación debe tener aquí.
PRIVILEGIOS_SECUENCIA = ("usage", "select", "update")

#: Cerrojo corto: la prueba de concurrencia no espera de más.
TIMEOUT_CERROJO = "300ms"


def clave_unica(semilla: str) -> str:
    """Clave de idempotencia canónica (UUID v4/v5) distinta por prueba.

    Cada prueba usa su propia clave para no depender del orden de ejecución
    sobre la misma base desechable.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"latam-consultas:{semilla}"))

# -- escenario sintético ----------------------------------------------------

VUELO = {
    "vuelo_id": "VUE-0001",
    "fecha_operacion": "2024-01-15",
    "origen": "SCL",
    "destino": "LIM",
    "salida_programada_utc": "2024-01-15T10:00:00+00:00",
    "salida_real_utc": "2024-01-15T10:05:00+00:00",
    "llegada_programada_utc": "2024-01-15T14:00:00+00:00",
    "llegada_real_utc": "2024-01-15T14:10:00+00:00",
    "retraso_salida_min": 5,
    "retraso_llegada_min": 10,
    "cantidad_equipajes": 2,
}

EQUIPAJES = (
    {
        "equipaje_id": "BAG-000001",
        "vuelo_id": "VUE-0001",
        "pasajero_id": PASAJERO,
        "fecha_checkin_utc": "2024-01-15T09:30:00+00:00",
        "anticipacion_checkin_min": 30,
        "peso_kg": 22.5,
        "tipo_equipaje": "BODEGA",
    },
    {
        "equipaje_id": "BAG-000002",
        "vuelo_id": "VUE-0001",
        "pasajero_id": OTRO_PASAJERO,
        "fecha_checkin_utc": "2024-01-15T09:40:00+00:00",
        "anticipacion_checkin_min": 20,
        "peso_kg": 18.0,
        "tipo_equipaje": "BODEGA",
    },
)

NODOS = (
    {"nodo_id": "SCL01", "aeropuerto": "SCL", "nombre_zona": "Check-in", "x_m": 0, "y_m": 0},
    {"nodo_id": "SCL06", "aeropuerto": "SCL", "nombre_zona": "Rampa", "x_m": 120, "y_m": 80},
)

CASO = {
    "caso_id": "CAS-0001",
    "equipaje_id": "BAG-000001",
    "vuelo_id": "VUE-0001",
    "fecha_alerta_utc": "2024-02-01T10:00:00+00:00",
    "aeropuerto": "SCL",
    "tipo_alerta": "CARGA_SIN_ESCANEO",
    "ultimo_nodo_confirmado": "SCL01",
    "nodo_objetivo": "SCL06",
    "estado_caso": "PENDIENTE_REVISION",
}

#: Segundo caso del mismo equipaje y con otra fecha: permite comprobar que la
#: alerta de otro caso no puede desincronizar los campos copiados.
CASO_SECUNDARIO = dict(CASO, caso_id="CAS-0002", fecha_alerta_utc="2024-02-03T10:00:00+00:00")

ALERTAS = (
    {
        "alerta_id": "ALT-00001",
        "caso_id": "CAS-0001",
        "equipaje_id": "BAG-000001",
        "vuelo_id": "VUE-0001",
        "fecha_alerta_utc": "2024-02-01T10:00:00+00:00",
        "aeropuerto": "SCL",
        "tipo_alerta": "CARGA_SIN_ESCANEO",
        "ultimo_nodo_confirmado": "SCL01",
        "nodo_objetivo": "SCL06",
        "prioridad": "ALTA",
        "estado_alerta": "PENDIENTE_REVISION",
        "origen_alerta": "REGLA_SIMULADA",
    },
)

#: Las ocho columnas de ``consultas.csv``, en su orden exacto.
COLUMNAS_CSV = (
    "consulta_id",
    "equipaje_id",
    "fecha_hora_utc",
    "tipo_consulta",
    "canal",
    "alerta_id",
    "estado_atencion",
    "requiere_humano",
)

#: Tres filas con la forma histórica del CSV (dos de estado y una de
#: seguimiento), sintéticas pero con los mismos valores de vocabulario.
CONSULTAS_HISTORICAS = (
    ("CON-00001", "BAG-000001", "2026-07-01T17:36:00+00:00",
     "CONSULTA_ESTADO", "APP", None, "PENDIENTE", False),
    ("CON-00002", "BAG-000002", "2026-07-01T17:50:00+00:00",
     "CONSULTA_ESTADO", "WEB", None, "PENDIENTE", False),
    ("CON-00003", "BAG-000001", "2026-07-02T09:00:00+00:00",
     "SEGUIMIENTO_ALERTA", "APP", "ALT-00001", "PENDIENTE", True),
)

#: Clave de idempotencia canónica de la prueba (UUID v4).
CLAVE = "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"
#: Otra clave canónica, para el caso de otro principal.
CLAVE_ALTERNATIVA = "7b2c4e10-5c93-4a71-bd02-ff8e6d1a39c4"
#: Huella sintética con forma de SHA-256 en hexadecimal minúscula.
HUELLA = "a" * 64
HUELLA_ALTERNATIVA = "b" * 64
#: Corte efectivo que fija el adaptador en la transacción y que la instantánea
#: declara. En el pasado respecto del reloj del servidor: `seguridad.corte_utc()`
#: nunca devuelve un instante futuro, así que el corte debe ser alcanzable.
CORTE = "2024-03-01T12:00:00Z"
#: Corte anterior al check-in de los equipajes: el mismo equipaje deja de ser
#: visible, así que la autorización debe denegarse.
CORTE_ANTERIOR = "2024-01-15T08:00:00Z"
#: Instante de registro de la consulta en línea (pasado; nunca futuro).
FECHA = datetime(2024, 3, 1, 12, 0, tzinfo=timezone.utc)
#: Marca única: no debe aparecer en ninguna fila guardada ni en un error.
MARCA_PREGUNTA = "MARCADOR-PREGUNTA-CRUDO-1234"


def instantanea(
    *,
    intencion: str = "MIXTA",
    modo: str = "ESTRUCTURADO",
    requiere_humano: bool = False,
    corte: str = CORTE,
) -> dict:
    """``datos`` de §5.2 **sin** ``consulta_id`` ni ``idempotente`` (los fija la función)."""
    return {
        "intencion": intencion,
        "corte_utc": corte,
        "requiere_humano": requiere_humano,
        "segmentos": [
            {
                "tipo": "ESTADO",
                "titulo": "Equipaje recibido",
                "mensaje": (
                    "Último registro confirmado de BAG-000001 en SCL01, "
                    "el 01/07/2026 17:16:00 UTC."
                ),
                "fuente": {
                    "tipo": "ESCANEO",
                    "id": "EVT-0000226",
                    "referencia": "CHECKIN · SCL01",
                    "url": None,
                },
            },
            {
                "tipo": "PROCEDIMIENTO",
                "titulo": "¿Qué significa un escaneo faltante?",
                "mensaje": (
                    "Falta una lectura confirmada en un punto en el que se "
                    "esperaba un registro."
                ),
                "fuente": {
                    "tipo": "DOCUMENTO",
                    "id": "DOC-002",
                    "referencia": "Base demostrativa v1.1 · escaneo",
                    "url": None,
                },
            },
        ],
        "modo": modo,
    }


# -- segmentos de §5.2 con y sin cita (009) --------------------------------

#: Fuente ``ESCANEO`` del último escaneo confirmado (§4.2: ``EVT-#######``).
FUENTE_ESCANEO = {
    "tipo": "ESCANEO",
    "id": "EVT-0000226",
    "referencia": "CHECKIN · SCL01",
    "url": None,
}
#: Fuente ``DOCUMENTO`` de la base de conocimiento (§4.2: ``DOC-###``).
FUENTE_DOCUMENTO = {
    "tipo": "DOCUMENTO",
    "id": "DOC-002",
    "referencia": "Base demostrativa v1.1 · escaneo",
    "url": "https://ejemplo.cl/base-conocimiento#DOC-002",
}
#: Título **exacto** del segmento sin lecturas al corte (§6.2).
TITULO_PENDIENTE = "Actualización pendiente"
#: Título de la guarda de canal de pasajeros (§6.2, cuaderno multiagente).
TITULO_PASAJEROS = "Consulta para pasajeros"


def segmento(tipo: str, titulo: str, mensaje: str, fuente) -> dict:
    """Un segmento con sus **cuatro** claves exactas de §5.2."""
    return {
        "tipo": tipo,
        "titulo": titulo,
        "mensaje": mensaje,
        "fuente": fuente,
    }


def segmento_pendiente(fuente=None) -> dict:
    """``ESTADO`` sin lecturas al corte: §6.2 lo publica **sin cita**."""
    return segmento(
        "ESTADO",
        TITULO_PENDIENTE,
        "Aún no hay una lectura confirmada de BAG-000001 al corte de la consulta.",
        fuente,
    )


def segmento_aclaracion(titulo: str = TITULO_PASAJEROS, fuente=None) -> dict:
    """``ACLARACION`` de las guardas de canal y de la respuesta sin cita (§6.2)."""
    return segmento(
        "ACLARACION",
        titulo,
        "Envía la pregunta con un solo identificador de demostración.",
        fuente,
    )


def segmento_cita(tipo: str = "PROCEDIMIENTO", fuente=None) -> dict:
    """Segmento con cita documental: ``PROCEDIMIENTO`` o ``ATENCION_HUMANA``."""
    return segmento(
        tipo,
        "¿Qué significa un escaneo faltante?",
        "Falta una lectura confirmada en un punto en el que se esperaba un registro.",
        dict(FUENTE_DOCUMENTO) if fuente is None else fuente,
    )


def instantanea_de(
    *segmentos: dict,
    intencion: str = "MIXTA",
    requiere_humano: bool = False,
    corte: str = CORTE,
) -> dict:
    """``datos`` de §5.2 (sin ``consulta_id``) con esos segmentos, en ese orden."""
    return {
        "intencion": intencion,
        "corte_utc": corte,
        "requiere_humano": requiere_humano,
        "segmentos": [dict(elemento) for elemento in segmentos],
        "modo": "ESTRUCTURADO",
    }


# -- ayudantes SQL ---------------------------------------------------------


def _literal(valor: object) -> str:
    if valor is None:
        return "null"
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (int, float)):
        return str(valor)
    return "'" + str(valor).replace("'", "''") + "'"


def _insertar(
    tabla: str,
    filas,
    columnas=None,
    conflicto: str | None = None,
) -> str:
    """Sentencia de carga para el propietario (migraciones e importador)."""
    if columnas is None:
        columnas = tuple(filas[0].keys())
        valores = [
            "(" + ", ".join(_literal(fila[columna]) for columna in columnas) + ")"
            for fila in filas
        ]
    else:
        valores = [
            "(" + ", ".join(_literal(valor) for valor in fila) + ")" for fila in filas
        ]
    sentencia = (
        f"insert into public.{tabla} ({', '.join(columnas)}) values\n"
        + ",\n".join(valores)
    )
    if conflicto is not None:
        sentencia += f"\non conflict {conflicto} do nothing"
    return sentencia + ";"


def _fixture() -> str:
    return "\n".join(
        [
            "begin;",
            _insertar("vuelo", (VUELO,)),
            _insertar("equipaje", EQUIPAJES),
            _insertar("nodo", NODOS),
            _insertar("caso_busqueda", (CASO, CASO_SECUNDARIO)),
            _insertar("alerta", ALERTAS),
            "commit;",
        ]
    )


# -- arranque del contenedor y del escenario --------------------------------

_pg: PostgresLocal | None = None
_error_arranque: str | None = None


def _preparar(pg: PostgresLocal) -> None:
    # 1. Base del piloto como en el repositorio: 001 → 003.
    for nombre, resultado in pg.aplicar_migraciones(MIGRACIONES_PREVIAS).items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló: {resultado.error.strip()}"
            )
    # 2. Escala de privilegios del proyecto (default ACL incluidos) y objetos
    #    ajenos al piloto, antes de crear los objetos de 006.
    for paso in (
        pg.simular_privilegios_por_defecto(),
        pg.crear_objetos_ajenos(),
        pg.crear_roles_de_acceso(),
    ):
        if paso.codigo != 0:
            raise RuntimeError(f"el escenario de privilegios falló: {paso.error.strip()}")
    # 3. Las migraciones de la unidad (006 y su reemplazo aditivo 009) y el
    #    escenario sintético.
    for nombre in (MIGRACION_CONSULTAS, MIGRACION_FUENTE_OPCIONAL):
        resultado = pg.aplicar_migraciones((nombre,))[nombre]
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló: {resultado.error.strip()}"
            )
    carga = pg.psql(_fixture())
    if carga.codigo != 0:
        raise RuntimeError(f"el escenario sintético no se cargó: {carga.error.strip()}")


def setUpModule() -> None:  # noqa: N802 (API de unittest)
    global _pg, _error_arranque
    pg = PostgresLocal()
    try:
        pg.iniciar()
    except unittest.SkipTest:
        raise
    except Exception as error:  # noqa: BLE001 (se reporta como fallo del módulo)
        _error_arranque = str(error)
        return
    try:
        _preparar(pg)
    except Exception as error:  # noqa: BLE001
        _error_arranque = str(error)
        pg.detener()
    else:
        _pg = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _pg is not None:
        _pg.detener()


SQL_REGISTRAR = """
select public.registrar_consulta(
    p_clave_idempotencia => %s,
    p_huella_sha256      => %s,
    p_equipaje_id        => %s,
    p_tipo_consulta      => %s,
    p_canal              => %s,
    p_respuesta          => %s,
    p_alerta_id          => %s,
    p_fecha_hora_utc     => %s
)
"""


class ConsultasDbBase(unittest.TestCase):
    """Conexión del camino de petición (rol de acceso, no privilegiado)."""

    con: psycopg.Connection

    def setUp(self) -> None:
        if _error_arranque is not None:
            self.fail(_error_arranque)
        self.con = self.abrir()

    def tearDown(self) -> None:
        self.con.close()

    # -- camino de petición ----------------------------------------------
    def abrir(self) -> psycopg.Connection:
        assert _pg is not None
        return psycopg.connect(_pg.dsn(), autocommit=False, prepare_threshold=None)

    def fijar_claims(
        self,
        con: psycopg.Connection,
        sub: str,
        rol: str,
        aeropuerto: str | None = None,
    ) -> None:
        """Claims de la transacción, como los fija el router (§8)."""
        app = {"rol": rol}
        if aeropuerto is not None:
            app["aeropuerto"] = aeropuerto
        claims = {"sub": sub, "app_metadata": app}
        with con.cursor() as cur:
            cur.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (json.dumps(claims),),
            )

    def fijar_limites(self, con: psycopg.Connection, valor: str) -> None:
        """Límites de la transacción: la sesión simultánea nunca espera de más."""
        with con.cursor() as cur:
            cur.execute("select set_config('lock_timeout', %s, true)", (valor,))
            cur.execute("select set_config('statement_timeout', %s, true)", (valor,))

    def fijar_corte(self, con: psycopg.Connection, corte: str) -> None:
        """Corte efectivo de la transacción: lo fija el adaptador, no la función."""
        with con.cursor() as cur:
            cur.execute("select set_config('request.corte_utc', %s, true)", (corte,))

    def registrar(
        self,
        con: psycopg.Connection,
        *,
        clave: str = CLAVE,
        huella: str = HUELLA,
        equipaje: str = "BAG-000001",
        tipo: str = "CONSULTA_ESTADO",
        canal: str = "APP",
        alerta: str | None = None,
        respuesta: dict | None = None,
        fecha: datetime | None = FECHA,
        corte: str | None = CORTE,
    ) -> dict:
        if corte is not None:
            self.fijar_corte(con, corte)
        with con.cursor() as cur:
            cur.execute(
                SQL_REGISTRAR,
                (
                    clave,
                    huella,
                    equipaje,
                    tipo,
                    canal,
                    Jsonb(
                        instantanea(corte=corte or CORTE)
                        if respuesta is None
                        else respuesta
                    ),
                    alerta,
                    fecha,
                ),
            )
            return cur.fetchone()[0]

    def registrar_como(
        self, sub: str, rol: str, *, aeropuerto: str | None = None, **kwargs
    ) -> dict:
        """Una transacción completa por petición."""
        self.fijar_claims(self.con, sub, rol, aeropuerto)
        datos = self.registrar(self.con, **kwargs)
        self.con.commit()
        return datos

    def falla(self, sqlstate: str, ejecutar) -> psycopg.Error:
        with self.assertRaises(psycopg.Error) as contexto:
            ejecutar()
        self.con.rollback()
        self.assertEqual(contexto.exception.sqlstate, sqlstate, contexto.exception)
        return contexto.exception

    def intentar_como(
        self,
        sub: str,
        rol: str,
        sqlstate: str,
        *,
        aeropuerto: str | None = None,
        **kwargs,
    ) -> psycopg.Error:
        self.fijar_claims(self.con, sub, rol, aeropuerto)
        return self.falla(sqlstate, lambda: self.registrar(self.con, **kwargs))

    # -- lecturas de control (propietario: migraciones e importador) ------
    def contar(self, tabla: str) -> int:
        return int(self.escalar(f"select count(*) from public.{tabla}"))

    def base(self) -> tuple[int, int]:
        """Filas persistidas: toda aserción de escritura se mide como delta."""
        return self.contar("consulta"), self.contar("consulta_idempotencia")

    def escalar(self, sql: str) -> str:
        assert _pg is not None
        return _pg.escalar(sql)

    def filas(self, sql: str) -> list[str]:
        assert _pg is not None
        return _pg.filas(sql)

    def privilegios_tabla(self, rol: str, tabla: str) -> dict[str, bool]:
        return {
            privilegio: self.escalar(
                f"select has_table_privilege('{rol}', 'public.{tabla}', "
                f"'{privilegio}')"
            )
            == "t"
            for privilegio in PRIVILEGIOS_TABLA
        }

    def privilegios_secuencia(self, rol: str) -> dict[str, bool]:
        return {
            privilegio: self.escalar(
                f"select has_sequence_privilege('{rol}', '{SECUENCIA}', "
                f"'{privilegio}')"
            )
            == "t"
            for privilegio in PRIVILEGIOS_SECUENCIA
        }


# -- 1. Forma histórica, dominio e importación -----------------------------


class PruebasFormaHistorica(ConsultasDbBase):
    def test_columnas_exactas_del_csv_en_su_orden(self):
        self.assertEqual(
            self.filas(
                """
                select column_name || '|' || data_type || '|' || is_nullable
                  from information_schema.columns
                 where table_schema = 'public' and table_name = 'consulta'
                 order by ordinal_position
                """
            ),
            [
                "consulta_id|text|NO",
                "equipaje_id|text|NO",
                "fecha_hora_utc|timestamp with time zone|NO",
                "tipo_consulta|text|NO",
                "canal|text|NO",
                "alerta_id|text|YES",
                "estado_atencion|text|NO",
                "requiere_humano|boolean|NO",
            ],
        )
        self.assertEqual(
            self.escalar(
                "select string_agg(a.attname, ',' order by a.attnum) "
                "from pg_attribute a "
                "where a.attrelid = 'public.consulta'::regclass and a.attnum > 0 "
                "and not a.attisdropped"
            ),
            ",".join(COLUMNAS_CSV),
        )

    def test_filas_historicas_del_csv_se_insertan_tal_cual(self):
        insertadas = _pg.psql(
            _insertar("consulta", CONSULTAS_HISTORICAS, COLUMNAS_CSV,
                      conflicto="(consulta_id)")
        )
        self.assertEqual(insertadas.codigo, 0, insertadas.error)
        self.assertEqual(
            self.filas(
                "select consulta_id || '|' || equipaje_id || '|' || "
                "to_char(fecha_hora_utc at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') || '|' || tipo_consulta || '|' || "
                "canal || '|' || coalesce(alerta_id, '-') || '|' || "
                "estado_atencion || '|' || requiere_humano::text "
                "from public.consulta "
                "where consulta_id in ('CON-00001', 'CON-00002', 'CON-00003') "
                "order by consulta_id"
            ),
            [
                "CON-00001|BAG-000001|2026-07-01T17:36:00Z|CONSULTA_ESTADO|APP|-|PENDIENTE|false",
                "CON-00002|BAG-000002|2026-07-01T17:50:00Z|CONSULTA_ESTADO|WEB|-|PENDIENTE|false",
                "CON-00003|BAG-000001|2026-07-02T09:00:00Z|SEGUIMIENTO_ALERTA|APP|ALT-00001|PENDIENTE|true",
            ],
        )

    def test_importacion_historica_no_duplica_filas(self):
        """§7.2: ``ON CONFLICT (pk) DO NOTHING`` deja ``filas_nuevas: 0``."""
        sentencia = _insertar("consulta", CONSULTAS_HISTORICAS, COLUMNAS_CSV,
                              conflicto="(consulta_id)")
        self.assertEqual(_pg.psql(sentencia).codigo, 0)
        antes = self.contar("consulta")
        segunda = _pg.psql(sentencia)
        self.assertEqual(segunda.codigo, 0, segunda.error)
        self.assertEqual(self.contar("consulta"), antes)

    def test_catalogos_y_coherencia_entre_tipo_y_alerta(self):
        def cargar(consulta_id, tipo, canal, alerta):
            return _pg.psql(
                _insertar(
                    "consulta",
                    ((consulta_id, "BAG-000001", "2026-07-01T18:00:00+00:00",
                      tipo, canal, alerta, "PENDIENTE", False),),
                    COLUMNAS_CSV,
                )
            )

        # Control: la fila válida entra.
        valida = cargar("CON-00020", "CONSULTA_ESTADO", "APP", None)
        self.assertEqual(valida.codigo, 0, valida.error)

        for consulta_id, tipo, canal, alerta in (
            ("CON-00021", "CONSULTA_ESTADO", "APP", "ALT-00001"),  # alerta sobrante
            ("CON-00022", "SEGUIMIENTO_ALERTA", "APP", None),  # seguimiento sin alerta
            ("CON-00023", "OTRA_CONSULTA", "APP", None),  # tipo fuera de catálogo
            ("CON-00024", "CONSULTA_ESTADO", "MOVIL", None),  # canal fuera de catálogo
        ):
            resultado = cargar(consulta_id, tipo, canal, alerta)
            self.assertEqual(resultado.codigo, 3, (tipo, canal, alerta))
            self.assertIn("23514", resultado.error)

    def test_alerta_debe_existir_y_ser_del_mismo_equipaje(self):
        for consulta_id, equipaje, alerta in (
            ("CON-00030", "BAG-000001", "ALT-00099"),  # alerta inexistente
            ("CON-00031", "BAG-000002", "ALT-00001"),  # alerta de otro equipaje
        ):
            resultado = _pg.psql(
                _insertar(
                    "consulta",
                    ((consulta_id, equipaje, "2026-07-02T09:00:00+00:00",
                      "SEGUIMIENTO_ALERTA", "APP", alerta, "PENDIENTE", True),),
                    COLUMNAS_CSV,
                )
            )
            self.assertEqual(resultado.codigo, 3, (equipaje, alerta))
            self.assertIn("23503", resultado.error)

    def test_equipaje_inexistente_se_rechaza(self):
        resultado = _pg.psql(
            _insertar(
                "consulta",
                (("CON-00032", "BAG-999999", "2026-07-01T18:00:00+00:00",
                  "CONSULTA_ESTADO", "APP", None, "PENDIENTE", False),),
                COLUMNAS_CSV,
            )
        )
        self.assertEqual(resultado.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23503", resultado.error)

    def test_identificador_formato_y_unicidad(self):
        malo = _pg.psql(
            _insertar(
                "consulta",
                (("CON-1", "BAG-000001", "2026-07-01T18:00:00+00:00",
                  "CONSULTA_ESTADO", "APP", None, "PENDIENTE", False),),
                COLUMNAS_CSV,
            )
        )
        self.assertEqual(malo.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23514", malo.error)

        fila = (("CON-00033", "BAG-000001", "2026-07-01T18:00:00+00:00",
                 "CONSULTA_ESTADO", "APP", None, "PENDIENTE", False),)
        self.assertEqual(_pg.psql(_insertar("consulta", fila, COLUMNAS_CSV)).codigo, 0)
        repetida = _pg.psql(_insertar("consulta", fila, COLUMNAS_CSV))
        self.assertEqual(repetida.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23505", repetida.error)

    def test_nulos_obligatorios_se_rechazan(self):
        for columna in ("requiere_humano", "estado_atencion", "fecha_hora_utc"):
            fila = dict(zip(COLUMNAS_CSV, CONSULTAS_HISTORICAS[0]))
            fila["consulta_id"] = "CON-00034"
            fila[columna] = None
            resultado = _pg.psql(_insertar("consulta", (fila,)))
            self.assertEqual(resultado.codigo, 3, columna)
            self.assertIn("23502", resultado.error)


# -- 2. ACL de fallo cerrado ----------------------------------------------


class PruebasAcl(ConsultasDbBase):
    def test_api_app_no_tiene_privilegios_sobre_tablas_ni_secuencia(self):
        for tabla in TABLAS:
            self.assertEqual(
                self.privilegios_tabla("api_app", tabla),
                {privilegio: False for privilegio in PRIVILEGIOS_TABLA},
                tabla,
            )
        self.assertEqual(
            self.privilegios_secuencia("api_app"),
            {privilegio: False for privilegio in PRIVILEGIOS_SECUENCIA},
        )

    def test_roles_del_proyecto_y_public_no_reciben_acceso(self):
        for rol in ("anon", "authenticated", SIN_ROL):
            for tabla in TABLAS:
                self.assertEqual(
                    self.privilegios_tabla(rol, tabla),
                    {privilegio: False for privilegio in PRIVILEGIOS_TABLA},
                    (rol, tabla),
                )
            self.assertEqual(
                self.privilegios_secuencia(rol),
                {privilegio: False for privilegio in PRIVILEGIOS_SECUENCIA},
                rol,
            )
            for firma in (FIRMA_REGISTRAR, FIRMA_VALIDADOR, FIRMA_TEXTO):
                self.assertEqual(
                    self.escalar(
                        f"select has_function_privilege('{rol}', '{firma}', "
                        "'execute')"
                    ),
                    "f",
                    (rol, firma),
                )
        # El importador y las migraciones conservan su acceso a la tabla
        # histórica (default ACL del proyecto); la migración no lo revoca.
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('service_role', 'public.consulta', "
                "'insert')"
            ),
            "t",
        )

    def test_solo_la_funcion_de_almacenamiento_es_ejecutable_por_el_api(self):
        self.assertEqual(
            self.escalar(
                f"select has_function_privilege('api_app', '{FIRMA_REGISTRAR}', "
                "'execute')"
            ),
            "t",
        )
        for firma in (FIRMA_VALIDADOR, FIRMA_TEXTO):
            self.assertEqual(
                self.escalar(
                    f"select has_function_privilege('api_app', '{firma}', "
                    "'execute')"
                ),
                "f",
                firma,
            )
        # El login de la prueba no es súper usuario ni salta RLS: su acceso es
        # solo el heredado de `api_app`.
        self.assertEqual(
            self.escalar(
                "select rolsuper::text || rolbypassrls::text from pg_roles "
                f"where rolname = '{LOGIN}'"
            ),
            "falsefalse",
        )

    def test_rls_activa_y_sin_politicas(self):
        for tabla in TABLAS:
            self.assertEqual(
                self.escalar(
                    "select relrowsecurity from pg_class "
                    f"where oid = 'public.{tabla}'::regclass"
                ),
                "t",
                tabla,
            )
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_policies where schemaname = 'public' "
                "and tablename in ('consulta', 'consulta_idempotencia')"
            ),
            "0",
        )

    def test_lectura_y_escritura_directas_fallan_cerradas(self):
        self.fijar_claims(self.con, PASAJERO, "pasajero")
        for sentencia in (
            "select count(*) from public.consulta",
            "select count(*) from public.consulta_idempotencia",
            "insert into public.consulta (consulta_id, equipaje_id, "
            "fecha_hora_utc, tipo_consulta, canal, estado_atencion, "
            "requiere_humano) values ('CON-00040', 'BAG-000001', now(), "
            "'CONSULTA_ESTADO', 'APP', 'PENDIENTE', false)",
            "select nextval('public.consulta_numero_seq')",
        ):
            self.falla("42501", lambda s=sentencia: self.con.execute(s))

    def test_objetos_ajenos_conservan_sus_privilegios(self):
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('anon', 'public.objeto_ajeno', 'select')"
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select has_sequence_privilege('anon', 'public.objeto_ajeno_seq', "
                "'usage')"
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select has_function_privilege('anon', 'public.funcion_ajena()', "
                "'execute')"
            ),
            "t",
        )


# -- 3. Registro e idempotencia de transacción ----------------------------


class PruebasRegistro(ConsultasDbBase):
    """Camino de petición: una transacción por consulta y alcance por principal."""

    def test_primer_registro_crea_consulta_y_reclamo(self):
        clave = clave_unica("primer-registro")
        datos = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        self.assertFalse(datos["idempotente"])
        self.assertRegex(datos["consulta_id"], r"^CON-\d{5}$")
        # Bloque reservado para las consultas en línea: no colisiona con los
        # 200 identificadores históricos de `consultas.csv`.
        self.assertGreaterEqual(int(datos["consulta_id"][4:]), 90001)

        consulta_id = datos["consulta_id"]
        self.assertEqual(
            self.escalar(
                "select equipaje_id || '|' || tipo_consulta || '|' || canal || '|' "
                "|| coalesce(alerta_id, '-') || '|' || estado_atencion || '|' || "
                "requiere_humano::text || '|' || "
                "to_char(fecha_hora_utc at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') from public.consulta "
                f"where consulta_id = '{consulta_id}'"
            ),
            "BAG-000001|CONSULTA_ESTADO|APP|-|PENDIENTE|false|2024-03-01T12:00:00Z",
        )
        self.assertEqual(
            self.escalar(
                "select principal_id::text || '|' || recurso || '|' || "
                "clave_idempotencia || '|' || huella_sha256 from "
                f"public.consulta_idempotencia where consulta_id = '{consulta_id}'"
            ),
            f"{PASAJERO}|copiloto.consultas|{clave}|{HUELLA}",
        )

        guardada = json.loads(
            self.escalar(
                "select respuesta::text from public.consulta_idempotencia "
                f"where consulta_id = '{consulta_id}'"
            )
        )
        self.assertEqual(guardada["consulta_id"], consulta_id)
        self.assertEqual(sorted(guardada), sorted(["consulta_id", *instantanea()]))
        self.assertEqual(
            {
                campo: valor
                for campo, valor in datos["datos"].items()
                if campo != "idempotente"
            },
            guardada,
        )
        # La respuesta publicada sí declara el indicador de §4.2.
        self.assertFalse(datos["datos"]["idempotente"])

    def test_repeticion_devuelve_la_instantanea_sin_escribir(self):
        clave = clave_unica("repeticion")
        primero = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        consultas, reclamos = self.base()

        segundo = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        self.assertTrue(segundo["idempotente"])
        self.assertTrue(segundo["datos"]["idempotente"])
        self.assertEqual(segundo["consulta_id"], primero["consulta_id"])
        self.assertEqual(
            {
                campo: valor
                for campo, valor in segundo["datos"].items()
                if campo != "idempotente"
            },
            {
                campo: valor
                for campo, valor in primero["datos"].items()
                if campo != "idempotente"
            },
        )
        self.assertEqual(self.base(), (consultas, reclamos))

    def test_misma_clave_con_otra_huella_es_conflicto(self):
        clave = clave_unica("conflicto")
        primero = self.registrar_como(PASAJERO, "pasajero", clave=clave)

        error = self.intentar_como(
            PASAJERO,
            "pasajero",
            "LAT01",
            clave=clave,
            huella=HUELLA_ALTERNATIVA,
            respuesta=instantanea(intencion="ESTADO"),
        )
        self.assertIn("conflicto", str(error).lower())
        # El registro original no cambia y la repetición válida sigue vigente.
        repetido = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        self.assertTrue(repetido["idempotente"])
        self.assertEqual(repetido["consulta_id"], primero["consulta_id"])
        self.assertEqual(
            self.escalar(
                "select count(*) from public.consulta_idempotencia "
                f"where clave_idempotencia = '{clave}'"
            ),
            "1",
        )

    def test_el_alcance_incluye_el_principal(self):
        clave = clave_unica("alcance-principal")
        propio = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        ajeno = self.registrar_como(
            OTRO_PASAJERO, "pasajero", clave=clave, equipaje="BAG-000002"
        )
        self.assertFalse(propio["idempotente"])
        self.assertFalse(ajeno["idempotente"])
        self.assertNotEqual(propio["consulta_id"], ajeno["consulta_id"])
        self.assertEqual(
            self.escalar(
                "select count(*) from public.consulta_idempotencia "
                f"where clave_idempotencia = '{clave}'"
            ),
            "2",
        )

    def test_el_recurso_del_alcance_es_fijo(self):
        datos = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("recurso-fijo")
        )
        self.assertEqual(
            self.escalar(
                "select recurso from public.consulta_idempotencia "
                f"where consulta_id = '{datos['consulta_id']}'"
            ),
            "copiloto.consultas",
        )
        resultado = _pg.psql(
            "insert into public.consulta_idempotencia (principal_id, recurso, "
            "clave_idempotencia, huella_sha256, consulta_id, respuesta) values "
            f"('{PASAJERO}', 'simulacion.avanzar', '{CLAVE_ALTERNATIVA}', "
            f"'{HUELLA}', '{datos['consulta_id']}', '{{}}'::jsonb);"
        )
        self.assertEqual(resultado.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23514", resultado.error)

    def test_clave_normalizada_a_uuid_canonico(self):
        clave = clave_unica("clave-normalizada")
        primero = self.registrar_como(
            PASAJERO, "pasajero", clave=f"  {clave.upper()}\t"
        )
        self.assertEqual(
            self.escalar(
                "select clave_idempotencia from public.consulta_idempotencia "
                f"where consulta_id = '{primero['consulta_id']}'"
            ),
            clave,
        )
        repetido = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        self.assertTrue(repetido["idempotente"])
        self.assertEqual(repetido["consulta_id"], primero["consulta_id"])

    def test_sin_claims_es_sin_autenticado(self):
        consultas, reclamos = self.base()
        self.falla("28000", lambda: self.registrar(self.con))
        self.falla(
            "28000", lambda: self.registrar(self.con, clave=clave_unica("sin-claims"))
        )
        self.assertEqual(self.base(), (consultas, reclamos))

    def test_presentador_y_roles_desconocidos_no_registran(self):
        self.intentar_como(
            PRESENTADOR, "presentador", "42501", clave=clave_unica("presentador")
        )
        # `seguridad.rol()` devuelve NULL fuera del catálogo de §2.
        self.intentar_como(
            PASAJERO, "administrador", "42501", clave=clave_unica("rol-desconocido")
        )
        self.assertEqual(
            self.escalar(
                "select count(*) from public.consulta_idempotencia "
                f"where clave_idempotencia in "
                f"('{clave_unica('presentador')}', '{clave_unica('rol-desconocido')}')"
            ),
            "0",
        )
        # El operador sí puede usar el Copiloto (§8).
        datos = self.registrar_como(
            OPERADOR, "operador", clave=clave_unica("operador"), aeropuerto="SCL"
        )
        self.assertFalse(datos["idempotente"])

    def test_instantanea_con_pregunta_o_credenciales_se_rechaza(self):
        for motivo, respuesta in {
            "clave pregunta": {**instantanea(), "pregunta": MARCA_PREGUNTA},
            "clave jwt": {**instantanea(), "jwt": "eyJhbGciOi"},  # noqa: S105
            "clave correo": {**instantanea(), "correo": "a@b.cl"},
            "clave anidada": {
                **instantanea(),
                "segmentos": [{"fuente": {"telefono": "+560000000"}}],
            },
            "contacto anidado": {
                **instantanea(),
                "segmentos": [
                    {"tipo": "ESTADO", "titulo": "x", "mensaje": "y",
                     "fuente": {"tipo": "ESCANEO", "id": "EVT-0000226",
                                "contacto": "+560000000"}}
                ],
            },
        }.items():
            error = self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"insegura-{motivo}"),
                respuesta=respuesta,
            )
            self.assertNotIn(MARCA_PREGUNTA, str(error), motivo)
            self.assertNotIn("+560000000", str(error), motivo)
            self.assertNotIn("a@b.cl", str(error), motivo)

    def test_instantanea_debe_ser_el_datos_del_contrato(self):
        sin_modo = instantanea()
        del sin_modo["modo"]
        for motivo, respuesta in (
            ("sin modo", sin_modo),
            ("con idempotente", {**instantanea(), "idempotente": False}),
            ("con consulta_id", {**instantanea(), "consulta_id": "CON-90001"}),
            ("intencion fuera de catalogo", instantanea(intencion="SALUDO")),
            ("modo fuera de catalogo", instantanea(modo="INVENTADO")),
            ("segmentos no es lista", {**instantanea(), "segmentos": {"a": 1}}),
            ("requiere_humano no booleano",
             {**instantanea(), "requiere_humano": "no"}),
            ("no es objeto", ["lista"]),
        ):
            self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"contrato-{motivo}"),
                respuesta=respuesta,
            )
            self.assertEqual(
                self.escalar(
                    "select count(*) from public.consulta_idempotencia "
                    f"where clave_idempotencia = '{clave_unica(f'contrato-{motivo}')}'"
                ),
                "0",
                motivo,
            )

    def test_clave_y_huella_invalidas(self):
        for motivo, clave, huella in (
            ("clave sin guiones", clave_unica("inv").replace("-", ""), HUELLA),
            ("clave vacia", "   ", HUELLA),
            ("huella corta", clave_unica("inv"), "abc"),
            ("huella en mayusculas", clave_unica("inv"), HUELLA.upper()),
            ("huella con espacios", clave_unica("inv"), f" {HUELLA}"),
        ):
            self.intentar_como(
                PASAJERO, "pasajero", "22023", clave=clave, huella=huella
            )

    def test_un_fallo_no_deja_la_clave_reclamada(self):
        clave = clave_unica("fallo-sin-reclamo")
        consultas, reclamos = self.base()
        self.intentar_como(
            OTRO_PASAJERO,
            "pasajero",
            "23503",
            clave=clave,
            equipaje="BAG-000002",
            tipo="SEGUIMIENTO_ALERTA",
            alerta="ALT-00001",  # alerta del equipaje de otro pasajero
        )
        self.assertEqual(self.base(), (consultas, reclamos))

        # La misma clave sigue libre y registra en el primer intento válido.
        valido = self.registrar_como(
            OTRO_PASAJERO, "pasajero", clave=clave, equipaje="BAG-000002"
        )
        self.assertFalse(valido["idempotente"])
        self.assertEqual(self.base(), (consultas + 1, reclamos + 1))

    def test_claims_son_de_la_transaccion(self):
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "42501",
            clave=clave_unica("claims-locales"),
            equipaje="BAG-999999",
        )
        # Tras el rollback no queda identidad: `set_config(…, true)` es local.
        self.falla("28000", lambda: self.registrar(self.con))

    def test_no_se_almacena_la_pregunta_cruda(self):
        datos = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("privacidad")
        )
        for tabla in TABLAS:
            self.assertEqual(
                self.escalar(
                    f"select count(*) from public.{tabla} where "
                    f"to_jsonb({tabla})::text like '%{MARCA_PREGUNTA}%'"
                ),
                "0",
                tabla,
            )
        # Ninguna columna del almacén puede recibir la pregunta ni un token.
        for tabla in TABLAS:
            columnas = self.filas(
                "select column_name from information_schema.columns "
                f"where table_schema = 'public' and table_name = '{tabla}'"
            )
            for prohibida in ("pregunta", "jwt", "token", "correo", "telefono"):
                self.assertNotIn(prohibida, columnas, (tabla, prohibida))
        self.assertFalse(datos["idempotente"])

    def test_dos_sesiones_con_la_misma_clave_se_serializan(self):
        """§4.2: la clave evita duplicados incluso si el cliente reintenta."""
        clave = clave_unica("concurrencia")
        otra = self.abrir()
        try:
            self.fijar_claims(self.con, PASAJERO, "pasajero")
            primero = self.registrar(self.con, clave=clave)

            # La sesión simultánea espera el reclamo sin confirmar y se rinde
            # por el límite de la sentencia: nunca escribe una segunda fila.
            self.fijar_claims(otra, PASAJERO, "pasajero")
            self.fijar_limites(otra, TIMEOUT_CERROJO)
            with self.assertRaises(psycopg.errors.QueryCanceled):
                self.registrar(otra, clave=clave)
            otra.rollback()

            self.con.commit()

            self.fijar_claims(otra, PASAJERO, "pasajero")
            self.fijar_limites(otra, TIMEOUT_CERROJO)
            segundo = self.registrar(otra, clave=clave)
            otra.commit()
        finally:
            otra.close()

        self.assertTrue(segundo["idempotente"])
        self.assertEqual(segundo["consulta_id"], primero["consulta_id"])
        for tabla, cuenta in (("consulta", "1"), ("consulta_idempotencia", "1")):
            self.assertEqual(
                self.escalar(
                    f"select count(*) from public.{tabla} where "
                    + (
                        f"consulta_id = '{primero['consulta_id']}'"
                        if tabla == "consulta"
                        else f"clave_idempotencia = '{clave}'"
                    )
                ),
                cuenta,
                tabla,
            )


    def test_la_instantanea_valida_la_forma_anidada(self):
        def con_segmento(**cambios):
            datos = instantanea()
            datos["segmentos"][0] = {**datos["segmentos"][0], **cambios}
            return datos

        def con_fuente(**cambios):
            datos = instantanea()
            datos["segmentos"][0]["fuente"] = {
                **datos["segmentos"][0]["fuente"],
                **cambios,
            }
            return datos

        casos = {
            "segmento sin fuente": con_segmento(fuente=None),
            "segmento con clave extra": con_segmento(extra="x"),
            "tipo de segmento fuera de catalogo": con_segmento(tipo="RESUMEN"),
            "titulo vacio": con_segmento(titulo="   "),
            "titulo no texto": con_segmento(titulo=7),
            "mensaje demasiado largo": con_segmento(mensaje="x" * 1201),
            "segmentos vacios": {**instantanea(), "segmentos": []},
            "demasiados segmentos": {
                **instantanea(),
                "segmentos": instantanea()["segmentos"] * 3,
            },
            "fuente sin referencia": con_fuente(referencia=None),
            "fuente tipo fuera de catalogo": con_fuente(tipo="PDF"),
            "escaneo con id de documento": con_fuente(id="DOC-002"),
            "documento con id de escaneo": con_fuente(tipo="DOCUMENTO"),
            "url con esquema no permitido": con_fuente(url="ftp://ejemplo.cl/doc"),
            "url demasiado larga": con_fuente(url="https://" + "a" * 500),
            "url no texto": con_fuente(url=7),
            "corte sin sufijo Z": {
                **instantanea(),
                "corte_utc": "2024-03-01T12:00:00+00:00",
            },
        }
        antes = self.base()
        for motivo, respuesta in casos.items():
            self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"forma-{motivo}"),
                respuesta=respuesta,
            )
        self.assertEqual(self.base(), antes, "ninguna carga inválida se reclama")


# -- 4. Autorización de fila y contrato del adaptador ---------------------


class PruebasAutorizacion(ConsultasDbBase):
    """§8: el Copiloto solo registra sobre un equipaje que el rol puede ver."""

    def test_pasajero_propio_y_operador_de_su_aeropuerto_registran(self):
        propio = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("auth-pasajero")
        )
        self.assertFalse(propio["idempotente"])
        local = self.registrar_como(
            OPERADOR,
            "operador",
            clave=clave_unica("auth-operador"),
            aeropuerto="SCL",
        )
        self.assertFalse(local["idempotente"])

    def test_equipaje_ajeno_inexistente_y_operador_ajeno_se_deniegan_igual(self):
        consultas, reclamos = self.base()
        negativas = set()
        for motivo, sub, rol, aeropuerto, equipaje in (
            ("ajeno", OTRO_PASAJERO, "pasajero", None, "BAG-000001"),
            ("inexistente", PASAJERO, "pasajero", None, "BAG-999999"),
            ("otro-aeropuerto", OPERADOR, "operador", "LIM", "BAG-000001"),
        ):
            error = self.intentar_como(
                sub,
                rol,
                "42501",
                aeropuerto=aeropuerto,
                clave=clave_unica(f"denegado-{motivo}"),
                equipaje=equipaje,
            )
            negativas.add((error.diag.sqlstate, error.diag.message_primary))
        # Una sola negativa: no se puede distinguir "no existe" de "no es tuyo".
        self.assertEqual(len(negativas), 1, negativas)
        self.assertEqual(self.base(), (consultas, reclamos))
        # La clave de la negativa quedó libre: el registro válido la reutiliza.
        valido = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("denegado-ajeno")
        )
        self.assertFalse(valido["idempotente"])

    def test_el_corte_efectivo_del_adaptador_manda(self):
        autorizado = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("corte-ok")
        )
        self.assertFalse(autorizado["idempotente"])

        # El mismo equipaje, con un corte anterior a su check-in, no es visible.
        consultas, reclamos = self.base()
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "42501",
            clave=clave_unica("corte-anterior"),
            corte=CORTE_ANTERIOR,
            respuesta=instantanea(corte=CORTE_ANTERIOR),
        )
        self.assertEqual(self.base(), (consultas, reclamos))

    def test_la_repeticion_tambien_pasa_por_la_autorizacion(self):
        clave = clave_unica("repeticion-autorizada")
        primero = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        consultas, reclamos = self.base()

        # Otro principal repite la clave sobre un equipaje que no puede ver: se
        # niega antes de leer el reclamo y no cambia ninguna fila.
        self.intentar_como(
            OTRO_PASAJERO, "pasajero", "42501", clave=clave, equipaje="BAG-000001"
        )
        self.assertEqual(self.base(), (consultas, reclamos))

        # El dueño sigue recibiendo su repetición sin escribir.
        repetido = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        self.assertTrue(repetido["idempotente"])
        self.assertEqual(repetido["consulta_id"], primero["consulta_id"])
        self.assertEqual(self.base(), (consultas, reclamos))


class PruebasContratoDelAdaptador(ConsultasDbBase):
    """El corte, el instante de registro y la secuencia son del adaptador."""

    def test_la_transaccion_tiene_que_fijar_el_corte(self):
        consultas, reclamos = self.base()
        self.fijar_claims(self.con, PASAJERO, "pasajero")
        self.falla("22023", lambda: self.registrar(self.con, corte=None))
        self.assertEqual(self.base(), (consultas, reclamos))

    def test_el_corte_de_la_instantanea_debe_ser_el_efectivo(self):
        antes = self.base()
        # El corte de la transacción se queda en CORTE; la instantánea declara
        # otro instante, anterior o futuro.
        for corte in (CORTE_ANTERIOR, "2099-01-01T00:00:00Z"):
            self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"corte-instantanea-{corte}"),
                respuesta=instantanea(corte=corte),
            )
        self.assertEqual(self.base(), antes)

    def test_un_corte_ilegible_se_rechaza(self):
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("corte-ilegible"),
            corte="no-es-fecha",
            respuesta=instantanea(),
        )

    def test_el_corte_admite_otra_forma_iso_del_mismo_instante(self):
        # `request.corte_utc` puede venir con offset; lo que se valida es el
        # instante y que `datos.corte_utc` lo publique en UTC con `Z`.
        datos = self.registrar_como(
            PASAJERO,
            "pasajero",
            clave=clave_unica("corte-offset"),
            corte="2024-03-01T12:00:00+00:00",
            respuesta=instantanea(corte=CORTE),
        )
        self.assertFalse(datos["idempotente"])

    def test_el_corte_no_puede_ser_futuro(self):
        futuro = "2999-01-01T00:00:00Z"
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("corte-futuro"),
            corte=futuro,
            respuesta=instantanea(corte=futuro),
        )

    def test_la_fecha_de_registro_usa_el_reloj_del_servidor(self):
        datos = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("fecha-servidor"), fecha=None
        )
        self.assertEqual(
            self.escalar(
                "select (fecha_hora_utc between now() - interval '1 minute' "
                "and now())::text from public.consulta "
                f"where consulta_id = '{datos['consulta_id']}'"
            ),
            "true",
        )

    def test_la_fecha_de_registro_futura_se_rechaza(self):
        antes = self.base()
        self.fijar_claims(self.con, PASAJERO, "pasajero")
        self.falla(
            "22023",
            lambda: self.registrar(
                self.con,
                clave=clave_unica("fecha-futura"),
                fecha=datetime(2999, 1, 1, tzinfo=timezone.utc),
            ),
        )
        self.assertEqual(self.base(), antes)

    def test_la_repeticion_y_el_conflicto_no_consumen_secuencia(self):
        clave = clave_unica("secuencia")
        primero = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        repetido = self.registrar_como(PASAJERO, "pasajero", clave=clave)
        self.assertTrue(repetido["idempotente"])
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "LAT01",
            clave=clave,
            huella=HUELLA_ALTERNATIVA,
        )
        # Una negativa de autorización tampoco reclama ni numera.
        self.intentar_como(
            OTRO_PASAJERO, "pasajero", "42501", clave=clave_unica("secuencia-denegada")
        )
        siguiente = self.registrar_como(
            PASAJERO, "pasajero", clave=clave_unica("secuencia-siguiente")
        )
        # Ni la repetición, ni el conflicto, ni la negativa pidieron número.
        self.assertEqual(
            int(siguiente["consulta_id"][4:]),
            int(primero["consulta_id"][4:]) + 1,
        )


# -- 5. Preservación de lo ya commiteado -----------------------------------


class PruebasPreservacion(ConsultasDbBase):
    def test_alerta_conserva_sus_restricciones(self):
        mismo_caso = _pg.psql(
            _insertar(
                "alerta",
                (dict(ALERTAS[0], alerta_id="ALT-00009"),),
                conflicto=None,
            )
        )
        self.assertEqual(mismo_caso.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23505", mismo_caso.error)

        # `CAS-0002` existe con otra fecha: una alerta que copie mal los campos
        # del caso no entra (la FK compuesta de 003 exige los ocho exactos).
        desincronizada = _pg.psql(
            _insertar(
                "alerta",
                (dict(ALERTAS[0], alerta_id="ALT-00010", caso_id="CAS-0002",
                      fecha_alerta_utc="2026-07-03T11:00:00+00:00"),),
            )
        )
        self.assertEqual(desincronizada.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23503", desincronizada.error)

        campo_copiado = _pg.psql(
            "update public.caso_busqueda set aeropuerto = 'LIM' "
            "where caso_id = 'CAS-0001';"
        )
        self.assertEqual(campo_copiado.codigo, 3)  # psql sale con 3 si el guion falla
        self.assertIn("23503", campo_copiado.error)

    def test_alerta_conserva_rls_y_privilegios_por_columna(self):
        self.assertEqual(
            self.escalar(
                "select relrowsecurity from pg_class "
                "where oid = 'public.alerta'::regclass"
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select has_column_privilege('api_app', 'public.alerta', "
                "'prioridad', 'select')"
            ),
            "t",
        )
        self.assertEqual(
            self.escalar(
                "select has_column_privilege('api_app', 'public.alerta', "
                "'origen_alerta', 'select')"
            ),
            "f",
        )
        self.assertEqual(
            self.escalar(
                "select has_table_privilege('api_app', 'public.alerta', 'insert')"
            ),
            "f",
        )

    def test_la_migracion_no_depende_de_simulacion_ni_de_riesgo(self):
        self.assertEqual(
            self.escalar(
                "select (to_regclass('public.simulacion') is null)::text || '|' || "
                "(to_regclass('public.puntaje_riesgo') is null)::text"
            ),
            "true|true",
        )
        # Los accesores de sesión de 002 siguen ahí: la función los usa.
        self.assertEqual(
            self.escalar(
                "select count(*) from pg_proc p join pg_namespace n "
                "on n.oid = p.pronamespace where n.nspname = 'seguridad' "
                "and p.proname in ('uid', 'rol', 'claims')"
            ),
            "3",
        )


# -- 6. Fuente opcional de los segmentos sin cita (009) --------------------


class PruebasFuenteOpcional(ConsultasDbBase):
    """``009``: ``fuente: null`` solo donde §6.2 publica la respuesta sin cita.

    El reemplazo aditivo del validador admite el nulo en el segmento
    ``ACLARACION`` (guardas de canal y respuesta sin cita) y en el ``ESTADO``
    con el título exacto «Actualización pendiente»; ``ESTADO`` con lectura,
    ``PROCEDIMIENTO`` y ``ATENCION_HUMANA`` conservan su fuente estructurada.
    """

    def tipo_de_fuente(self, consulta_id: str, indice: int = 0) -> str:
        """Tipo JSON de la fuente guardada: ``null`` cuando viaja sin cita."""
        return self.escalar(
            "select jsonb_typeof(respuesta -> 'segmentos' -> "
            f"{indice} -> 'fuente') from public.consulta_idempotencia "
            f"where consulta_id = '{consulta_id}'"
        )

    def registro(self, clave: str, respuesta: dict, **kwargs) -> dict:
        """Un registro autorizado: pasajero sobre su propio equipaje (§8)."""
        return self.registrar_como(
            PASAJERO, "pasajero", clave=clave, respuesta=respuesta, **kwargs
        )

    # -- válidos: las formas que el contrato publica sin cita ------------

    def test_el_segmento_aclaracion_sin_fuente_se_registra(self):
        datos = self.registro(
            clave_unica("sin-cita-aclaracion"),
            instantanea_de(
                segmento_aclaracion(),
                intencion="ACLARACION",
            ),
        )
        self.assertFalse(datos["idempotente"])
        # §5.2 y §4.4: `consulta_id` es obligatorio en la respuesta registrada.
        self.assertRegex(datos["consulta_id"], r"^CON-\d{5}$")
        self.assertEqual(self.tipo_de_fuente(datos["consulta_id"]), "null")
        # La instantánea devuelta ya trae los campos que fija la función.
        self.assertEqual(datos["datos"]["consulta_id"], datos["consulta_id"])
        self.assertFalse(datos["datos"]["idempotente"])
        self.assertEqual(
            self.escalar(
                "select respuesta ->> 'intencion' "
                "from public.consulta_idempotencia "
                f"where consulta_id = '{datos['consulta_id']}'"
            ),
            "ACLARACION",
        )

    def test_la_guarda_de_canal_sin_fuente_se_registra(self):
        datos = self.registro(
            clave_unica("sin-cita-guarda"),
            instantanea_de(
                segmento_aclaracion(titulo=TITULO_PASAJEROS),
                intencion="FUERA_DE_ALCANCE",
            ),
        )
        self.assertRegex(datos["consulta_id"], r"^CON-\d{5}$")
        self.assertEqual(self.tipo_de_fuente(datos["consulta_id"]), "null")

    def test_el_estado_pendiente_sin_fuente_se_registra(self):
        datos = self.registro(
            clave_unica("sin-cita-pendiente"),
            instantanea_de(segmento_pendiente(), intencion="ESTADO"),
        )
        self.assertRegex(datos["consulta_id"], r"^CON-\d{5}$")
        self.assertEqual(self.tipo_de_fuente(datos["consulta_id"]), "null")

    def test_la_respuesta_mixta_mezcla_segmento_sin_cita_y_cita(self):
        datos = self.registro(
            clave_unica("sin-cita-mixta"),
            instantanea_de(
                segmento_pendiente(),
                segmento_cita("PROCEDIMIENTO"),
                intencion="MIXTA",
            ),
        )
        self.assertRegex(datos["consulta_id"], r"^CON-\d{5}$")
        self.assertEqual(self.tipo_de_fuente(datos["consulta_id"], 0), "null")
        self.assertEqual(self.tipo_de_fuente(datos["consulta_id"], 1), "object")
        # El orden de los segmentos no cambia la forma admitida.
        invertida = self.registro(
            clave_unica("sin-cita-mixta-invertida"),
            instantanea_de(
                segmento_cita("PROCEDIMIENTO"),
                segmento_pendiente(),
                intencion="MIXTA",
            ),
        )
        self.assertRegex(invertida["consulta_id"], r"^CON-\d{5}$")
        self.assertEqual(self.tipo_de_fuente(invertida["consulta_id"], 1), "null")

    def test_la_atencion_humana_conserva_su_cita_y_deriva_a_persona(self):
        datos = self.registro(
            clave_unica("cita-atencion"),
            instantanea_de(
                segmento_cita("ATENCION_HUMANA"),
                intencion="PROCEDIMIENTO",
                requiere_humano=True,
            ),
        )
        self.assertRegex(datos["consulta_id"], r"^CON-\d{5}$")
        self.assertEqual(self.tipo_de_fuente(datos["consulta_id"]), "object")
        self.assertEqual(
            self.escalar(
                "select requiere_humano::text from public.consulta "
                f"where consulta_id = '{datos['consulta_id']}'"
            ),
            "true",
        )

    def test_la_repeticion_de_una_respuesta_sin_cita_no_escribe(self):
        clave = clave_unica("sin-cita-repeticion")
        respuesta = instantanea_de(segmento_aclaracion(), intencion="ACLARACION")
        primero = self.registro(clave, respuesta)
        consultas, reclamos = self.base()

        segundo = self.registro(clave, respuesta)
        self.assertTrue(segundo["idempotente"])
        self.assertEqual(segundo["consulta_id"], primero["consulta_id"])
        self.assertEqual(
            {
                campo: valor
                for campo, valor in segundo["datos"].items()
                if campo != "idempotente"
            },
            {
                campo: valor
                for campo, valor in primero["datos"].items()
                if campo != "idempotente"
            },
        )
        self.assertEqual(self.base(), (consultas, reclamos))
        # La repetición devuelve la fuente nula tal como se guardó.
        self.assertEqual(self.tipo_de_fuente(segundo["consulta_id"]), "null")

    # -- inválidos: la fuente estructurada sigue siendo obligatoria ------

    def test_los_demas_segmentos_no_admiten_fuente_nula(self):
        casos = {
            "estado con lectura": (
                "ESTADO",
                segmento(
                    "ESTADO",
                    "Equipaje recibido",
                    "Último registro confirmado de BAG-000001 en SCL01.",
                    None,
                ),
            ),
            "procedimiento": (
                "PROCEDIMIENTO",
                segmento_cita("PROCEDIMIENTO", fuente=None),
            ),
            "atencion humana": (
                "PROCEDIMIENTO",
                segmento_cita("ATENCION_HUMANA", fuente=None),
            ),
        }
        antes = self.base()
        for motivo, (intencion, seg) in casos.items():
            # El segmento llega sin cita: la fuente estructurada es obligatoria.
            self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"fuente-nula-{motivo}"),
                respuesta=instantanea_de(dict(seg, fuente=None), intencion=intencion),
            )
        self.assertEqual(self.base(), antes, "ninguna carga inválida se reclama")

    def test_el_titulo_pendiente_se_compara_exacto(self):
        antes = self.base()
        for variante in (
            "actualización pendiente",  # minúsculas
            "Actualización pendiente ",  # espacio de borde
            "Actualizacion pendiente",  # sin tilde
            "Actualización pendiente de lectura",
        ):
            self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"titulo-{variante.strip().replace(' ', '-')}"),
                respuesta=instantanea_de(
                    segmento("ESTADO", variante, "Sin lecturas al corte.", None),
                    intencion="ESTADO",
                ),
            )
        self.assertEqual(self.base(), antes)

    def test_la_fuente_ausente_no_es_lo_mismo_que_la_fuente_nula(self):
        sin_clave = segmento_aclaracion()
        del sin_clave["fuente"]
        antes = self.base()
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("fuente-ausente"),
            respuesta=instantanea_de(sin_clave, intencion="ACLARACION"),
        )
        # Una clave de más en el segmento sin cita tampoco se admite.
        con_extra = dict(segmento_aclaracion(), cita="DOC-002")
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("segmento-extra"),
            respuesta=instantanea_de(con_extra, intencion="ACLARACION"),
        )
        # Y una clave de más dentro de la fuente estructurada tampoco.
        fuente_extra = dict(FUENTE_DOCUMENTO, fragmento="texto")
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("fuente-extra"),
            respuesta=instantanea_de(
                segmento_cita("PROCEDIMIENTO", fuente=fuente_extra),
                intencion="PROCEDIMIENTO",
            ),
        )
        self.assertEqual(self.base(), antes)

    def test_el_segmento_sin_cita_con_fuente_malformada_sigue_rechazado(self):
        antes = self.base()
        for motivo, fuente in (
            ("tipo fuera de catalogo", dict(FUENTE_DOCUMENTO, tipo="PDF")),
            ("id de escaneo en documento", dict(FUENTE_DOCUMENTO, id="EVT-0000226")),
            ("referencia vacia", dict(FUENTE_DOCUMENTO, referencia="   ")),
            ("url con otro esquema", dict(FUENTE_DOCUMENTO, url="ftp://ejemplo.cl")),
            ("fuente texto", "DOC-002"),
        ):
            self.intentar_como(
                PASAJERO,
                "pasajero",
                "22023",
                clave=clave_unica(f"aclaracion-fuente-{motivo}"),
                respuesta=instantanea_de(
                    segmento_aclaracion(fuente=fuente), intencion="ACLARACION"
                ),
            )
        self.assertEqual(self.base(), antes)

    def test_la_cota_de_segmentos_y_el_catalogo_se_conservan(self):
        antes = self.base()
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("sin-cita-demasiados"),
            respuesta=instantanea_de(
                segmento_pendiente(),
                segmento_aclaracion(),
                segmento_cita("PROCEDIMIENTO"),
                segmento_cita("PROCEDIMIENTO"),
                segmento_cita("PROCEDIMIENTO"),
                intencion="MIXTA",
            ),
        )
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("sin-cita-sin-segmentos"),
            respuesta=instantanea_de(intencion="ACLARACION"),
        )
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("sin-cita-intencion"),
            respuesta=instantanea_de(
                segmento_aclaracion(), intencion="ATENCION_HUMANA"
            ),
        )
        self.assertEqual(self.base(), antes)

    def test_la_aclaracion_sin_cita_de_otro_principal_es_otra_fila(self):
        clave = clave_unica("sin-cita-alcance")
        respuesta = instantanea_de(segmento_pendiente(), intencion="ESTADO")
        propio = self.registro(clave, respuesta)
        ajeno = self.registrar_como(
            OTRO_PASAJERO,
            "pasajero",
            clave=clave,
            equipaje="BAG-000002",
            respuesta=respuesta,
        )
        self.assertNotEqual(propio["consulta_id"], ajeno["consulta_id"])
        self.assertEqual(self.tipo_de_fuente(ajeno["consulta_id"]), "null")

    # -- la migración es aditiva, repetible e independiente --------------

    def test_la_migracion_se_puede_repetir(self):
        assert _pg is not None
        repetida = _pg.aplicar_migraciones((MIGRACION_FUENTE_OPCIONAL,))[
            MIGRACION_FUENTE_OPCIONAL
        ]
        self.assertEqual(repetida.codigo, 0, repetida.error)
        # El validador sigue siendo puro, con el mismo `search_path` y sin
        # privilegios nuevos para los roles de aplicación.
        self.assertEqual(
            self.escalar(
                "select provolatile::text || '|' || coalesce(proconfig::text, '') "
                f"from pg_proc where oid = '{FIRMA_VALIDADOR}'::regprocedure"
            ),
            "i|{search_path=pg_catalog}",
        )
        self.assertEqual(
            self.escalar(
                f"select has_function_privilege('api_app', '{FIRMA_VALIDADOR}', "
                "'execute')::text"
            ),
            "false",
        )
        # Después de repetirla, la forma admitida no cambia: pending entra y un
        # ESTADO con lectura y sin fuente sigue siendo 22023.
        valido = self.registro(
            clave_unica("repetida-valida"),
            instantanea_de(segmento_pendiente(), intencion="ESTADO"),
        )
        self.assertRegex(valido["consulta_id"], r"^CON-\d{5}$")
        self.intentar_como(
            PASAJERO,
            "pasajero",
            "22023",
            clave=clave_unica("repetida-invalida"),
            respuesta=instantanea_de(
                segmento(
                    "ESTADO",
                    "Equipaje recibido",
                    "Último registro confirmado de BAG-000001 en SCL01.",
                    None,
                ),
                intencion="ESTADO",
            ),
        )

    def test_la_migracion_no_depende_de_004_005_007_ni_008(self):
        self.assertEqual(
            self.escalar(
                "select (to_regclass('public.simulacion') is null)::text || '|' || "
                "(to_regclass('public.puntaje_riesgo') is null)::text || '|' || "
                "(to_regclass('public.publicacion_puntaje_riesgo') is null)::text || '|' || "
                "(select count(*) = 0 from pg_proc where proname in "
                "('cron_identidad_confiable', 'activar_cron_simulacion'))::text"
            ),
            "true|true|true|true",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
