#!/usr/bin/env python3
"""Pruebas de comportamiento del repositorio de alertas de rampa (T07/T08 · S5·S7).

Cubren la rebanada de **solo lectura** de
``GET /api/v1/rampa/alertas`` y ``GET /api/v1/rampa/alertas/{id}`` sobre las
migraciones commiteadas ``001_esquema.sql``, ``002_rls.sql`` y
``003_alerta.sql`` (``AGENT.md`` §5.3, §5.4, §6.1, §8; ``S5``/``S7``):

- consultas **parametrizadas** con ``psycopg`` bajo el rol ``api_app``: el
  camino de petición usa ``api_login``, un rol de login sin privilegios de
  súper usuario ni ``bypassrls`` que solo hereda ``api_app``; nunca
  ``service_role`` ni el propietario de las tablas;
- la guarda de privilegio sigue el diseño commiteado de ``9d150fe``: verifica
  la identidad **efectiva** de la conexión y que RLS esté activa en las tres
  relaciones que se leen (``alerta``, ``nodo``, ``conexion``) antes de fijar
  los claims de la transacción; una conexión mal configurada falla cerrada;
- **una** transacción por petición, con ``set_config('request.jwt.claims', …,
  true)`` reconstruido solo desde la identidad verificada;
- listado keyset de §5.3: ``prioridad`` (ALTA primero), ``fecha_alerta_utc``
  descendente y ``alerta_id`` ascendente; ``limit + 1`` filas como máximo,
  columnas explícitas (nunca ``SELECT *``) y continuación con el cursor
  commiteado de ``8c1d571``; los empates de prioridad y fecha se resuelven por
  ``alerta_id`` sin duplicar ni saltar filas;
- detalle de §5.4 compuesto con la capa pura commiteada de ``ba05e77``: el
  repositorio entrega la alerta autorizada y el **grafo del aeropuerto de la
  alerta** (solo nodos y arcos disponibles de ese aeropuerto) y la composición
  publica ``ruta``/``riesgo``; ``presentador`` no recibe riesgo;
- lector de riesgo opcional (``T16``): en la base con ``005`` y ``007`` el
  operador recibe la variante ``disponible: true`` solo para la alerta sintética
  ``ALT-00091`` (marca igual a ``observado_en``) y la alerta histórica del mismo
  par sigue en la variante genérica; la función se invoca **una vez**, por
  parámetro y sin tocar ``puntaje_riesgo`` ni la evidencia, y no se invoca para
  ``presentador``, ``pasajero``, el listado ni una alerta invisible o
  inexistente. En la base sin ``007`` la ausencia se detecta por catálogo y el
  detalle sigue respondiendo con la variante genérica;
- forma publicada del riesgo: :func:`app.db.rampa.riesgo_desde_lectura` exige
  exactamente las seis claves de §5.4, números finitos, ``supera_umbral``
  inclusivo y coherente, modelo verificado y ``corte_utc`` en UTC con ``Z`` no
  posterior a la alerta; todo lo demás degrada y la causa no se publica;
- matriz de §8: ``operador`` confinado a su aeropuerto (un ``airport`` ajeno es
  ``SIN_PERMISO`` sin abrir conexión), ``presentador`` lee ambos, ``pasajero``
  se rechaza **sin** conectar ni sondear existencia;
- invisible e inexistente son **indistinguibles** en el detalle: misma
  excepción y misma secuencia de sentencias (sin sonda privilegiada); el
  aeropuerto ajeno no se puede distinguir de un ``alerta_id`` inexistente bajo
  RLS, así que se conserva el 404 indistinguible (tensión de contrato anotada);
- errores saneados (sin rol, DSN, tabla ni credencial) y transacciones que no
  dejan claims ni datos a medias.

Ejecución (necesita ``psycopg``; no se instala nada)::

    api/datos/.venv/bin/python -m unittest discover -s api/pruebas/rampa_db -v

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, las pruebas se omiten con
motivo explícito. El fixture es el histórico documentado de ``datasets/`` (§7.3:
30 alertas, 20 ``SCL`` y 10 ``LIM``) más empates sintéticos en una base aparte.
"""

from __future__ import annotations

import csv
import dataclasses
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

from app.db.rampa import (  # noqa: E402  (import tras fijar sys.path)
    MENSAJE_CONFIGURACION,
    SQL_GUARDA_PRIVILEGIO,
    DetalleAutorizado,
    ErrorConfiguracionRepositorio,
    ErrorConsulta,
    ErrorFueraDeAlcance,
    ErrorNoVisible,
    ErrorRolNoPermitido,
    RepositorioRampa,
    riesgo_desde_lectura,
)
from app.servicios.centinela import cargar_grafo  # noqa: E402
from app.servicios.paginacion_rampa import (  # noqa: E402
    ErrorPaginacion,
    clave_de_orden,
)
from app.servicios.rampa import (  # noqa: E402
    AVISO_DESTINO_DE_VERIFICACION,
    RIESGO_NO_DISPONIBLE_MOTIVO,
    AlertaAutorizada,
    componer_detalle,
)
from app.servicios.riesgo import (  # noqa: E402
    CAUSA_SIN_REGISTRO,
    CLAVES_RIESGO_DISPONIBLE,
    MODELO_ESPERADO,
    RiesgoDisponible,
    RiesgoNoDisponiblePorCausa,
)
from pg_local import (  # noqa: E402  (mismo directorio)
    ALERTA_OBSERVADA,
    ALERTA_RIESGO,
    BASE,
    BASE_DEFENSA,
    BASE_EMPATES,
    BASE_RIESGO,
    CASO_OBSERVADO,
    CORTE_PUNTAJE,
    LOGIN,
    MIGRACIONES_RIESGO,
    MODELO_RIESGO,
    PUNTAJE_RIESGO,
    UMBRAL_RIESGO,
    PostgresLocal,
)

RAIZ = Path(__file__).resolve().parents[3]
DIR_DATOS = RAIZ / "datasets"

# -- identidades del vocabulario de §2 --------------------------------------

PASAJERO = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"


@dataclass(frozen=True)
class Identidad:
    """La forma de ``app.seguridad.jwt.Identidad``, sin importar PyJWT."""

    sub: str
    rol: str
    aeropuerto: str | None = None


@dataclass(frozen=True)
class ObjetoSinAeropuerto:
    sub: str
    rol: str


PASAJERO_SCL = Identidad(PASAJERO, "pasajero", "SCL")
OPERADOR_SCL = Identidad(OPERADOR, "operador", "SCL")
OPERADOR_LIM = Identidad(OPERADOR, "operador", "LIM")
OPERADOR_SIN_AEROPUERTO = Identidad(OPERADOR, "operador")
PRESENTADOR_SIN_AEROPUERTO = Identidad(PRESENTADOR, "presentador")
PRESENTADOR_CON_AEROPUERTO = Identidad(PRESENTADOR, "presentador", "LIM")

#: Roles de despliegue inapropiados (solo en la base desechable de la prueba).
API_SUPER = "api_super"
API_BYPASS = "api_bypass"
API_SIN_ROL = "api_sin_rol"
API_OWNER = "api_owner"
API_NOINHERIT = "api_noinherit"

#: Relaciones que el repositorio lee (guarda de privilegio y RLS).
RELACIONES_LEIDAS = ("alerta", "nodo", "conexion")

#: Columnas que §5.3 publica y que, por tanto, el repositorio selecciona.
COLUMNAS_ALERTA = (
    "alerta_id",
    "equipaje_id",
    "vuelo_id",
    "fecha_alerta_utc",
    "aeropuerto",
    "tipo_alerta",
    "ultimo_nodo_confirmado",
    "nodo_objetivo",
    "prioridad",
    "estado_alerta",
)

# -- CSV reales, en solo lectura (fixture histórico documentado) ------------


def _leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


