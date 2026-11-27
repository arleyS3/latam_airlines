#!/usr/bin/env python3
"""Pruebas de comportamiento del repositorio de estado de equipaje (T11 · S3).

Cubren la rebanada de repositorio de ``GET /api/v1/equipajes/{codigo}/estado``
sobre ``AGENT.md`` §5.1 y §8, con las migraciones **ya commiteadas**
``001_esquema.sql`` y ``002_rls.sql``:

- lecturas parametrizadas con ``psycopg`` bajo el rol ``api_app`` y sus
  políticas RLS: el camino de petición usa ``api_login``, un rol de login sin
  privilegios de súper usuario ni ``bypassrls`` que solo hereda ``api_app``;
  nunca ``service_role`` ni el propietario de las tablas;
- **una** transacción por petición, con el corte calculado en el servidor
  (``least(coalesce(corte_solicitado, now()), now())``) y fijado en la misma
  transacción con ``set_config('request.corte_utc', …, true)``;
- los claims se **reconstruyen** desde la identidad ya verificada: solo
  ``sub``, ``app_metadata.rol`` y ``app_metadata.aeropuerto``; nunca se acepta
  el JSON de la petición ni claims crudos, y se fijan con
  ``set_config('request.jwt.claims', …, true)`` (locales a la transacción, sin
  filtrarse a la siguiente);
- el detalle de incidencia se lee de ``public.incidencia_visible`` con el
  estado ya derivado al corte; la tabla privada no es legible por el API;
- los insumos se entregan a la proyección commiteada
  (``app.servicios.estado.proyectar_estado``), que sigue siendo la que decide
  el payload;
- invisible e inexistente son **indistinguibles**: misma excepción, mismo
  mensaje sin datos del rol y la misma secuencia de sentencias (ninguna sonda
  privilegiada de existencia);
- matriz de roles de §8 (pasajero propio, operador local, presentador sin
  incidencia) y corte histórico inclusivo, incluida la resolución de una
  incidencia histórica.

Ejecución (necesita ``psycopg``; no se instala nada)::

    api/datos/.venv/bin/python -m unittest discover -s api/pruebas/estado_db -v

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, las pruebas se omiten con
motivo explícito. El setup carga fixtures sintéticos; el repositorio nunca
escribe y la prueba no toca el árbol de trabajo.
"""

from __future__ import annotations

import json
import sys
import unittest
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.db.estado import (  # noqa: E402  (import tras fijar sys.path)
    MENSAJE_CONFIGURACION,
    SQL_GUARDA_PRIVILEGIO,
    ErrorConfiguracionRepositorio,
    ErrorConsulta,
    ErrorNoVisible,
    RepositorioEstado,
)
from pg_local import BASE as BASE_ESCENARIO  # noqa: E402  (mismo directorio)
from pg_local import LOGIN, PostgresLocal  # noqa: E402  (mismo directorio de pruebas)

# -- referencias del escenario sintético ------------------------------------

P1 = "11111111-1111-4111-8111-111111111111"
P2 = "22222222-2222-4222-8222-222222222222"
P3 = "33333333-3333-4333-8333-333333333333"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

VUELO = "VUE-0001"
PROPIO = "BAG-000040"
AJENO = "BAG-000041"
LOCAL_OPERADOR = "BAG-000042"

EV_CHECKIN_PROPIO = "EVT-0000001"
EV_CLASIFICACION_PROPIO = "EVT-0000002"
EV_FUTURO_PROPIO = "EVT-0000009"
EV_AJENO = "EVT-0000003"
EV_LOCAL_OPERADOR = "EVT-0000004"

INC_PROPIA = "INC-00001"
INC_LOCAL_OPERADOR = "INC-00002"

#: Base desechable para las identidades de despliegue inapropiadas: en ella la
#: propiedad de una relación base y la RLS se manipulan sin tocar el escenario
#: del camino normal.
BASE_DEFENSA = "latam_estado_defensa"
API_SUPER = "api_super"
API_BYPASS = "api_bypass"
API_SIN_ROL = "api_sin_rol"
API_OWNER = "api_owner"
API_NOINHERIT = "api_noinherit"

#: Identidades del vocabulario de §2. La forma es la de
#: ``app.seguridad.jwt.Identidad``; el repositorio la valida por estructura para
#: no importar PyJWT (dependencia exclusiva de la verificación del token).
@dataclass(frozen=True)
class Identidad:
    sub: str
    rol: str
    aeropuerto: str | None = None


@dataclass(frozen=True)
class IdentidadConExtras:
    """Identidad verificada con datos que **no** deben viajar a los claims."""

    sub: str
    rol: str
    aeropuerto: str | None
    user_metadata: dict
    token: str
    email: str
    pasajero_id: str


@dataclass(frozen=True)
class ObjetoSinAeropuerto:
    sub: str
    rol: str


PASAJERO_PROPIO = Identidad(P1, "pasajero", "SCL")
PASAJERO_AJENO = Identidad(P2, "pasajero", "SCL")
PASAJERO_LOCAL_OPERADOR = Identidad(P3, "pasajero", "SCL")
OPERADOR_SCL = Identidad(OPERADOR, "operador", "SCL")
OPERADOR_LIM = Identidad(OPERADOR, "operador", "LIM")
PRESENTADOR_SIN_AEROPUERTO = Identidad(PRESENTADOR, "presentador")