ALERTAS_COLUMNAS, ALERTAS = _leer_csv("agentes", "alertas.csv")
CASOS_COLUMNAS, CASOS = _leer_csv("busqueda", "casos_busqueda.csv")
EQUIPAJES_COLUMNAS, EQUIPAJES = _leer_csv("base", "equipajes.csv")
VUELOS_COLUMNAS, VUELOS = _leer_csv("base", "vuelos.csv")
NODOS_COLUMNAS, NODOS = _leer_csv("busqueda", "nodos.csv")
CONEXIONES_COLUMNAS, CONEXIONES = _leer_csv("busqueda", "conexiones.csv")

#: Los diez campos de §5.3 en el orden del contrato (subconjunto del CSV).
COLUMNAS_CSV_ALERTA = [columna for columna in ALERTAS_COLUMNAS if columna in COLUMNAS_ALERTA]

_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSEGUNDO = timedelta(microseconds=1)

#: Empates sintéticos: misma prioridad y fecha, distinto ``alerta_id``.
ALERTAS_EMPATE = ("ALT-00031", "ALT-00032", "ALT-00033")
FECHA_EMPATE = "2026-09-20T00:00:00+00:00"


def _instante(valor: str) -> datetime:
    return datetime.fromisoformat(valor.replace("Z", "+00:00"))


def _iso(momento: datetime) -> str:
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(_literal(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def _clave(fila: dict[str, str]) -> tuple[int, int, str]:
    """Clave total de §5.3 (ALTA primero, fecha descendente, id ascendente)."""
    return (
        0 if fila["prioridad"] == "ALTA" else 1,
        -((_instante(fila["fecha_alerta_utc"]) - _EPOCA) // _MICROSEGUNDO),
        fila["alerta_id"],
    )


def _orden_esperado(
    aeropuerto: str | None = None,
    prioridad: str | None = None,
    estado: str | None = None,
    filas: list[dict[str, str]] | None = None,
) -> list[str]:
    seleccion = [
        fila
        for fila in (ALERTAS if filas is None else filas)
        if (aeropuerto is None or fila["aeropuerto"] == aeropuerto)
        and (prioridad is None or fila["prioridad"] == prioridad)
        and (estado is None or fila["estado_alerta"] == estado)
    ]
    return [fila["alerta_id"] for fila in sorted(seleccion, key=_clave)]


def _casos_referidos() -> str:
    equipajes_ids = {fila["equipaje_id"] for fila in ALERTAS}
    vuelos_ids = {fila["vuelo_id"] for fila in ALERTAS}
    casos = [fila for fila in CASOS if fila["caso_id"] in {a["caso_id"] for a in ALERTAS}]
    equipajes = [fila for fila in EQUIPAJES if fila["equipaje_id"] in equipajes_ids]
    vuelos = [fila for fila in VUELOS if fila["vuelo_id"] in vuelos_ids]
    return "\n".join(
        [
            _insertar("vuelo", VUELOS_COLUMNAS, vuelos),
            _insertar("equipaje", EQUIPAJES_COLUMNAS, equipajes),
            _insertar("nodo", NODOS_COLUMNAS, NODOS),
            _insertar("conexion", CONEXIONES_COLUMNAS, CONEXIONES),
            _insertar("caso_busqueda", CASOS_COLUMNAS, casos),
            _insertar("alerta", ALERTAS_COLUMNAS, ALERTAS),
        ]
    )


def _fixtures_riesgo() -> tuple[str, str, str]:
    """Escenario sintético del lector de riesgo, en **tres** transacciones.

    1. el lote offline inserta el puntaje (la base fija ``disponible_desde``);
    2. el publicador confiable observa la fila ya confirmada en una sesión
       distinta (``publicacion_puntaje_riesgo``);
    3. se crea el caso y la alerta sintéticos con ``fecha_alerta_utc`` igual a
       ``observado_en`` (comparación inclusiva de ``007``).

    El par ``(equipaje_id, vuelo_id)`` es el de ``ALERTA_RIESGO``, que también
    queda en la base como alerta **histórica** (anterior a la observación).
    """

    base = next(fila for fila in ALERTAS if fila["alerta_id"] == ALERTA_RIESGO)
    par = f"{_literal(base['equipaje_id'])}, {_literal(base['vuelo_id'])}"
    puntaje = (
        "insert into public.puntaje_riesgo (equipaje_id, vuelo_id, puntaje, "
        "umbral, modelo, version_modelo, procedencia, particion, corte_utc) "
        f"values ({par}, {PUNTAJE_RIESGO}, {UMBRAL_RIESGO}, "
        f"{_literal(MODELO_RIESGO)}, 'v1.0.0', 'LOTE_OFFLINE', 'prueba', "
        f"{_literal(CORTE_PUNTAJE)});"
    )
    evidencia = (
        "insert into public.publicacion_puntaje_riesgo (equipaje_id, vuelo_id) "
        f"values ({par});"
    )
    caso = next(fila for fila in CASOS if fila["caso_id"] == base["caso_id"])
    fecha = (
        "(select pb.observado_en from public.publicacion_puntaje_riesgo pb "
        f"where pb.equipaje_id = {_literal(base['equipaje_id'])} "
        f"and pb.vuelo_id = {_literal(base['vuelo_id'])})"
    )
    alerta = "\n".join(
        [
            "begin;",
            _insertar_con_fecha(
                "caso_busqueda",
                CASOS_COLUMNAS,
                dict(caso, caso_id=CASO_OBSERVADO),
                fecha,
            ),
            _insertar_con_fecha(
                "alerta",
                ALERTAS_COLUMNAS,
                dict(base, alerta_id=ALERTA_OBSERVADA, caso_id=CASO_OBSERVADO),
                fecha,
            ),
            "commit;",
        ]
    )
    return puntaje, evidencia, alerta


def _insertar_con_fecha(
    tabla: str, columnas: list[str], fila: dict[str, str], fecha: str
) -> str:
    """``INSERT`` de una fila del CSV con ``fecha_alerta_utc`` como expresión."""

    valores = (
        "("
        + ", ".join(
            fecha if columna == "fecha_alerta_utc" else _literal(fila[columna])
            for columna in columnas
        )
        + ")"
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values {valores};"


def _carga_desde_csv() -> str:
    """Carga el fixture histórico documentado de ``datasets/`` (§7.3)."""
    return "\n".join(["begin;", _casos_referidos(), "commit;"])


def _fixtures_empate() -> str:
    """Tres alertas sintéticas con la misma prioridad y la misma fecha.

    Reutilizan un caso real (equipaje, vuelo y nodos de ``LIM``) cambiando
    ``caso_id`` y ``alerta_id``: la clave entrante de ``003_alerta.sql`` incluye
    ``caso_id``, así que tres casos pueden compartir los siete campos copiados.
    """
    base = next(fila for fila in ALERTAS if fila["alerta_id"] == "ALT-00011")
    caso_base = next(fila for fila in CASOS if fila["caso_id"] == base["caso_id"])
    casos: list[dict[str, str]] = []
    alertas: list[dict[str, str]] = []
    for sufijo, alerta_id in enumerate(ALERTAS_EMPATE, start=31):
        caso_id = f"CAS-00{sufijo}"
        casos.append(dict(caso_base, caso_id=caso_id, fecha_alerta_utc=FECHA_EMPATE))
        alertas.append(
            dict(
                base,
                alerta_id=alerta_id,
                caso_id=caso_id,
                fecha_alerta_utc=FECHA_EMPATE,
            )
        )
    return "\n".join(
        [
            "begin;",
            _insertar("caso_busqueda", CASOS_COLUMNAS, casos),
            _insertar("alerta", ALERTAS_COLUMNAS, alertas),
            "commit;",
        ]
    )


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
            # Se anota **después** de ejecutar: el estado observado es el de la
            # transacción que la sentencia dejó abierta (INTRANS).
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


# -- arranque del contenedor y del escenario --------------------------------

_pg: PostgresLocal | None = None
_error_arranque: str | None = None


def _aplicar(pg: PostgresLocal, base: str) -> None:
    for nombre, resultado in pg.aplicar_migraciones(base).items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
            )


def _preparar(pg: PostgresLocal) -> None:
    _aplicar(pg, BASE)
    roles = pg.psql(
        f"create role {LOGIN} login in role api_app;\n"
        f"alter role {LOGIN} nosuperuser nobypassrls nocreatedb nocreaterole;\n"
        f"create role {API_SUPER} login superuser;\n"
        f"create role {API_BYPASS} login bypassrls in role api_app;\n"
        f"create role {API_SIN_ROL} login;\n"
        f"create role {API_OWNER} login in role api_app;\n"
        f"create role {API_NOINHERIT} login noinherit in role api_app;\n"
    )
    if roles.codigo != 0:
        raise RuntimeError(f"no se crearon los roles de prueba: {roles.error.strip()}")
    carga = pg.psql(_carga_desde_csv())
    if carga.codigo != 0:
        raise RuntimeError(
            f"el fixture histórico no se cargó: {carga.error.strip()}"
        )

    creada = pg.crear_base(BASE_EMPATES)
    if creada.codigo != 0:
        raise RuntimeError(f"no se creó la base de empates: {creada.error.strip()}")
    _aplicar(pg, BASE_EMPATES)
    for base, sql in (
        (BASE_EMPATES, _carga_desde_csv()),
        (BASE_EMPATES, _fixtures_empate()),
    ):
        resultado = pg.psql(sql, base=base)
        if resultado.codigo != 0:
            raise RuntimeError(
                f"no se cargaron los empates en {base}: {resultado.error.strip()}"
            )

    creada = pg.crear_base(BASE_DEFENSA)
    if creada.codigo != 0:
        raise RuntimeError(f"no se creó la base de defensa: {creada.error.strip()}")
    _aplicar(pg, BASE_DEFENSA)
    dueno = pg.psql(
        "alter table public.alerta owner to api_owner;", base=BASE_DEFENSA
    )
    if dueno.codigo != 0:
        raise RuntimeError(f"no se asignó el dueño de prueba: {dueno.error.strip()}")

    # Base del lector opcional de riesgo (T16): 001–003 más 005 y 007, con el
    # escenario sintético publicado en tres transacciones distintas.
    creada = pg.crear_base(BASE_RIESGO)
    if creada.codigo != 0:
        raise RuntimeError(
            f"no se creó la base del lector de riesgo: {creada.error.strip()}"
        )
    _aplicar(pg, BASE_RIESGO)
    for nombre in MIGRACIONES_RIESGO:
        resultado = pg.psql(archivo=f"/migraciones/{nombre}", base=BASE_RIESGO)
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración opcional {nombre} falló: {resultado.error.strip()}"
            )
    for sql in (_carga_desde_csv(), *_fixtures_riesgo()):
        resultado = pg.psql(sql, base=BASE_RIESGO)
        if resultado.codigo != 0:
            raise RuntimeError(
                "el escenario de riesgo no se cargó: " + resultado.error.strip()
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
    except Exception as error:  # noqa: BLE001
        _error_arranque = str(error)
        pg.detener()
    else:
        _pg = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _pg is not None:
        _pg.detener()


class RampaDbBase(unittest.TestCase):
    """Conexión del camino de petición (rol de acceso, no privilegiado)."""

    BASE_ESCENARIO = BASE
    con: ConexionGrabada

    def setUp(self) -> None:
        if _error_arranque is not None:
            self.fail(_error_arranque)
        assert _pg is not None
        self.con = ConexionGrabada.connect(
            _pg.dsn(base=self.BASE_ESCENARIO),
            autocommit=False,
            prepare_threshold=None,
            cursor_factory=CursorGrabador,
        )

    def tearDown(self) -> None:
        self.con.close()

    # -- repositorio ------------------------------------------------------
    def repositorio(self, contador: list[int] | None = None) -> RepositorioRampa:
        def abrir():
            if contador is not None:
                contador.append(1)
            return nullcontext(self.con)

        return RepositorioRampa(abrir)

    def repositorio_sin_conexion(self) -> RepositorioRampa:
        def abrir():  # pragma: no cover - solo se usa si algo falla
            raise AssertionError("el repositorio no debe abrir una conexión")

        return RepositorioRampa(abrir)

    def listar(self, identidad, **filtros):
        return self.repositorio().listar(identidad, **filtros)

    def detalle(self, alerta_id, identidad) -> DetalleAutorizado:
        return self.repositorio().detalle(alerta_id, identidad)

    # -- lecturas de control como el rol de acceso ------------------------
    def escalar(self, sql: str):
        with self.con.cursor() as cur:
            cur.execute(sql)
            fila = cur.fetchone()
        self.con.commit()
        return fila[0]

    def sentencias(self) -> list[str]:
        return [registro.sql for registro in self.con.registro]

    def parametros(self, fragmento: str) -> list[object]:
        return [
            registro.params
            for registro in self.con.registro
            if fragmento in registro.sql
        ]

    def paginar_todo(self, identidad, limite: int, **filtros):
        ids: list[str] = []
        cursor = None
        paginas = 0
        while True:
            pagina = self.listar(identidad, limite=limite, cursor=cursor, **filtros)
            ids.extend(item.alerta_id for item in pagina.items)
            paginas += 1
            self.assertLess(paginas, 100, "la paginación no terminó")
            if pagina.siguiente_cursor is None:
                return ids, paginas
            cursor = pagina.siguiente_cursor


class EmpatesDbBase(RampaDbBase):
    """Escenario con empates sintéticos de prioridad y fecha."""

    BASE_ESCENARIO = BASE_EMPATES


# -- 1. Listado: contrato, orden y columnas --------------------------------


class PruebasListado(RampaDbBase):
    def test_fixture_historico_documentado(self):
        """§7.3: 30 alertas, 20 SCL y 10 LIM; el desglose va al repository."""
        self.assertEqual(len(ALERTAS), 30)
        assert _pg is not None
        # Conteo como propietario (migraciones/importador): RLS no aplica.
        self.assertEqual(_pg.escalar("select count(*) from public.alerta"), "30")
        self.assertEqual(
            len(self.listar(PRESENTADOR_SIN_AEROPUERTO, limite=200).items), 30
        )

    def test_ordena_alta_primero_fecha_descendente_y_alerta_id(self):
        pagina = self.listar(PRESENTADOR_SIN_AEROPUERTO, limite=200)
        ids = [item.alerta_id for item in pagina.items]
        self.assertEqual(ids, _orden_esperado())
        # Clave total monótona ascendente (misma función pura que emite el cursor).
        claves = [clave_de_orden(item) for item in pagina.items]
        self.assertEqual(claves, sorted(claves))
        self.assertEqual(ids[:2], ["ALT-00015", "ALT-00011"])

    def test_publica_las_diez_columnas_del_contrato(self):
        pagina = self.listar(PRESENTADOR_SIN_AEROPUERTO, aeropuerto="LIM")
        alerta = next(item for item in pagina.items if item.alerta_id == "ALT-00011")
        self.assertEqual(
            alerta.como_dict(),
            {
                "alerta_id": "ALT-00011",
                "aeropuerto": "LIM",
                "tipo_alerta": "ENTREGA_NO_CONFIRMADA",
                "prioridad": "ALTA",
                "estado_alerta": "PENDIENTE_REVISION",
                "fecha_alerta_utc": "2026-09-10T04:00:00Z",
                "equipaje_id": "BAG-007547",
                "vuelo_id": "VUE-0152",
                "ultimo_nodo_confirmado": "LIM03",
                "nodo_objetivo": "LIM06",
            },
        )

    def test_filtros_por_aeropuerto_estado_y_prioridad(self):
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_SIN_AEROPUERTO, aeropuerto="LIM", limite=200).items],
            _orden_esperado(aeropuerto="LIM"),
        )
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_SIN_AEROPUERTO, prioridad="ALTA", limite=200).items],
            _orden_esperado(prioridad="ALTA"),
        )
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_SIN_AEROPUERTO, estado="PENDIENTE_REVISION",
                limite=200).items],
            _orden_esperado(estado="PENDIENTE_REVISION"),
        )
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_SIN_AEROPUERTO, aeropuerto="SCL", prioridad="MEDIA",
                limite=200).items],
            _orden_esperado(aeropuerto="SCL", prioridad="MEDIA"),
        )

    def test_consulta_parametrizada_acotada_y_sin_select_estrella(self):
        self.con.registro.clear()
        self.listar(PRESENTADOR_SIN_AEROPUERTO, aeropuerto="LIM", limite=5)
        select = next(
            sql for sql in self.sentencias() if "from public.alerta" in sql
        )
        self.assertNotIn("select *", select.lower())
        # Valores del cliente solo viajan como parámetros, nunca interpolados.
        self.assertNotIn("LIM", select)
        self.assertNotIn("caso_id", select)
        self.assertNotIn("origen_alerta", select)
        for columna in COLUMNAS_ALERTA:
            self.assertIn(columna, select)
        params = self.parametros("from public.alerta")[0]
        self.assertEqual(params["airport"], "LIM")
        self.assertEqual(params["estado"], None)
        self.assertEqual(params["prioridad"], None)
        # limit + 1: nunca se trae la tabla completa para paginar en memoria.
        self.assertEqual(params["limite"], 6)

    def test_limite_por_defecto_y_maximo_respetan_el_contrato(self):
        self.assertEqual(len(self.listar(PRESENTADOR_SIN_AEROPUERTO).items), 30)
        self.assertEqual(
            len(self.listar(PRESENTADOR_SIN_AEROPUERTO, limite=200).items), 30
        )
        self.assertEqual(len(self.listar(PRESENTADOR_SIN_AEROPUERTO, limite=1).items), 1)