# -- utilidades de fechas y de comparación ----------------------------------


def _iso(momento: datetime) -> str:
    """ISO-8601 UTC con ``Z`` y segundos, como lo publica el contrato (§4.2)."""
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _instante(texto: str) -> datetime:
    return datetime.strptime(texto, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _literal(momento: datetime) -> str:
    """Literal ``timestamptz`` con microsegundos, para los fixtures del setup."""
    return momento.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _escaneo(evento_id, tipo_evento, nodo_id, aeropuerto, momento, tecnologia):
    return {
        "evento_id": evento_id,
        "tipo_evento": tipo_evento,
        "nodo_id": nodo_id,
        "aeropuerto": aeropuerto,
        "fecha_hora_utc": _iso(momento),
        "tecnologia": tecnologia,
    }


def _incidencia(incidencia_id, estado, momento):
    return {
        "incidencia_id": incidencia_id,
        "tipo_incidencia": "NO_ENTREGADO_EN_PLAZO",
        "estado_incidencia": estado,
        "fecha_reporte_utc": _iso(momento),
    }


# -- grabación de sentencias ------------------------------------------------


@dataclass(frozen=True)
class Registro:
    sql: str
    params: object
    transaccion: str


def _texto(query: object) -> str:
    if isinstance(query, bytes):
        return query.decode("utf-8", "replace")
    if isinstance(query, str):
        return query
    return str(getattr(query, "query", query))


class CursorGrabador(psycopg.Cursor):
    """Cursor que anota cada sentencia y el estado de transacción al ejecutarla."""

    def execute(self, query, params=None, **kwargs):  # noqa: D401 (proxy)
        try:
            return super().execute(query, params, **kwargs)
        finally:
            # Se anota **después** de ejecutar: así el estado observado es el de
            # la transacción que la sentencia dejó abierta (INTRANS), no el de
            # la conexión ociosa previa al BEGIN implícito.
            registro = getattr(self.connection, "registro", None)
            if registro is not None:
                registro.append(
                    Registro(
                        sql=_texto(query),
                        params=params,
                        transaccion=self.connection.info.transaction_status.name,
                    )
                )


class ConexionGrabada(psycopg.Connection):
    """Conexión ``psycopg`` que guarda su propio registro de sentencias."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.registro: list[Registro] = []


# -- escenario y fixtures ---------------------------------------------------

_pg: PostgresLocal | None = None
_error_arranque: str | None = None

AHORA: datetime = datetime.now(timezone.utc)
BASE: datetime = AHORA
T1: datetime = AHORA
T2: datetime = AHORA
T_REPORTE: datetime = AHORA
T_RESOLUCION: datetime = AHORA
CORTE_ANTES: datetime = AHORA
CORTE_T1: datetime = AHORA
CORTE_MEDIO: datetime = AHORA
CORTE_RESUELTO: datetime = AHORA


def _fixtures(ahora: datetime) -> str:
    """Escenario mínimo: tres equipajes, dos aeropuertos y dos incidencias."""

    def t(momento: datetime) -> str:
        return f"timestamptz '{_literal(momento)}'"

    base = ahora - timedelta(days=40)
    t1 = base
    t2 = base + timedelta(hours=1)
    reporte = base + timedelta(hours=2)
    resolucion = base + timedelta(hours=6)
    futuro = ahora + timedelta(hours=1)
    checkin = base - timedelta(hours=3)

    return f"""
insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino,
    salida_programada_utc, salida_real_utc, llegada_programada_utc,
    llegada_real_utc, retraso_salida_min, retraso_llegada_min,
    cantidad_equipajes)
values ('{VUELO}', {t(checkin)}::date, 'SCL', 'LIM', {t(checkin)},
        {t(checkin)}, {t(checkin + timedelta(hours=12))},
        {t(checkin + timedelta(hours=12))}, 0, 0, 3);

insert into public.equipaje (equipaje_id, vuelo_id, pasajero_id,
    fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje)
values ('{PROPIO}', '{VUELO}', '{P1}', {t(checkin)}, 120, 23.50, 'BODEGA'),
       ('{AJENO}', '{VUELO}', '{P2}', {t(checkin)}, 120, 12.00, 'CABINA'),
       ('{LOCAL_OPERADOR}', '{VUELO}', '{P3}', {t(checkin)}, 120, 18.00, 'BODEGA');

insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m)
values ('SCL01', 'SCL', 'Check-in', 0.00, 0.00),
       ('SCL02', 'SCL', 'Clasificación', 100.00, 0.00),
       ('SCL03', 'SCL', 'Faja', 200.00, 0.00),
       ('LIM01', 'LIM', 'Check-in', 0.00, 0.00),
       ('LIM02', 'LIM', 'Clasificación', 100.00, 0.00);

insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id, nodo_id,
    aeropuerto, tipo_evento, fecha_hora_utc, tecnologia, resultado_lectura)