# -- 2. Paginación keyset y empates ----------------------------------------


class PruebasPaginacion(RampaDbBase):
    def test_pagina_completa_sin_duplicar_ni_saltar(self):
        ids, paginas = self.paginar_todo(OPERADOR_SCL, limite=7)
        self.assertEqual(ids, _orden_esperado(aeropuerto="SCL"))
        self.assertEqual(paginas, 3)
        self.assertEqual(len(ids), 20)
        self.assertEqual(len(set(ids)), len(ids))

    def test_cursor_usa_la_posicion_keyset_y_el_limite_mas_uno(self):
        primera = self.listar(OPERADOR_SCL, limite=3)
        self.assertEqual(len(primera.items), 3)
        ultima = primera.items[-1]
        self.assertIsNotNone(primera.siguiente_cursor)
        self.con.registro.clear()
        segunda = self.listar(
            OPERADOR_SCL, limite=3, cursor=primera.siguiente_cursor
        )
        select = next(sql for sql in self.sentencias() if "from public.alerta" in sql)
        params = self.parametros("from public.alerta")[0]
        self.assertEqual(params["limite"], 4)
        self.assertEqual(params["cursor_alerta"], ultima.alerta_id)
        self.assertEqual(params["cursor_fecha"], ultima.fecha_alerta_utc)
        self.assertEqual(params["cursor_es_alta"], ultima.prioridad == "ALTA")
        # El desempate respeta fecha descendente e id ascendente.
        self.assertIn("fecha_alerta_utc <", select)
        self.assertIn("alerta_id >", select)
        self.assertEqual(
            [item.alerta_id for item in segunda.items],
            _orden_esperado(aeropuerto="SCL")[3:6],
        )

    def test_el_ultimo_cursor_cierra_la_pagina(self):
        ultima = self.listar(OPERADOR_LIM, limite=10)
        self.assertEqual(len(ultima.items), 10)
        self.assertIsNone(ultima.siguiente_cursor)

    def test_cursor_no_se_reutiliza_con_otro_alcance(self):
        primera = self.listar(PRESENTADOR_SIN_AEROPUERTO, aeropuerto="LIM", limite=5)
        self.con.registro.clear()
        with self.assertRaises(ErrorPaginacion) as capturado:
            self.listar(
                PRESENTADOR_SIN_AEROPUERTO,
                aeropuerto="SCL",
                limite=5,
                cursor=primera.siguiente_cursor,
            )
        self.assertEqual(capturado.exception.codigo, "PETICION_INVALIDA")
        self.assertEqual(capturado.exception.como_detalle()["campo"], "cursor")
        self.assertEqual(
            capturado.exception.como_detalle()["motivo"], "CURSOR_FUERA_DE_ALCANCE"
        )
        self.assertEqual(self.sentencias(), [], "el cursor inválido no toca la base")

    def test_cursor_malformado_se_rechaza_sin_conectar(self):
        with self.assertRaises(ErrorPaginacion) as capturado:
            self.repositorio_sin_conexion().listar(
                PRESENTADOR_SIN_AEROPUERTO, cursor="no-es-un-cursor"
            )
        self.assertEqual(
            capturado.exception.como_detalle(),
            {"campo": "cursor", "motivo": "CURSOR_MALFORMADO"},
        )


class PruebasEmpates(EmpatesDbBase):
    def test_ordena_empates_por_alerta_id_sin_duplicar(self):
        ids, paginas = self.paginar_todo(OPERADOR_LIM, limite=2)
        self.assertEqual(len(ids), 13)
        self.assertEqual(paginas, 7)
        self.assertEqual(len(set(ids)), 13)
        self.assertEqual(ids, _orden_esperado(aeropuerto="LIM", filas=_filas_empate()))

    def test_empate_cruza_el_borde_de_pagina(self):
        primera = self.listar(OPERADOR_LIM, limite=2)
        self.assertEqual([i.alerta_id for i in primera.items], ["ALT-00031", "ALT-00032"])
        segunda = self.listar(OPERADOR_LIM, limite=2, cursor=primera.siguiente_cursor)
        self.assertEqual([i.alerta_id for i in segunda.items], ["ALT-00033", "ALT-00015"])

    def test_los_tres_empates_conservan_orden_ascendente(self):
        pagina = self.listar(OPERADOR_LIM, limite=200)
        ids = [item.alerta_id for item in pagina.items]
        posiciones = [ids.index(alerta_id) for alerta_id in ALERTAS_EMPATE]
        self.assertEqual(posiciones, sorted(posiciones))
        self.assertEqual(set(ids[:3]), set(ALERTAS_EMPATE))


def _filas_empate() -> list[dict[str, str]]:
    base = next(fila for fila in ALERTAS if fila["alerta_id"] == "ALT-00011")
    return list(ALERTAS) + [
        dict(base, alerta_id=alerta_id, fecha_alerta_utc=FECHA_EMPATE)
        for alerta_id in ALERTAS_EMPATE
    ]


# -- 3. Matriz de roles de §8 ---------------------------------------------