values ('{EV_CHECKIN_PROPIO}', '{PROPIO}', '{VUELO}', 'SCL01', 'SCL',
        'CHECKIN', {t(t1)}, 'QR', 'CONFIRMADO'),
       ('{EV_CLASIFICACION_PROPIO}', '{PROPIO}', '{VUELO}', 'SCL02', 'SCL',
        'CLASIFICACION_ORIGEN', {t(t2)}, 'BLE', 'CONFIRMADO'),
       ('{EV_FUTURO_PROPIO}', '{PROPIO}', '{VUELO}', 'SCL03', 'SCL',
        'CARGA_CONFIRMADA', {t(futuro)}, 'QR', 'CONFIRMADO'),
       ('{EV_AJENO}', '{AJENO}', '{VUELO}', 'LIM01', 'LIM',
        'CHECKIN', {t(t1)}, 'QR', 'CONFIRMADO'),
       ('{EV_LOCAL_OPERADOR}', '{LOCAL_OPERADOR}', '{VUELO}', 'LIM02', 'LIM',
        'CHECKIN', {t(t1)}, 'QR', 'CONFIRMADO');

insert into public.incidencia (incidencia_id, equipaje_id, vuelo_id,
    fecha_reporte_utc, tipo_incidencia, ultimo_nodo_confirmado,
    estado_incidencia, fecha_resolucion_utc)
values ('{INC_PROPIA}', '{PROPIO}', '{VUELO}', {t(reporte)},
        'NO_ENTREGADO_EN_PLAZO', 'SCL01', 'RESUELTA', {t(resolucion)}),
       ('{INC_LOCAL_OPERADOR}', '{LOCAL_OPERADOR}', '{VUELO}', {t(reporte)},
        'NO_ENTREGADO_EN_PLAZO', 'SCL01', 'RESUELTA', {t(resolucion)});