class PruebasAutorizacion(RampaDbBase):
    def test_operador_ve_solo_su_aeropuerto_incluso_sin_filtro(self):
        scl = self.listar(OPERADOR_SCL, limite=200)
        self.assertEqual(
            [i.alerta_id for i in scl.items], _orden_esperado(aeropuerto="SCL")
        )
        self.assertTrue(all(item.aeropuerto == "SCL" for item in scl.items))
        lim = self.listar(OPERADOR_LIM, limite=200)
        self.assertEqual(
            [i.alerta_id for i in lim.items], _orden_esperado(aeropuerto="LIM")
        )
        self.assertTrue(all(item.aeropuerto == "LIM" for item in lim.items))

    def test_operador_no_puede_pedir_otro_aeropuerto(self):
        with self.assertRaises(ErrorFueraDeAlcance):
            self.repositorio_sin_conexion().listar(OPERADOR_SCL, aeropuerto="LIM")

    def test_presentador_lee_ambos_y_puede_filtrar(self):
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_SIN_AEROPUERTO, limite=200).items],
            _orden_esperado(),
        )
        # §8 no da alcance territorial al presentador: un claim de aeropuerto no
        # lo recorta por sí solo (solo lo hace el filtro explícito de §5.3).
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_CON_AEROPUERTO, limite=200).items],
            _orden_esperado(),
        )
        self.assertEqual(
            [i.alerta_id for i in self.listar(
                PRESENTADOR_CON_AEROPUERTO, aeropuerto="LIM", limite=200).items],
            _orden_esperado(aeropuerto="LIM"),
        )

    def test_pasajero_se_rechaza_sin_conectar_ni_sondear(self):
        for llamada in (
            lambda: self.repositorio_sin_conexion().listar(PASAJERO_SCL),
            lambda: self.repositorio_sin_conexion().detalle(
                "ALT-00001", PASAJERO_SCL
            ),
        ):
            with self.subTest(llamada=llamada):
                with self.assertRaises(ErrorRolNoPermitido) as capturado:
                    llamada()
                mensaje = str(capturado.exception)
                for filtrado in ("ALT-", "SCL", "LIM", PASAJERO):
                    self.assertNotIn(filtrado, mensaje)

    def test_operador_sin_aeropuerto_en_el_claim_se_rechaza_sin_conectar(self):
        with self.assertRaises(ErrorConsulta):
            self.repositorio_sin_conexion().listar(OPERADOR_SIN_AEROPUERTO)


# -- 4. Entradas inválidas y errores saneados -----------------------------


class PruebasEntradas(RampaDbBase):
    def test_identidades_invalidas_se_rechazan_sin_conectar(self):
        for identidad in (
            None,
            {"sub": OPERADOR, "app_metadata": {"rol": "operador"}},
            "token",
            ObjetoSinAeropuerto(OPERADOR, "operador"),
            Identidad("no-es-uuid", "operador", "SCL"),
            Identidad(OPERADOR, "admin", "SCL"),
            Identidad(OPERADOR, "operador", "EZE"),
        ):
            with self.subTest(identidad=identidad):
                with self.assertRaises(ErrorConsulta):
                    self.repositorio_sin_conexion().listar(identidad)

    def test_filtros_y_limite_invalidos_se_rechazan_sin_conectar(self):
        casos = (
            ({"aeropuerto": "EZE"}, "airport", "FILTRO_FUERA_DE_CATALOGO"),
            ({"estado": "RESUELTA"}, "estado", "FILTRO_FUERA_DE_CATALOGO"),
            ({"prioridad": "BAJA"}, "prioridad", "FILTRO_FUERA_DE_CATALOGO"),
            ({"limite": 0}, "limite", "LIMITE_FUERA_DE_RANGO"),
            ({"limite": 201}, "limite", "LIMITE_FUERA_DE_RANGO"),
            ({"limite": "tres"}, "limite", "LIMITE_NO_ENTERO"),
        )
        for filtros, campo, motivo in casos:
            with self.subTest(filtros=filtros):
                with self.assertRaises(ErrorPaginacion) as capturado:
                    self.repositorio_sin_conexion().listar(
                        PRESENTADOR_SIN_AEROPUERTO, **filtros
                    )
                self.assertEqual(capturado.exception.codigo, "PETICION_INVALIDA")
                self.assertEqual(
                    capturado.exception.como_detalle(),
                    {"campo": campo, "motivo": motivo},
                )

    def test_alerta_id_fuera_de_formato_se_rechaza_sin_conectar(self):
        for alerta_id in ("ALT-1", "ALT-000001", "00001", "", None, 11):
            with self.subTest(alerta_id=alerta_id):
                with self.assertRaises(ErrorConsulta):
                    self.repositorio_sin_conexion().detalle(
                        alerta_id, OPERADOR_SCL
                    )


# -- 5. Detalle: composición, grafo acotado y riesgo ----------------------


class PruebasDetalle(RampaDbBase):
    def test_detalle_local_compone_la_ruta_de_paridad_scl(self):
        detalle = self.detalle("ALT-00001", OPERADOR_SCL)
        self.assertEqual(
            detalle.alerta.como_dict()["alerta_id"], "ALT-00001"
        )
        self.assertEqual(detalle.alerta.aeropuerto, "SCL")
        compuesta = componer_detalle(detalle.alerta, detalle.grafo)
        datos = compuesta.como_dict()
        self.assertEqual(datos["ruta"]["algoritmo"], "A*")
        self.assertEqual(datos["ruta"]["minutos"], 6.526)
        self.assertEqual(
            [paso["nodo_id"] for paso in datos["ruta"]["pasos"]],
            ["SCL02", "SCL03", "SCL05", "SCL06"],
        )
        self.assertEqual(
            [aviso["codigo"] for aviso in compuesta.como_avisos()],
            [AVISO_DESTINO_DE_VERIFICACION],
        )
        self.assertTrue(datos["confirmacion_requerida"])

    def test_presentador_lee_el_detalle_lim_sin_riesgo(self):
        detalle = self.detalle("ALT-00011", PRESENTADOR_SIN_AEROPUERTO)
        compuesta = componer_detalle(detalle.alerta, detalle.grafo)
        datos = compuesta.como_dict()
        self.assertEqual(datos["ruta"]["minutos"], 4.286)
        self.assertEqual(
            [paso["nodo_id"] for paso in datos["ruta"]["pasos"]],
            ["LIM03", "LIM04", "LIM06"],
        )
        # Variante de riesgo de §5.4: el presentador no recibe predicción.
        self.assertEqual(
            datos["riesgo"],
            {"disponible": False, "motivo": RIESGO_NO_DISPONIBLE_MOTIVO},
        )

    def test_el_detalle_sin_lector_instalado_no_consulta_tablas_de_puntaje(self):
        # ``BASE`` no aplica la migración opcional 007: la capa comprueba su
        # ausencia con una lectura de catálogo y no consulta ninguna tabla.
        campos = [campo.name for campo in dataclasses.fields(DetalleAutorizado)]
        self.assertEqual(campos, ["alerta", "grafo", "riesgo"])
        self.con.registro.clear()
        autorizado = self.detalle("ALT-00001", OPERADOR_SCL)
        self.assertEqual(
            autorizado.riesgo.como_dict(),
            {"disponible": False, "motivo": RIESGO_NO_DISPONIBLE_MOTIVO},
        )
        # La guarda solo lee catálogo del sistema; se excluye para revisar las
        # sentencias de dominio.
        textos = " ".join(
            sql.lower() for sql in self.sentencias() if sql != SQL_GUARDA_PRIVILEGIO
        )
        for prohibido in (
            "from public.puntaje_riesgo",
            "from public.publicacion_puntaje_riesgo",
            "from public.alerta a",
        ):
            self.assertNotIn(prohibido, textos)
        # La ausencia se detectó sin invocar el lector ausente.
        self.assertIn("to_regprocedure", textos)
        self.assertNotIn("riesgo_publicado_alerta(%", textos)

    def test_grafo_acotado_al_aeropuerto_de_la_alerta(self):
        self.con.registro.clear()
        detalle = self.detalle("ALT-00001", OPERADOR_SCL)
        self.assertEqual(
            {nodo.aeropuerto for nodo in detalle.grafo.nodos.values()}, {"SCL"}
        )
        for fragmento in ("from public.nodo", "from public.conexion"):
            sql = next(s for s in self.sentencias() if fragmento in s)
            self.assertNotIn("select *", sql.lower())
            self.assertNotIn("SCL", sql)
            self.assertEqual(self.parametros(fragmento)[0]["aeropuerto"], "SCL")
        self.assertEqual(
            len(detalle.grafo.nodos),
            sum(1 for nodo in NODOS if nodo["aeropuerto"] == "SCL"),
        )

    def test_grafo_de_la_base_equivale_al_grafo_de_los_csv(self):
        csv_grafo = cargar_grafo(DIR_DATOS / "busqueda")
        for alerta_id, identidad, aeropuerto in (
            ("ALT-00001", OPERADOR_SCL, "SCL"),
            ("ALT-00011", OPERADOR_LIM, "LIM"),
        ):
            with self.subTest(aeropuerto=aeropuerto):
                grafo = self.detalle(alerta_id, identidad).grafo
                esperados = {
                    nodo_id: nodo
                    for nodo_id, nodo in csv_grafo.nodos.items()
                    if nodo.aeropuerto == aeropuerto
                }
                self.assertEqual(set(grafo.nodos), set(esperados))
                for nodo_id, nodo in esperados.items():
                    self.assertEqual(grafo.nodos[nodo_id], nodo)
                    self.assertEqual(
                        [arco.nodo_destino for arco in grafo.vecinos(nodo_id)],
                        [
                            arco.nodo_destino
                            for arco in csv_grafo.vecinos(nodo_id)
                            if csv_grafo.nodos[arco.nodo_destino].aeropuerto
                            == aeropuerto
                        ],
                    )
                arcos = [
                    arco
                    for nodo_id in esperados
                    for arco in grafo.vecinos(nodo_id)
                    if arco.distancia_m > 0
                ]
                esperado_ratio = min(
                    arco.tiempo_min / arco.distancia_m for arco in arcos
                )
                self.assertAlmostEqual(
                    grafo.minutos_por_metro_min, esperado_ratio, places=9
                )