"""


def _preparar(pg: PostgresLocal) -> None:
    global AHORA, BASE, T1, T2, T_REPORTE, T_RESOLUCION
    global CORTE_ANTES, CORTE_T1, CORTE_MEDIO, CORTE_RESUELTO

    for nombre, resultado in pg.aplicar_migraciones().items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló: {resultado.error.strip()}"
            )
    creado = pg.crear_rol_de_acceso()
    if creado.codigo != 0:
        raise RuntimeError(f"no se pudo crear el rol de acceso: {creado.error.strip()}")
    inapropiados = pg.psql(
        f"create role {API_SUPER} login superuser;\n"
        f"create role {API_BYPASS} login bypassrls in role api_app;\n"
        f"create role {API_SIN_ROL} login;\n"
        f"create role {API_OWNER} login in role api_app;\n"
        f"create role {API_NOINHERIT} login noinherit in role api_app;\n"
    )
    if inapropiados.codigo != 0:
        raise RuntimeError(
            "no se pudieron crear las identidades de prueba: "
            f"{inapropiados.error.strip()}"
        )

    AHORA = pg.ahora()
    BASE = AHORA - timedelta(days=40)
    T1 = BASE
    T2 = BASE + timedelta(hours=1)
    T_REPORTE = BASE + timedelta(hours=2)
    T_RESOLUCION = BASE + timedelta(hours=6)

    CORTE_ANTES = BASE - timedelta(hours=1)
    CORTE_T1 = T1
    CORTE_MEDIO = T_REPORTE
    CORTE_RESUELTO = T_RESOLUCION

    carga = pg.psql(_fixtures(AHORA))
    if carga.codigo != 0:
        raise RuntimeError(f"los fixtures no se cargaron: {carga.error.strip()}")


def _preparar_defensa(pg: PostgresLocal) -> None:
    """Base de defensa: migraciones del corte y una relación con dueño login.

    La propiedad se cambia solo en esta base desechable; el escenario del camino
    normal (``latam_estado``) conserva sus dueños de migración.
    """
    creada = pg.crear_base(BASE_DEFENSA)
    if creada.codigo != 0:
        raise RuntimeError(
            f"no se pudo crear la base de defensa: {creada.error.strip()}"
        )
    for nombre, resultado in pg.aplicar_migraciones(base=BASE_DEFENSA).items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló en la base de defensa: "
                f"{resultado.error.strip()}"
            )
    dueno = pg.psql(
        "alter table public.equipaje owner to api_owner;", base=BASE_DEFENSA
    )
    if dueno.codigo != 0:
        raise RuntimeError(
            f"no se pudo asignar el dueño de prueba: {dueno.error.strip()}"
        )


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
        _preparar_defensa(pg)
    except Exception as error:  # noqa: BLE001
        _error_arranque = str(error)
        pg.detener()
    else:
        _pg = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _pg is not None:
        _pg.detener()


class EstadoDbBase(unittest.TestCase):
    """Conexión del camino de petición (rol de acceso, no privilegiado)."""

    con: ConexionGrabada

    def setUp(self) -> None:
        if _error_arranque is not None:
            self.fail(_error_arranque)
        assert _pg is not None
        self.con = ConexionGrabada.connect(
            _pg.dsn(),
            autocommit=False,
            prepare_threshold=None,
            cursor_factory=CursorGrabador,
        )

    def tearDown(self) -> None:
        self.con.close()

    # -- repositorio ------------------------------------------------------
    def repositorio(self, contador: list[int] | None = None) -> RepositorioEstado:
        def abrir():
            if contador is not None:
                contador.append(1)
            return nullcontext(self.con)

        return RepositorioEstado(abrir)

    def repositorio_sin_conexion(self) -> RepositorioEstado:
        def abrir():  # pragma: no cover - solo se usa si algo falla
            raise AssertionError("el repositorio no debe abrir una conexión")

        return RepositorioEstado(abrir)

    def leer(self, codigo, identidad, corte=None):
        return self.repositorio().estado(codigo, identidad, corte)

    # -- lecturas de control como el rol de acceso ------------------------
    def escalar(self, sql: str):
        with self.con.cursor() as cur:
            cur.execute(sql)
            fila = cur.fetchone()
        self.con.commit()
        return fila[0]

    def sentencias(self) -> list[str]:
        return [registro.sql for registro in self.con.registro]


# -- 1. Camino feliz y contrato del payload --------------------------------


class PruebasEstadoAlCorte(EstadoDbBase):
    def test_devuelve_el_estado_del_titular_al_corte(self):
        estado = self.leer(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO)
        self.assertEqual(
            estado.como_dict(),
            {
                "equipaje_id": PROPIO,
                "vuelo_id": VUELO,
                "corte_utc": _iso(CORTE_MEDIO),
                "ultimo_escaneo": _escaneo(
                    EV_CLASIFICACION_PROPIO,
                    "CLASIFICACION_ORIGEN",
                    "SCL02",
                    "SCL",
                    T2,
                    "BLE",
                ),
                "historial": [
                    _escaneo(EV_CHECKIN_PROPIO, "CHECKIN", "SCL01", "SCL", T1, "QR"),
                    _escaneo(
                        EV_CLASIFICACION_PROPIO,
                        "CLASIFICACION_ORIGEN",
                        "SCL02",
                        "SCL",
                        T2,
                        "BLE",
                    ),
                ],
                "incidencia": _incidencia(INC_PROPIA, "EN_INVESTIGACION", T_REPORTE),
            },
        )

    def test_lee_incidencia_visible_y_no_la_tabla_privada(self):
        self.con.registro.clear()
        self.leer(PROPIO, PASAJERO_PROPIO, CORTE_RESUELTO)
        sentencias = self.sentencias()
        self.assertTrue(
            any("public.incidencia_visible" in sql for sql in sentencias),
            sentencias,
        )
        for sql in sentencias:
            self.assertNotIn("from public.incidencia ", sql + " ")

    def test_equipaje_inexistente_o_invisible_no_se_distingue(self):
        with self.assertRaises(ErrorNoVisible) as ajeno:
            self.leer(AJENO, PASAJERO_PROPIO, CORTE_MEDIO)
        with self.assertRaises(ErrorNoVisible) as inexistente:
            self.leer("BAG-999999", PASAJERO_PROPIO, CORTE_MEDIO)
        self.assertIs(type(ajeno.exception), type(inexistente.exception))
        self.assertEqual(
            str(ajeno.exception),
            f"{AJENO}: no existe o no es visible para esta identidad.",
        )
        self.assertEqual(
            str(inexistente.exception),
            "BAG-999999: no existe o no es visible para esta identidad.",
        )
        # El mensaje no revela rol, aeropuerto ni si la fila existía.
        for texto in (str(ajeno.exception), str(inexistente.exception)):
            self.assertNotIn("pasajero", texto)
            self.assertNotIn("SCL", texto)


# -- 2. Corte efectivo del servidor ----------------------------------------


class PruebasCorte(EstadoDbBase):
    def test_sin_corte_usa_el_reloj_del_servidor(self):
        antes = _pg.ahora() if _pg else AHORA
        estado = self.leer(PROPIO, PASAJERO_PROPIO)
        despues = _pg.ahora() if _pg else AHORA
        corte = _instante(estado.corte_utc)
        self.assertLessEqual(antes - timedelta(seconds=1), corte)
        self.assertLessEqual(corte, despues)
        # La actividad futura del escenario sigue fuera: el corte es now().
        self.assertEqual(
            [escaneo["evento_id"] for escaneo in estado.como_dict()["historial"]],
            [EV_CHECKIN_PROPIO, EV_CLASIFICACION_PROPIO],
        )
        # La incidencia histórica ya está resuelta al corte efectivo.
        self.assertEqual(estado.incidencia.estado_incidencia, "RESUELTA")

    def test_corte_futuro_se_recorta_al_reloj_del_servidor(self):
        pedido = AHORA + timedelta(days=365)
        antes = _pg.ahora() if _pg else AHORA
        estado = self.leer(PROPIO, PASAJERO_PROPIO, pedido)
        despues = _pg.ahora() if _pg else AHORA
        corte = _instante(estado.corte_utc)
        self.assertLessEqual(antes - timedelta(seconds=1), corte)
        self.assertLessEqual(corte, despues)
        self.assertNotEqual(estado.corte_utc, _iso(pedido))
        # Un corte del cliente no puede adelantar actividad futura: el evento de
        # AHORA sigue fuera del historial.
        self.assertEqual(
            [escaneo["evento_id"] for escaneo in estado.como_dict()["historial"]],
            [EV_CHECKIN_PROPIO, EV_CLASIFICACION_PROPIO],
        )

    def test_corte_historico_es_inclusivo_en_la_resolucion(self):
        casos = (
            (T_RESOLUCION - timedelta(seconds=1), "EN_INVESTIGACION"),
            (T_RESOLUCION, "RESUELTA"),
            (T_RESOLUCION + timedelta(seconds=1), "RESUELTA"),
        )
        for corte, esperado in casos:
            with self.subTest(corte=_iso(corte)):
                estado = self.leer(PROPIO, PASAJERO_PROPIO, corte)
                self.assertIsNotNone(estado.incidencia)
                self.assertEqual(estado.incidencia.estado_incidencia, esperado)
                self.assertEqual(estado.incidencia.fecha_reporte_utc, _iso(T_REPORTE))

    def test_reporte_de_incidencia_es_inclusivo_en_el_corte(self):
        antes = self.leer(PROPIO, PASAJERO_PROPIO, T_REPORTE - timedelta(seconds=1))
        self.assertIsNone(antes.incidencia)
        justo = self.leer(PROPIO, PASAJERO_PROPIO, T_REPORTE)
        self.assertIsNotNone(justo.incidencia)
        self.assertEqual(justo.incidencia.estado_incidencia, "EN_INVESTIGACION")

    def test_historial_al_corte_es_inclusivo(self):
        justo = self.leer(PROPIO, PASAJERO_PROPIO, T2)
        self.assertEqual(
            [escaneo.evento_id for escaneo in justo.historial],
            [EV_CHECKIN_PROPIO, EV_CLASIFICACION_PROPIO],
        )
        antes = self.leer(PROPIO, PASAJERO_PROPIO, T2 - timedelta(seconds=1))
        self.assertEqual(
            [escaneo.evento_id for escaneo in antes.historial], [EV_CHECKIN_PROPIO]
        )
        self.assertEqual(antes.ultimo_escaneo.evento_id, EV_CHECKIN_PROPIO)

    def test_sin_escaneos_al_corte_no_afirma_perdida(self):
        estado = self.leer(PROPIO, PASAJERO_PROPIO, CORTE_ANTES)
        datos = estado.como_dict()
        self.assertIsNone(datos["ultimo_escaneo"])
        self.assertEqual(datos["historial"], [])
        self.assertIsNone(datos["incidencia"])
        self.assertEqual(datos["corte_utc"], _iso(CORTE_ANTES))


# -- 3. Matriz de roles de §8 ----------------------------------------------


class PruebasRoles(EstadoDbBase):
    def test_pasajero_solo_ve_su_equipaje(self):
        self.assertEqual(
            self.leer(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO).equipaje_id, PROPIO
        )
        with self.assertRaises(ErrorNoVisible):
            self.leer(AJENO, PASAJERO_PROPIO, CORTE_MEDIO)

    def test_operador_solo_ve_su_aeropuerto(self):
        self.assertEqual(
            self.leer(PROPIO, OPERADOR_SCL, CORTE_MEDIO).equipaje_id, PROPIO
        )
        with self.assertRaises(ErrorNoVisible):
            self.leer(AJENO, OPERADOR_SCL, CORTE_MEDIO)
        self.assertEqual(
            self.leer(AJENO, OPERADOR_LIM, CORTE_MEDIO).equipaje_id, AJENO
        )
        with self.assertRaises(ErrorNoVisible):
            self.leer(PROPIO, OPERADOR_LIM, CORTE_MEDIO)

    def test_operador_ve_solo_incidencias_locales(self):
        estado = self.leer(LOCAL_OPERADOR, OPERADOR_LIM, CORTE_RESUELTO)
        self.assertEqual(estado.equipaje_id, LOCAL_OPERADOR)
        self.assertEqual(
            [escaneo.evento_id for escaneo in estado.historial], [EV_LOCAL_OPERADOR]
        )
        # El equipaje es visible por su escaneo en LIM, pero la incidencia cuyo
        # último nodo confirmado es SCL01 no es local para el operador de LIM.
        self.assertIsNone(estado.incidencia)

    def test_presentador_no_recibe_incidencia(self):
        estado = self.leer(PROPIO, PRESENTADOR_SIN_AEROPUERTO, CORTE_RESUELTO)
        self.assertIsNone(estado.incidencia)
        self.assertEqual(
            [escaneo.evento_id for escaneo in estado.historial],
            [EV_CHECKIN_PROPIO, EV_CLASIFICACION_PROPIO],
        )

    def test_presentador_lee_cualquier_aeropuerto(self):
        self.assertEqual(
            self.leer(AJENO, PRESENTADOR_SIN_AEROPUERTO, CORTE_MEDIO).equipaje_id,
            AJENO,
        )

    def test_pasajero_ve_su_incidencia_resuelta(self):
        estado = self.leer(LOCAL_OPERADOR, PASAJERO_LOCAL_OPERADOR, CORTE_RESUELTO)
        self.assertIsNotNone(estado.incidencia)
        self.assertEqual(estado.incidencia.incidencia_id, INC_LOCAL_OPERADOR)
        self.assertEqual(estado.incidencia.estado_incidencia, "RESUELTA")


# -- 4. Entradas: identidad verificada, corte y código ---------------------


class PruebasEntradas(EstadoDbBase):
    def test_claims_crudos_o_identidades_invalidas_se_rechazan_sin_conectar(self):
        casos = (
            ("claims crudos", {"sub": P1, "app_metadata": {"rol": "pasajero"}}),
            ("token", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.firma"),
            ("sin identidad", None),
            ("rol fuera del catálogo", Identidad(P1, "admin", "SCL")),
            ("aeropuerto fuera del catálogo", Identidad(OPERADOR, "operador", "EZE")),
            ("sub que no es uuid", Identidad("no-es-uuid", "pasajero", "SCL")),
            ("identidad incompleta", ObjetoSinAeropuerto(P1, "pasajero")),
        )
        for etiqueta, identidad in casos:
            with self.subTest(etiqueta):
                with self.assertRaises(ErrorConsulta):
                    self.repositorio_sin_conexion().estado(
                        PROPIO, identidad, CORTE_MEDIO
                    )

    def test_corte_naive_o_texto_se_rechaza_sin_conectar(self):
        for corte in (datetime(2026, 1, 1, 0, 0, 0), "2026-07-01T00:00:00Z"):
            with self.subTest(corte=corte):
                with self.assertRaises(ErrorConsulta):
                    self.repositorio_sin_conexion().estado(
                        PROPIO, PASAJERO_PROPIO, corte
                    )

    def test_codigo_fuera_de_formato_se_rechaza_sin_conectar(self):
        for codigo in ("BAG-1", "bag-000040", "BAG-000040 ", 40040, None):
            with self.subTest(codigo=codigo):
                with self.assertRaises(ErrorConsulta):
                    self.repositorio_sin_conexion().estado(
                        codigo, PASAJERO_PROPIO, CORTE_MEDIO
                    )

    def test_solo_se_reconstruyen_sub_rol_y_aeropuerto(self):
        identidad = IdentidadConExtras(
            sub=P1,
            rol="pasajero",
            aeropuerto="SCL",
            user_metadata={"rol": "presentador", "aeropuerto": "LIM"},
            token="Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.firma",
            email="pasajero@ejemplo.test",
            pasajero_id=P2,
        )
        self.con.registro.clear()
        self.leer(PROPIO, identidad, CORTE_MEDIO)
        claims = [
            registro
            for registro in self.con.registro
            if "request.jwt.claims" in registro.sql
        ]
        self.assertEqual(len(claims), 1)
        (carga,) = claims[0].params
        # set_config(..., true): el ajuste es local a la transacción (§8).
        self.assertTrue(claims[0].sql.strip().endswith(", true)"))
        self.assertEqual(
            json.loads(carga),
            {"sub": P1, "app_metadata": {"rol": "pasajero", "aeropuerto": "SCL"}},
        )

    def test_presentador_no_declara_aeropuerto_en_los_claims(self):
        self.con.registro.clear()
        self.leer(PROPIO, PRESENTADOR_SIN_AEROPUERTO, CORTE_MEDIO)
        claims = [
            json.loads(registro.params[0])
            for registro in self.con.registro
            if "request.jwt.claims" in registro.sql
        ]
        self.assertEqual(
            claims, [{"sub": PRESENTADOR, "app_metadata": {"rol": "presentador"}}]
        )


# -- 5. Transacción, aislamiento y privilegios ----------------------------


class PruebasTransaccion(EstadoDbBase):
    def test_una_conexion_y_una_transaccion_por_peticion(self):
        contador: list[int] = []
        self.con.registro.clear()
        estado = self.repositorio(contador).estado(
            PROPIO, PASAJERO_PROPIO, CORTE_MEDIO
        )
        self.assertEqual(len(contador), 1, "una sola conexión por petición")
        self.assertTrue(self.con.registro)
        for registro in self.con.registro:
            self.assertEqual(
                registro.transaccion,
                "INTRANS",
                f"la sentencia salió de la transacción: {registro.sql}",
            )
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")
        self.assertEqual(estado.equipaje_id, PROPIO)

    def test_claims_y_corte_se_reinician_entre_transacciones(self):
        self.leer(PROPIO, OPERADOR_SCL, CORTE_MEDIO)
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")
        # La siguiente transacción, sin claims, falla cerrada: sin identidad no
        # se ve ninguna fila y el corte tampoco persiste.
        with self.con.cursor() as cur:
            cur.execute(
                "select coalesce(current_setting('request.jwt.claims', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
            cur.execute(
                "select coalesce(current_setting('request.corte_utc', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
            cur.execute("select count(*) from public.equipaje")
            self.assertEqual(cur.fetchone()[0], 0)
        self.con.rollback()

    def test_una_peticion_negada_no_filtra_claims_a_la_siguiente(self):
        with self.assertRaises(ErrorNoVisible):
            self.leer(AJENO, PASAJERO_PROPIO, CORTE_MEDIO)
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")
        with self.con.cursor() as cur:
            cur.execute(
                "select coalesce(current_setting('request.jwt.claims', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
            cur.execute("select count(*) from public.equipaje")
            self.assertEqual(cur.fetchone()[0], 0)
        self.con.rollback()

    def test_dos_peticiones_seguidas_no_mezclan_identidades(self):
        self.assertEqual(self.leer(AJENO, PASAJERO_AJENO, CORTE_MEDIO).equipaje_id, AJENO)
        with self.assertRaises(ErrorNoVisible):
            self.leer(AJENO, PASAJERO_PROPIO, CORTE_MEDIO)
        self.assertEqual(self.leer(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO).equipaje_id, PROPIO)
        with self.assertRaises(ErrorNoVisible):
            self.leer(PROPIO, OPERADOR_LIM, CORTE_MEDIO)

    def test_la_peticion_no_escala_privilegios(self):
        self.con.registro.clear()
        self.leer(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO)
        # La guarda de privilegio nombra los roles que rechaza, no los adopta:
        # se excluye para revisar el resto de la petición.
        textos = " ".join(
            sentencia.lower()
            for sentencia in self.sentencias()
            if sentencia != SQL_GUARDA_PRIVILEGIO
        )
        for prohibido in (
            "set role",
            "reset role",
            "session authorization",
            "service_role",
            "superuser",
        ):
            self.assertNotIn(prohibido, textos)

    def test_la_guarda_de_privilegio_precede_al_contexto_y_a_la_lectura(self):
        self.con.registro.clear()
        self.leer(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO)
        sentencias = self.sentencias()
        self.assertEqual(sentencias[0], SQL_GUARDA_PRIVILEGIO)
        contextos = [
            indice for indice, sql in enumerate(sentencias) if "set_config(" in sql
        ]
        self.assertTrue(contextos, sentencias)
        self.assertGreater(min(contextos), 0)
        lecturas = [
            indice
            for indice, sql in enumerate(sentencias)
            if "from public.equipaje" in sql
        ]
        self.assertTrue(lecturas, sentencias)
        self.assertGreater(min(lecturas), max(contextos))

    def test_la_conexion_de_la_peticion_no_es_privilegiada(self):
        self.leer(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO)
        fila = self.escalar(
            "select current_user"
            " || '|' || current_setting('is_superuser')"
            " || '|' || (select rolsuper from pg_roles where rolname = current_user)::text"
            " || '|' || (select rolbypassrls from pg_roles where rolname = current_user)::text"
            " || '|' || pg_has_role(current_user, 'api_app', 'MEMBER')::text"
            " || '|' || (select count(*) from pg_roles"
            "            where rolname in ('service_role', 'pg_read_all_data')"
            "              and pg_has_role(current_user, oid, 'MEMBER'))::text"
        )
        usuario, superusuario, rolsuper, bypassrls, miembro_api, privilegiados = fila.split("|")
        self.assertEqual(usuario, "api_login")
        self.assertEqual(superusuario, "off")
        self.assertEqual(rolsuper, "false")
        self.assertEqual(bypassrls, "false")
        self.assertEqual(miembro_api, "true")
        self.assertEqual(privilegiados, "0")

    def test_el_api_no_lee_la_tabla_privada_ni_las_etiquetas(self):
        for sentencia in (
            "select incidencia_id, fecha_resolucion_utc from public.incidencia",
            "select * from interno.verdad_simulacion",
        ):
            with self.subTest(sentencia=sentencia):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with self.con.cursor() as cur:
                        cur.execute(sentencia)
                self.con.rollback()

    def test_la_peticion_no_escribe(self):
        sentencias_escritura = (
            "insert into public.evento_escaneo (evento_id) values ('EVT-9999999')",
            "update public.equipaje set vuelo_id = 'VUE-0001'",
            "delete from public.equipaje",
        )
        for sentencia in sentencias_escritura:
            with self.subTest(sentencia=sentencia):
                with self.assertRaises(
                    (
                        psycopg.errors.InsufficientPrivilege,
                        psycopg.errors.CheckViolation,
                    )
                ):
                    with self.con.cursor() as cur:
                        cur.execute(sentencia)
                self.con.rollback()


# -- 6. Sin sonda privilegiada de existencia -------------------------------


class PruebasFrontera(EstadoDbBase):
    def test_invisible_e_inexistente_ejecutan_las_mismas_sentencias(self):
        self.con.registro.clear()
        with self.assertRaises(ErrorNoVisible):
            self.leer(AJENO, PASAJERO_PROPIO, CORTE_MEDIO)
        invisibles = self.sentencias()
        self.con.registro.clear()
        with self.assertRaises(ErrorNoVisible):
            self.leer("BAG-999999", PASAJERO_PROPIO, CORTE_MEDIO)
        inexistentes = self.sentencias()
        self.assertEqual(invisibles, inexistentes)
        # Ninguna sentencia de dominio cuenta filas ni consulta la incidencia
        # privada: la ausencia de fila es la única respuesta, sin sonda de
        # existencia. La guarda de privilegio se excluye porque solo lee
        # catálogo del sistema y es idéntica en ambos casos.
        self.assertEqual(invisibles[0], SQL_GUARDA_PRIVILEGIO)
        for sentencia in invisibles[1:]:
            self.assertNotIn("count(", sentencia.lower())
            self.assertNotIn("from public.incidencia ", sentencia.lower() + " ")

    def test_operador_no_local_e_inexistente_ejecutan_las_mismas_sentencias(self):
        self.con.registro.clear()
        with self.assertRaises(ErrorNoVisible):
            self.leer(PROPIO, OPERADOR_LIM, CORTE_MEDIO)
        no_local = self.sentencias()
        self.con.registro.clear()
        with self.assertRaises(ErrorNoVisible):
            self.leer("BAG-000123", OPERADOR_LIM, CORTE_MEDIO)
        inexistente = self.sentencias()
        self.assertEqual(no_local, inexistente)


# -- 7. Guarda de privilegio de la conexión (rechazo defensivo) -------------


class PruebasGuardaDePrivilegio(unittest.TestCase):
    """La conexión del repositorio debe ser ``api_app`` sin admin ni bypass de RLS.

    Las identidades de despliegue inapropiadas se crean solo en la base
    desechable de este contenedor; ninguna petición lee datos de equipaje con
    ellas. El rechazo ocurre en la guarda, la primera sentencia de la
    transacción, antes del contexto de la petición y de cualquier SELECT de
    dominio.
    """

    def setUp(self) -> None:
        if _error_arranque is not None:
            self.fail(_error_arranque)

    # -- utilidades -------------------------------------------------------
    def conectar(
        self, usuario: str, base: str = BASE_ESCENARIO, **opciones
    ) -> ConexionGrabada:
        assert _pg is not None
        return ConexionGrabada.connect(
            _pg.dsn(usuario, base),
            autocommit=False,
            prepare_threshold=None,
            cursor_factory=CursorGrabador,
            **opciones,
        )

    def rechaza(self, con: ConexionGrabada) -> list[Registro]:
        """Una petición normal con una conexión inapropiada debe fallar cerrada."""
        con.registro.clear()
        repositorio = RepositorioEstado(lambda: nullcontext(con))
        with self.assertRaises(ErrorConfiguracionRepositorio) as capturado:
            repositorio.estado(PROPIO, PASAJERO_PROPIO, CORTE_MEDIO)
        error = capturado.exception
        # Error de configuración dedicado, distinto de la entrada inválida y de
        # «no visible», y saneado: ni rol, ni DSN, ni tabla, ni credencial.
        self.assertEqual(str(error), MENSAJE_CONFIGURACION)
        self.assertNotIsInstance(error, (ErrorConsulta, ErrorNoVisible))
        self.assertNotIsInstance(error, ValueError)
        self.assertNotIsInstance(error, LookupError)
        for filtrado in (
            LOGIN,
            API_SUPER,
            API_BYPASS,
            API_OWNER,
            API_SIN_ROL,
            API_NOINHERIT,
            "api_app",
            "public.",
            "host=",
            "dbname",
            "password",
        ):
            self.assertNotIn(filtrado, str(error))
        registro = list(con.registro)
        # Sin contexto de petición y sin lectura de dominio: solo la guarda.
        self.assertEqual(
            [asiento.sql for asiento in registro],
            [SQL_GUARDA_PRIVILEGIO],
            [asiento.sql for asiento in registro],
        )
        self.assertEqual(con.info.transaction_status.name, "IDLE")
        with con.cursor() as cur:
            cur.execute(
                "select coalesce(current_setting('request.jwt.claims', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
            cur.execute(
                "select coalesce(current_setting('request.corte_utc', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
        con.rollback()
        return registro

    def identidad_rechazada(
        self, usuario: str, base: str = BASE_ESCENARIO, **opciones
    ) -> None:
        con = self.conectar(usuario, base, **opciones)
        try:
            self.rechaza(con)
        finally:
            con.close()

    # -- casos ------------------------------------------------------------
    def test_superusuario_se_rechaza(self):
        self.identidad_rechazada(API_SUPER)

    def test_bypassrls_se_rechaza(self):
        self.identidad_rechazada(API_BYPASS)

    def test_rol_sin_api_app_se_rechaza(self):
        self.identidad_rechazada(API_SIN_ROL)

    def test_membresia_sin_herencia_se_rechaza(self):
        """``MEMBER`` no basta: sin ``INHERIT`` no se disfrutan los privilegios."""
        con = self.conectar(API_NOINHERIT)
        try:
            # La distinción exacta que motiva la guarda: es miembro, pero no
            # disfruta de los privilegios de api_app sin SET ROLE.
            with con.cursor() as cur:
                cur.execute(
                    "select pg_has_role(current_user, 'api_app', 'MEMBER')::text"
                    " || '|' || pg_has_role(current_user, 'api_app', 'USAGE')::text"
                )
                self.assertEqual(cur.fetchone()[0], "true|false")
            con.rollback()
            self.rechaza(con)
        finally:
            con.close()

    def test_row_security_apagado_se_rechaza(self):
        self.identidad_rechazada(LOGIN, options="-c row_security=off")

    def test_propietario_y_rls_desactivada_se_rechazan(self):
        # 1) Propietario de una relación base: omite RLS salvo FORCE.
        self.identidad_rechazada(API_OWNER, base=BASE_DEFENSA)
        # 2) RLS desactivada en una relación base que el repositorio lee. Se
        #    desactiva solo en la base de defensa, nunca en la del escenario.
        assert _pg is not None
        desactivada = _pg.psql(
            "alter table public.equipaje disable row level security;",
            base=BASE_DEFENSA,
        )
        self.assertEqual(desactivada.codigo, 0, desactivada.error.strip())
        self.identidad_rechazada(LOGIN, base=BASE_DEFENSA)

    def test_el_rol_de_acceso_sigue_leyendo(self):
        con = self.conectar(LOGIN)
        try:
            # El rol autorizado disfruta efectivamente de api_app (USAGE), no
            # solo de la membresía, y por eso la guarda lo deja pasar.
            with con.cursor() as cur:
                cur.execute(
                    "select pg_has_role(current_user, 'api_app', 'USAGE')::text"
                )
                self.assertEqual(cur.fetchone()[0], "true")
            con.rollback()
            estado = RepositorioEstado(lambda: nullcontext(con)).estado(
                PROPIO, PASAJERO_PROPIO, CORTE_MEDIO
            )
        finally:
            con.close()
        self.assertEqual(estado.equipaje_id, PROPIO)
        self.assertEqual(
            [escaneo.evento_id for escaneo in estado.historial],
            [EV_CHECKIN_PROPIO, EV_CLASIFICACION_PROPIO],
        )


if __name__ == "__main__":
    unittest.main()