# -- 6. Invisible e inexistente: misma respuesta, sin sonda ---------------


class PruebasFrontera(RampaDbBase):
    def test_operador_ajeno_e_inexistente_ejecutan_las_mismas_sentencias(self):
        self.con.registro.clear()
        with self.assertRaises(ErrorNoVisible):
            self.detalle("ALT-00001", OPERADOR_LIM)
        ajeno = self.sentencias()
        self.con.registro.clear()
        with self.assertRaises(ErrorNoVisible):
            self.detalle("ALT-99999", OPERADOR_LIM)
        inexistente = self.sentencias()
        self.assertEqual(ajeno, inexistente)
        # La única lectura es la del detalle; no hay sonda privilegiada de
        # existencia ni lectura de grafo después del fallo.
        self.assertEqual(len(ajeno), 4, ajeno)  # guarda, zona, claims, alerta
        self.assertEqual(ajeno[0], SQL_GUARDA_PRIVILEGIO)
        for sentencia in ajeno[1:]:
            self.assertNotIn("count(", sentencia.lower())
            self.assertNotIn("from public.nodo", sentencia.lower())
            self.assertNotIn("from public.conexion", sentencia.lower())

    def test_invisible_e_inexistente_no_revelan_rol_ni_aeropuerto(self):
        mensajes = []
        for alerta_id in ("ALT-00001", "ALT-99999"):
            with self.assertRaises(ErrorNoVisible) as capturado:
                self.detalle(alerta_id, OPERADOR_LIM)
            mensajes.append(str(capturado.exception))
            for filtrado in ("operador", "LIM", "SCL", PASAJERO):
                self.assertNotIn(filtrado, str(capturado.exception))
        self.assertEqual(
            mensajes[0].replace("ALT-00001", "ALT-XXXXX"),
            mensajes[1].replace("ALT-99999", "ALT-XXXXX"),
        )


# -- 7. Riesgo opcional: lector acotado y forma publicada (T16) ------------

#: Centinela para «quitar esta clave» en los casos de forma.
_QUITAR = object()


def _alerta_autorizada(
    fecha: datetime | None = None,
) -> AlertaAutorizada:
    """Alerta ya autorizada con la forma de §5.4, sin pasar por la base."""

    return AlertaAutorizada(
        alerta_id="ALT-00091",
        aeropuerto="LIM",
        tipo_alerta="ENTREGA_NO_CONFIRMADA",
        prioridad="ALTA",
        estado_alerta="PENDIENTE_REVISION",
        fecha_alerta_utc=fecha
        or datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc),
        equipaje_id="BAG-007547",
        vuelo_id="VUE-0152",
        ultimo_nodo_confirmado="LIM03",
        nodo_objetivo="LIM06",
    )


class PruebasFormaDelLectorRiesgo(unittest.TestCase):
    """Forma de la variante ``disponible: true`` del SQL: estricta y pública.

    La función ``007_publicacion_riesgo.sql`` ya aplicó sus guardas de
    evidencia; esta capa solo acepta **exactamente** las seis claves de §5.4 con
    tipos y coherencia, y degrada a la variante genérica en cualquier otro caso.
    """

    def setUp(self) -> None:
        self.alerta = _alerta_autorizada()
        self.valido: dict[str, object] = {
            "disponible": True,
            "puntaje": PUNTAJE_RIESGO,
            "umbral": UMBRAL_RIESGO,
            "supera_umbral": True,
            "modelo": MODELO_ESPERADO,
            "corte_utc": CORTE_PUNTAJE,
        }

    def variante(self, **cambios: object):
        valor = dict(self.valido)
        for clave, nuevo in cambios.items():
            if nuevo is _QUITAR:
                valor.pop(clave, None)
            else:
                valor[clave] = nuevo
        return riesgo_desde_lectura(valor, self.alerta)

    def afirmar_generica(self, variante: object) -> None:
        self.assertIsInstance(variante, RiesgoNoDisponiblePorCausa)
        self.assertEqual(
            variante.como_dict(),
            {"disponible": False, "motivo": RIESGO_NO_DISPONIBLE_MOTIVO},
        )

    def test_acepta_exactamente_la_forma_publicable(self):
        variante = self.variante()
        self.assertIsInstance(variante, RiesgoDisponible)
        self.assertEqual(
            variante.como_dict(),
            {
                "disponible": True,
                "puntaje": PUNTAJE_RIESGO,
                "umbral": UMBRAL_RIESGO,
                "supera_umbral": True,
                "modelo": MODELO_ESPERADO,
                "corte_utc": CORTE_PUNTAJE,
            },
        )
        self.assertEqual(list(variante.como_dict()), list(CLAVES_RIESGO_DISPONIBLE))

    def test_supera_umbral_es_inclusivo(self):
        variante = self.variante(puntaje=UMBRAL_RIESGO)
        self.assertIsInstance(variante, RiesgoDisponible)
        self.assertIs(variante.como_dict()["supera_umbral"], True)

    def test_rechaza_claves_internas_o_de_mas(self):
        for interna in (
            "observado_en",
            "disponible_desde",
            "txid_insercion",
            "txid_insercion_puntaje",
            "causa",
            "particion",
        ):
            with self.subTest(interna=interna):
                self.afirmar_generica(self.variante(**{interna: "x"}))

    def test_rechaza_una_clave_faltante(self):
        for clave in CLAVES_RIESGO_DISPONIBLE:
            with self.subTest(clave=clave):
                self.afirmar_generica(self.variante(**{clave: _QUITAR}))

    def test_rechaza_tipos_que_no_son_evidencia(self):
        for campo, valor in (
            ("disponible", "true"),
            ("disponible", False),
            ("puntaje", True),
            ("puntaje", "0.75"),
            ("puntaje", None),
            ("puntaje", float("nan")),
            ("puntaje", float("inf")),
            ("umbral", False),
            ("umbral", float("-inf")),
            ("supera_umbral", "true"),
            ("modelo", None),
            ("corte_utc", None),
            ("corte_utc", 1730000000),
        ):
            with self.subTest(campo=campo, valor=valor):
                self.afirmar_generica(self.variante(**{campo: valor}))

    def test_rechaza_supera_umbral_incoherente(self):
        self.afirmar_generica(self.variante(supera_umbral=False))
        self.afirmar_generica(self.variante(puntaje=0.25, supera_umbral=True))

    def test_rechaza_un_modelo_no_verificado(self):
        self.afirmar_generica(self.variante(modelo="SVM-LINEAL-C1.0"))

    def test_rechaza_instantes_utc_impropios(self):
        for corte in (
            "2026-09-02T10:30:00+00:00",
            "2026-09-02 10:30:00Z",
            "2026-09-02T10:30:00",
            "2026-12-01T00:00:00Z",  # posterior a la alerta
        ):
            with self.subTest(corte=corte):
                self.afirmar_generica(self.variante(corte_utc=corte))

    def test_rechaza_un_valor_que_no_es_objeto(self):
        for valor in (None, [], "json", 0, True):
            with self.subTest(valor=valor):
                self.afirmar_generica(riesgo_desde_lectura(valor, self.alerta))

    def test_la_variante_generica_no_filtra_la_causa(self):
        for variante in (
            self.variante(modelo="otro"),
            self.variante(puntaje=float("nan")),
            self.variante(corte_utc="2026-12-01T00:00:00Z"),
            riesgo_desde_lectura(None, self.alerta),
        ):
            datos = variante.como_dict()
            self.assertEqual(list(datos), ["disponible", "motivo"])
            self.assertNotIn("causa", datos)


class PruebasRiesgoPersistido(RampaDbBase):
    """T16: el lector acotado dentro del detalle ya autorizado (base con ``007``)."""

    BASE_ESCENARIO = BASE_RIESGO

    def test_el_operador_recibe_la_variante_disponible_del_par_publicado(self):
        autorizado = self.detalle(ALERTA_OBSERVADA, OPERADOR_LIM)
        self.assertIsInstance(autorizado.riesgo, RiesgoDisponible)
        self.assertEqual(
            autorizado.riesgo.como_dict(),
            {
                "disponible": True,
                "puntaje": PUNTAJE_RIESGO,
                "umbral": UMBRAL_RIESGO,
                "supera_umbral": True,
                "modelo": MODELO_RIESGO,
                "corte_utc": CORTE_PUNTAJE,
            },
        )
        self.assertEqual(
            list(autorizado.riesgo.como_dict()), list(CLAVES_RIESGO_DISPONIBLE)
        )
        # La alerta autorizada y el grafo acotado no cambian por el puntaje.
        self.assertEqual(autorizado.alerta.alerta_id, ALERTA_OBSERVADA)
        self.assertEqual(
            set(nodo.aeropuerto for nodo in autorizado.grafo.nodos.values()), {"LIM"}
        )

    def test_la_alerta_historica_del_mismo_par_sigue_sin_puntaje(self):
        autorizado = self.detalle(ALERTA_RIESGO, OPERADOR_LIM)
        self.assertIsInstance(autorizado.riesgo, RiesgoNoDisponiblePorCausa)
        self.assertEqual(
            autorizado.riesgo.como_dict(),
            {"disponible": False, "motivo": RIESGO_NO_DISPONIBLE_MOTIVO},
        )

    def test_el_lector_se_invoca_una_vez_parametrizado_y_sin_tablas(self):
        self.con.registro.clear()
        self.detalle(ALERTA_OBSERVADA, OPERADOR_LIM)
        sentencias = self.sentencias()
        lectoras = [sql for sql in sentencias if "riesgo_publicado_alerta(%" in sql]
        self.assertEqual(len(lectoras), 1, sentencias)
        # El identificador viaja como parámetro, nunca interpolado en el SQL.
        self.assertNotIn(ALERTA_OBSERVADA, lectoras[0])
        self.assertEqual(
            self.parametros("riesgo_publicado_alerta(%")[0],
            {"alerta_id": ALERTA_OBSERVADA},
        )
        # Se sondea la migración opcional en el catálogo; no se leen ni escriben
        # las tablas base del puntaje o de su evidencia.
        textos = " ".join(
            sql.lower() for sql in sentencias if sql != SQL_GUARDA_PRIVILEGIO
        )
        self.assertIn("to_regprocedure", textos)
        for prohibido in (
            "from public.puntaje_riesgo",
            "from public.publicacion_puntaje_riesgo",
            "join public.puntaje_riesgo",
            "insert into public.puntaje_riesgo",
            "insert into public.publicacion_puntaje_riesgo",
        ):
            self.assertNotIn(prohibido, textos)
        # Sigue siendo una sola transacción por petición, con la guarda primero.
        self.assertEqual(sentencias[0], SQL_GUARDA_PRIVILEGIO)
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")

    def test_el_riesgo_se_lee_despues_de_la_alerta_autorizada(self):
        self.con.registro.clear()
        self.detalle(ALERTA_OBSERVADA, OPERADOR_LIM)
        sentencias = self.sentencias()
        alerta = next(
            i for i, sql in enumerate(sentencias) if "from public.alerta" in sql
        )
        lector = next(
            i for i, sql in enumerate(sentencias) if "riesgo_publicado_alerta(%" in sql
        )
        self.assertGreater(lector, alerta)

    def test_el_presentador_no_invoca_el_lector(self):
        self.con.registro.clear()
        autorizado = self.detalle(ALERTA_RIESGO, PRESENTADOR_SIN_AEROPUERTO)
        self.assertIsNone(autorizado.riesgo)
        textos = " ".join(
            sql.lower() for sql in self.sentencias() if sql != SQL_GUARDA_PRIVILEGIO
        )
        self.assertNotIn("riesgo_publicado_alerta", textos)
        self.assertNotIn("to_regprocedure", textos)

    def test_el_listado_no_invoca_el_lector(self):
        self.con.registro.clear()
        self.listar(OPERADOR_LIM, limite=2)
        textos = " ".join(
            sql.lower() for sql in self.sentencias() if sql != SQL_GUARDA_PRIVILEGIO
        )
        self.assertNotIn("riesgo_publicado_alerta", textos)
        self.assertNotIn("to_regprocedure", textos)

    def test_una_alerta_invisible_o_inexistente_no_invoca_el_lector(self):
        for alerta_id in (ALERTA_OBSERVADA, "ALT-99999"):
            with self.subTest(alerta_id=alerta_id):
                self.con.registro.clear()
                with self.assertRaises(ErrorNoVisible):
                    self.detalle(alerta_id, OPERADOR_SCL)
                textos = " ".join(
                    sql.lower()
                    for sql in self.sentencias()
                    if sql != SQL_GUARDA_PRIVILEGIO
                )
                self.assertNotIn("riesgo_publicado_alerta", textos)
                self.assertNotIn("to_regprocedure", textos)

    def test_el_pasajero_no_invoca_el_lector_ni_abre_conexion(self):
        with self.assertRaises(ErrorRolNoPermitido):
            self.repositorio_sin_conexion().detalle(ALERTA_OBSERVADA, PASAJERO_SCL)


class PruebasRiesgoSinLector(RampaDbBase):
    """Sin la migración opcional (``BASE``): variante genérica, sin ``503``."""

    def test_el_operador_recibe_la_variante_generica(self):
        autorizado = self.detalle(ALERTA_RIESGO, OPERADOR_LIM)
        self.assertIsInstance(autorizado.riesgo, RiesgoNoDisponiblePorCausa)
        self.assertEqual(autorizado.riesgo.causa, CAUSA_SIN_REGISTRO)
        self.assertEqual(
            autorizado.riesgo.como_dict(),
            {"disponible": False, "motivo": RIESGO_NO_DISPONIBLE_MOTIVO},
        )
        self.assertNotIn("puntaje", autorizado.riesgo.como_dict())

    def test_la_ausencia_se_detecta_sin_invocar_el_lector(self):
        self.con.registro.clear()
        self.detalle(ALERTA_RIESGO, OPERADOR_LIM)
        sentencias = self.sentencias()
        textos = " ".join(sql.lower() for sql in sentencias)
        self.assertIn("to_regprocedure", textos)
        self.assertNotIn("riesgo_publicado_alerta(%", textos)
        self.assertNotIn("puntaje_riesgo", textos)


# -- 8. Transacción, aislamiento y privilegios ----------------------------


class PruebasTransaccion(RampaDbBase):
    def test_una_conexion_y_una_transaccion_por_peticion(self):
        contador: list[int] = []
        self.con.registro.clear()
        pagina = self.repositorio(contador).listar(OPERADOR_SCL, limite=5)
        self.assertEqual(len(contador), 1, "una sola conexión por petición")
        self.assertTrue(self.con.registro)
        for registro in self.con.registro:
            self.assertEqual(
                registro.transaccion,
                "INTRANS",
                f"la sentencia salió de la transacción: {registro.sql}",
            )
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")
        self.assertEqual(len(pagina.items), 5)
        detalle = self.repositorio(contador).detalle("ALT-00001", OPERADOR_SCL)
        self.assertEqual(detalle.alerta.alerta_id, "ALT-00001")
        self.assertEqual(len(contador), 2, "una conexión por petición")

    def test_la_guarda_precede_al_contexto_y_a_la_lectura(self):
        self.con.registro.clear()
        self.listar(OPERADOR_SCL, limite=2)
        sentencias = self.sentencias()
        self.assertEqual(sentencias[0], SQL_GUARDA_PRIVILEGIO)
        contextos = [
            indice for indice, sql in enumerate(sentencias) if "set_config(" in sql
        ]
        self.assertTrue(contextos)
        lecturas = [
            indice
            for indice, sql in enumerate(sentencias)
            if "from public.alerta" in sql
        ]
        self.assertTrue(lecturas)
        self.assertGreater(min(lecturas), max(contextos))

    def test_los_claims_no_persisten_entre_peticiones(self):
        self.listar(OPERADOR_SCL, limite=2)
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")
        with self.con.cursor() as cur:
            cur.execute(
                "select coalesce(current_setting('request.jwt.claims', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
            cur.execute("select count(*) from public.alerta")
            self.assertEqual(cur.fetchone()[0], 0)
        self.con.rollback()

    def test_una_peticion_negada_no_filtra_claims(self):
        with self.assertRaises(ErrorNoVisible):
            self.detalle("ALT-00001", OPERADOR_LIM)
        self.assertEqual(self.con.info.transaction_status.name, "IDLE")
        with self.con.cursor() as cur:
            cur.execute(
                "select coalesce(current_setting('request.jwt.claims', true), '')"
            )
            self.assertEqual(cur.fetchone()[0], "")
            cur.execute("select count(*) from public.alerta")
            self.assertEqual(cur.fetchone()[0], 0)
        self.con.rollback()

    def test_solo_se_reconstruyen_sub_rol_y_aeropuerto(self):
        self.con.registro.clear()
        self.listar(OPERADOR_SCL, limite=1)
        claims = [
            json.loads(registro.params[0])
            for registro in self.con.registro
            if "request.jwt.claims" in registro.sql
        ]
        self.assertEqual(
            claims,
            [
                {
                    "sub": OPERADOR,
                    "app_metadata": {"rol": "operador", "aeropuerto": "SCL"},
                }
            ],
        )

    def test_presentador_no_declara_aeropuerto_en_los_claims(self):
        self.con.registro.clear()
        self.detalle("ALT-00011", PRESENTADOR_SIN_AEROPUERTO)
        claims = [
            json.loads(registro.params[0])
            for registro in self.con.registro
            if "request.jwt.claims" in registro.sql
        ]
        self.assertEqual(
            claims, [{"sub": PRESENTADOR, "app_metadata": {"rol": "presentador"}}]
        )

    def test_la_peticion_no_escala_privilegios(self):
        self.con.registro.clear()
        self.detalle("ALT-00001", OPERADOR_SCL)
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

    def test_la_peticion_no_escribe(self):
        assert _pg is not None
        antes = _pg.escalar("select count(*) from public.alerta")
        sentencias_escritura = (
            "insert into public.alerta (alerta_id) values ('ALT-00099')",
            "update public.alerta set prioridad = 'ALTA'",
            "delete from public.nodo",
        )
        for sentencia in sentencias_escritura:
            with self.subTest(sentencia=sentencia):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with self.con.cursor() as cur:
                        cur.execute(sentencia)
                self.con.rollback()
        self.assertEqual(_pg.escalar("select count(*) from public.alerta"), antes)

    def test_el_api_solo_lee_las_columnas_publicadas(self):
        for columna in ("caso_id", "origen_alerta"):
            with self.subTest(columna=columna):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with self.con.cursor() as cur:
                        cur.execute(f"select {columna} from public.alerta")
                self.con.rollback()


# -- 9. Guarda de privilegio de la conexión (rechazo defensivo) -----------


class PruebasGuardaDePrivilegio(unittest.TestCase):
    """La conexión del repositorio debe disfrutar de ``api_app`` sin admin ni bypass.

    Las identidades de despliegue inapropiadas se crean solo en el contenedor
    desechable de esta prueba; ninguna petición lee datos de rampa con ellas. El
    rechazo ocurre en la guarda, la primera sentencia de la transacción, antes
    del contexto de la petición y de cualquier SELECT de dominio.
    """

    def setUp(self) -> None:
        if _error_arranque is not None:
            self.fail(_error_arranque)

    # -- utilidades -------------------------------------------------------
    def conectar(
        self, usuario: str, base: str = BASE, **opciones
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
        """Una petición normal con una conexión inapropiada falla cerrada."""
        con.registro.clear()
        repositorio = RepositorioRampa(lambda: nullcontext(con))
        with self.assertRaises(ErrorConfiguracionRepositorio) as capturado:
            repositorio.listar(OPERADOR_SCL, limite=2)
        error = capturado.exception
        self.assertEqual(str(error), MENSAJE_CONFIGURACION)
        self.assertNotIsInstance(error, (ErrorConsulta, ErrorNoVisible, ValueError))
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
            "alerta",
            "host=",
            "dbname",
            "password",
        ):
            self.assertNotIn(filtrado, str(error))
        registro = list(con.registro)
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
        con.rollback()
        return registro

    def identidad_rechazada(
        self, usuario: str, base: str = BASE, **opciones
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
        con = self.conectar(API_NOINHERIT)
        try:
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

    def test_propietario_de_una_relacion_se_rechaza(self):
        self.identidad_rechazada(API_OWNER, base=BASE_DEFENSA)

    def test_rls_desactivada_en_cualquiera_de_las_tres_relaciones(self):
        assert _pg is not None
        for relacion in RELACIONES_LEIDAS:
            with self.subTest(relacion=relacion):
                desactivada = _pg.psql(
                    f"alter table public.{relacion} disable row level security;",
                    base=BASE_DEFENSA,
                )
                self.assertEqual(desactivada.codigo, 0, desactivada.error.strip())
                self.identidad_rechazada(LOGIN, base=BASE_DEFENSA)
                reactivada = _pg.psql(
                    f"alter table public.{relacion} enable row level security;",
                    base=BASE_DEFENSA,
                )
                self.assertEqual(reactivada.codigo, 0, reactivada.error.strip())

    def test_el_rol_de_acceso_sigue_leyendo(self):
        con = self.conectar(LOGIN)
        try:
            with con.cursor() as cur:
                cur.execute(
                    "select pg_has_role(current_user, 'api_app', 'USAGE')::text"
                )
                self.assertEqual(cur.fetchone()[0], "true")
            con.rollback()
            pagina = RepositorioRampa(lambda: nullcontext(con)).listar(
                OPERADOR_SCL, limite=3
            )
        finally:
            con.close()
        self.assertEqual(len(pagina.items), 3)
        self.assertTrue(all(item.aeropuerto == "SCL" for item in pagina.items))


if __name__ == "__main__":
    unittest.main(verbosity=2)
