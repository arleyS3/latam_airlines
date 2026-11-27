"""Pruebas de la agenda del avance de simulación con pg_cron (T14 · S8).

Qué fija esta unidad, según ``AGENT.md`` §7.4 y ``S8``:

- **Una sola función.** El trabajo agendado llama a
  ``public.avanzar_simulacion_generador(1, 'cron:<UTC>', 'CRON')``: la misma
  entrada del avance manual, sin lógica duplicada. Esa función delega el reloj
  de demostración en ``public.avanzar_simulacion`` (``004``) y materializa la
  ventana viva, así que una corrida del planificador **inserta filas** nuevas.
- **Agenda UTC de cinco minutos y clave UTC.** ``*/5 * * * *`` con clave
  ``cron:YYYYMMDDHH24MI`` calculada con ``now() at time zone 'utc'``.
- **Nombre e identidad.** El trabajo se llama ``latam-avanzar-simulacion`` y su
  ``username`` es el rol de migraciones (identidad confiable), nunca el login
  compartido del API: en Supabase el rol ``authenticator``/``api_app`` no agenda.
- **Activación explícita y confiable.** ``008_cron.sql`` no agenda nada al
  aplicarse; ``public.activar_cron_simulacion()`` exige identidad confiable y una
  simulación **ya inicializada** (``LAT03``), así que el trabajo no puede quedar
  corriendo sobre una base vacía. Repetirla actualiza el mismo ``jobid`` y no
  duplica trabajos.
- **Efecto real.** Si la imagen local trae ``pg_cron`` (la de Supabase lo trae),
  la prueba observa una corrida **del planificador** dentro de un límite acotado.
- **Trabajo ajeno y huso horario.** Un trabajo del mismo nombre agendado con
  **otra** identidad no se reescribe: la activación falla cerrada (``LAT07``) y
  se recupera desagendando por ``jobid``; la clave del cron se calcula en UTC
  explícito y no depende del ``TimeZone`` de la sesión.

La prueba no escribe en el árbol de trabajo: el contenedor es desechable
(``api/pruebas/cron_db/pg_local.py``). Las comprobaciones de contrato sobre los
archivos corren siempre; las de base se omiten con motivo explícito si no hay
Docker o la imagen local.
"""

from __future__ import annotations

import datetime
import json
import re
import time
import unittest
from pathlib import Path

from pg_local import (
    BASE,
    MIGRACION_CRON,
    MIGRACION_GENERADOR,
    MIGRACIONES_AVANCE,
    MIGRACIONES_BASE,
    MIGRACIONES_GENERADOR,
    MIGRACIONES_PREVIAS,
    SUPERUSUARIO,
    PostgresCron,
)

RAIZ_API = Path(__file__).resolve().parents[2]
RUTA_MIGRACION = RAIZ_API / "migraciones" / MIGRACION_CRON
RUTA_DOC = RAIZ_API / "datos" / "CRON.md"

TRABAJO = "latam-avanzar-simulacion"
AGENDA = "*/5 * * * *"
SIM = "SIM-PILOTO-2026"
#: El comando agendado, carácter por carácter: la misma entrada que el manual.
COMANDO = (
    "select public.avanzar_simulacion_generador(1, 'cron:' || "
    "to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')"
)

SQLSTATE_PERMISO = "42501"
SQLSTATE_NO_INICIALIZADA = "LAT03"
SQLSTATE_SIN_CRON = "LAT06"
SQLSTATE_INTEGRIDAD = "LAT07"

#: Semilla mínima y sintética: la prueba es de la agenda, no de la paridad de
#: datos (T04–T09). Su ventana de 2 h deja 24 intervalos de 5 minutos, así que el
#: reloj sigue ``EN_CURSO`` después de una corrida real.
SQL_SEMILLA = """
begin;
insert into public.vuelo values (
    'VUE-0001', '2026-07-01', 'SCL', 'LIM',
    '2026-07-01T15:00:00Z', '2026-07-01T15:10:00Z',
    '2026-07-01T19:00:00Z', '2026-07-01T19:05:00Z', 10, 5, 2);
insert into public.equipaje values (
    'BAG-000001', 'VUE-0001', null, '2026-07-01T15:30:00Z', 60, 20.5, 'BODEGA');
insert into public.nodo values
    ('SCL01', 'SCL', 'Check-in', 0, 0),
    ('SCL02', 'SCL', 'Faja', 100, 0),
    ('LIM01', 'LIM', 'Entrega', 0, 0);
-- El generador vivo (``010``) exige al menos una arista disponible: sin ella
-- falla cerrado con ``LAT06`` y la corrida del cron no podría crecer.
insert into public.conexion values
    ('CON-0001', 'SCL01', 'SCL02', 100, 5, true);
insert into public.evento_escaneo values
    ('EVT-0000001', 'BAG-000001', 'VUE-0001', 'SCL01', 'SCL', 'CHECKIN',
     '2026-07-01T15:57:00Z', 'QR', 'CONFIRMADO'),
    ('EVT-0000002', 'BAG-000001', 'VUE-0001', 'SCL02', 'SCL', 'INGRESO_FAJA',
     '2026-07-01T17:57:00Z', 'BLE', 'CONFIRMADO');
insert into public.caso_busqueda values (
    'CAS-0001', 'BAG-000001', 'VUE-0001', '2026-07-01T16:40:00Z', 'SCL',
    'CARGA_SIN_ESCANEO', 'SCL01', 'SCL02', 'ABIERTO');
insert into public.alerta values (
    'ALT-00001', 'CAS-0001', 'BAG-000001', 'VUE-0001', '2026-07-01T16:40:00Z',
    'SCL', 'CARGA_SIN_ESCANEO', 'SCL01', 'SCL02', 'ALTA',
    'PENDIENTE_REVISION', 'CARGA_SIN_ESCANEO');
commit;
"""

#: Roles que el proyecto Supabase ya tiene y que aquí se reproducen sin red.
SQL_ROLES = """
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'anon') then
        create role anon nologin;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'authenticated') then
        create role authenticated nologin;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'service_role') then
        create role service_role nologin bypassrls;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'api_login') then
        create role api_login login;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'cron_login') then
        create role cron_login login;
    end if;
end
$$;
grant api_app to api_login;
grant service_role to cron_login;
grant usage on schema public to anon, authenticated, service_role;
-- El trabajo ajeno de la prueba se agenda de verdad con otra identidad, como lo
-- haría un operador a mano: `api_login` recibe lo mismo que Supabase concede al
-- rol de migraciones para agendar. No toca la guarda de la activación, que solo
-- comprueba la identidad de sesión.
grant usage on schema cron to api_login;
grant execute on function cron.schedule(text, text, text) to api_login;
-- El rol de migraciones necesita poder cambiar de identidad de sesión en esta
-- base desechable para probar la guarda de la activación con el login del API.
grant api_login, cron_login to postgres;
"""

SELECTOR_ESTADO = (
    "select paso || '|' || extract(epoch from reloj_utc)::bigint::text "
    f"from public.simulacion where simulacion_id = '{SIM}';"
)
#: Reloj vivo del generador retrasado una hora respecto de ``now()``: la
#: siguiente llamada materializa franjas nuevas (vuelos, maletas, escaneos) en
#: lugar de responder cero. Es estado operativo (``generador_estado``), no
#: semilla: lo escribe el rol de migraciones, nunca el API.
SQL_RELOJ_VIVO = f"""
insert into public.generador_estado (simulacion_id, ancla_utc, reloj_utc, paso)
select '{SIM}',
       date_bin('5 minutes', now(), '2000-01-01T00:00:00Z'::timestamptz)
           - interval '60 minutes',
       date_bin('5 minutes', now(), '2000-01-01T00:00:00Z'::timestamptz)
           - interval '60 minutes',
       0
on conflict (simulacion_id) do update
   set ancla_utc = excluded.ancla_utc,
       reloj_utc = excluded.reloj_utc,
       paso = excluded.paso;
"""
#: Filas realmente insertadas por el generador en cada tabla marcada.
CONTEO_GENERADO = {
    tabla: (
        f"select count(*) from public.{tabla} "
        "where origen_generacion = 'GENERADOR';"
    )
    for tabla in (
        "vuelo",
        "equipaje",
        "evento_escaneo",
        "incidencia",
        "caso_busqueda",
        "alerta",
    )
}
#: Filas de la semilla: deben quedar iguales antes y después de generar.
CONTEO_SEMILLA = {
    tabla: (
        f"select count(*) from public.{tabla} "
        "where origen_generacion = 'SEMILLA';"
    )
    for tabla in (
        "vuelo",
        "equipaje",
        "evento_escaneo",
        "incidencia",
        "caso_busqueda",
        "alerta",
    )
}
CONTEO_VERDAD = "select count(*) from interno.verdad_simulacion;"
CONTEO_EJECUCIONES = "select count(*) from public.simulacion_ejecucion;"
CONTEO_TRABAJOS = (
    f"select count(*) from cron.job where jobname = '{TRABAJO}';"
)
TRABAJO_SQL = (
    "select jobid || '|' || schedule || '|' || database || '|' || username || "
    f"'|' || active::text || '|' || command from cron.job where jobname = '{TRABAJO}';"
)

CLAIMS_OPERADOR = {
    "sub": "3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f",
    "app_metadata": {"rol": "operador", "aeropuerto": "SCL"},
}

#: Bases desechables del contrato de crecimiento (una por entrada). La generación
#: es determinista por franja: dos llamadas sobre la misma ventana no insertan
#: filas, así que cada entrada estrena su base.
BASE_MANUAL = "latam_cron_manual"
BASE_CRON = "latam_cron_entrada"


def _claims(claims: dict | None) -> str:
    carga = "" if claims is None else json.dumps(
        claims, separators=(",", ":"), ensure_ascii=False
    )
    return (
        "do $claims$ begin perform set_config('request.jwt.claims', "
        f"$json${carga}$json$, true); end $claims$;"
    )


def sqlstate(salida: str) -> str:
    """Extrae el SQLSTATE de un error de psql con ``VERBOSITY verbose``."""
    coincidencia = re.search(r"ERROR:\s+([0-9A-Z]{5}):", salida)
    return coincidencia.group(1) if coincidencia else ""


# -- Contrato estático: los archivos, sin base de datos --------------------


class PruebasContratoDeLaAgenda(unittest.TestCase):
    """Lo que debe decir la migración y su documentación (siempre ejecutable)."""

    def texto(self) -> str:
        self.assertTrue(
            RUTA_MIGRACION.is_file(),
            f"falta la migración {RUTA_MIGRACION}",
        )
        return RUTA_MIGRACION.read_text(encoding="utf-8")

    def test_el_trabajo_tiene_nombre_y_agenda_utc_de_cinco_minutos(self):
        texto = self.texto()
        self.assertIn(f"'{TRABAJO}'", texto)
        self.assertIn(f"'{AGENDA}'", texto)

    def test_el_comando_es_la_misma_funcion_con_origen_cron(self):
        texto = self.texto()
        # El literal del comando, con espacios flexibles: la misma entrada del
        # manual (el generador vivo), un paso, clave UTC de minuto y origen CRON.
        patron = (
            r"select\s+public\.avanzar_simulacion_generador\(\s*1\s*,\s*"
            r"'cron:'\s*\|\|\s*to_char\(\s*now\(\)\s+at\s+time\s+zone\s+'utc'\s*,"
            r"\s*'YYYYMMDDHH24MI'\s*\)\s*,\s*'CRON'\s*\)"
        )
        self.assertRegex(texto, patron)
        self.assertIn(COMANDO, " ".join(texto.split()))
        self.assertIn(
            "public.avanzar_simulacion_generador",
            " ".join(texto.split()),
            "la agenda debe nombrar la entrada real: el generador vivo",
        )

    def test_no_duplica_la_logica_del_avance(self):
        texto = self.texto()
        self.assertIsNone(
            re.search(
                r"create\s+(or\s+replace\s+)?function\s+public\.avanzar_simulacion",
                texto,
                re.IGNORECASE,
            ),
            "la agenda no redefine el avance: usa la función de 004",
        )
        self.assertIsNone(
            re.search(
                r"create\s+(or\s+replace\s+)?function\s+"
                r"public\.avanzar_simulacion_generador",
                texto,
                re.IGNORECASE,
            ),
            "la agenda no redefine el generador: usa la función de 010",
        )
        self.assertEqual(texto.count("cron.schedule("), 1)

    def test_la_activacion_es_explicita_confiable_y_condicionada(self):
        texto = self.texto()
        self.assertRegex(
            texto,
            r"create\s+or\s+replace\s+function\s+public\.activar_cron_simulacion\(\s*\)",
        )
        self.assertIn("public.sesion_confiable()", texto)
        self.assertIn(SQLSTATE_PERMISO, texto)
        self.assertIn(SQLSTATE_NO_INICIALIZADA, texto)
        self.assertIn(f"'{SIM}'", texto)
        self.assertIn("from public.simulacion", texto)
        self.assertRegex(texto, r"from\s+public\.simulacion\s+where\s+simulacion_id")

    def test_el_api_no_puede_activar_ni_hacerse_pasar_por_planificador(self):
        texto = self.texto()
        self.assertIn(
            "revoke all on function public.activar_cron_simulacion() from api_app",
            texto,
        )
        self.assertIn("cron_identidad_confiable", texto)
        self.assertIn(SQLSTATE_INTEGRIDAD, texto)

    def test_la_migracion_declara_el_requisito_de_pg_cron(self):
        texto = self.texto()
        self.assertIn(SQLSTATE_SIN_CRON, texto)
        self.assertIn("cron.job", texto)
        self.assertIn("pg_cron", texto)

    def test_la_documentacion_explica_la_activacion_y_el_riesgo(self):
        self.assertTrue(RUTA_DOC.is_file(), f"falta la documentación {RUTA_DOC}")
        doc = RUTA_DOC.read_text(encoding="utf-8")
        self.assertIn("select public.activar_cron_simulacion();", doc)
        self.assertIn("pg_cron", doc)
        self.assertIn("cron.database_name", doc)
        self.assertIn("authenticator", doc)
        self.assertIn(AGENDA, doc)

    def test_un_trabajo_ajeno_se_documenta_como_fallo_cerrado(self):
        """La migración y su página describen el desenlace real, no el deseado.

        En pg_cron 1.6.4 la unicidad de ``cron.job`` es por
        ``(jobname, username)``: un trabajo previo con el mismo nombre y **otra**
        identidad no se reescribe. La activación agrega su propia fila, la
        verificación de unicidad falla cerrada (``LAT07``) y el trabajo ajeno
        queda intacto; la recuperación es desagendar **por ``jobid``** como su
        ``username`` o como superusuario. Se prohíbe documentar el desenlace
        anterior ("lo vuelve a agendar con la del dueño"), que no ocurre.
        """
        migracion = " ".join(self.texto().split())
        crudo = RUTA_DOC.read_text(encoding="utf-8")
        doc = " ".join(crudo.split())

        for nombre, texto in (
            (RUTA_MIGRACION.name, migracion),
            (RUTA_DOC.name, doc),
        ):
            with self.subTest(archivo=nombre):
                self.assertIn("(jobname, username)", texto)
                self.assertIn("unschedule(<jobid>)", texto)
                self.assertIn(SQLSTATE_INTEGRIDAD, texto)
                self.assertNotIn("vuelve a agendar", texto)

        # Fragmento suelto que quedó sin sangría en la lista de §9.
        self.assertNotIn("\ndel API;", crudo)


# -- Base desechable con pg_cron real --------------------------------------

pg = PostgresCron()
_error_preparacion: str | None = None
_omitida_base: str | None = None
BASE_SIN_CRON = "latam_cron_sin_pg_cron"


def _preparar_entrada(base: str) -> None:
    """Base desechable con la cadena de avance, la semilla y el reloj vivo.

    Se aplica ``001``–``004`` y ``010`` (la entrada de generación) y **no**
    ``008``: estas bases prueban los dos disparadores, no la agenda. El reloj
    vivo arranca una hora atrás para que la primera llamada materialice filas.
    """

    pg.crear_base(base)
    aplicadas = pg.aplicar_migraciones(MIGRACIONES_PREVIAS, base=base)
    for nombre, resultado in aplicadas.items():
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
            )
    for paso in (
        SQL_SEMILLA,
        "select public.inicializar_simulacion();",
        SQL_RELOJ_VIVO,
    ):
        resultado = pg.psql(paso, base=base)
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la preparación de {base} falló: {resultado.error.strip()}"
            )


def setUpModule() -> None:  # noqa: N802 (nombre que exige unittest)
    global _error_preparacion, _omitida_base
    try:
        pg.iniciar()
        extension = pg.psql("create extension if not exists pg_cron;")
        if extension.codigo != 0:
            raise RuntimeError(
                "la imagen local no pudo crear pg_cron: "
                f"{extension.error.strip()}"
            )
        version = pg.escalar(
            "select extversion from pg_extension where extname = 'pg_cron';"
        )
        if not version:
            raise RuntimeError("pg_cron no quedó instalado en la base desechable")

        # 001 crea `api_app`; después se reproducen los roles del proyecto y,
        # por último, la cadena de avance. Así 004 concede a `service_role`.
        base = pg.aplicar_migraciones(MIGRACIONES_BASE)
        for nombre, resultado in base.items():
            if resultado.codigo != 0:
                raise RuntimeError(
                    f"la migración {nombre} falló: {resultado.error.strip()}"
                )

        roles = pg.psql(SQL_ROLES, usuario=SUPERUSUARIO)
        if roles.codigo != 0:
            raise RuntimeError(f"la preparación de roles falló: {roles.error.strip()}")

        aplicadas = pg.aplicar_migraciones(MIGRACIONES_AVANCE)
        for nombre, resultado in aplicadas.items():
            if resultado.codigo != 0:
                raise RuntimeError(
                    f"la migración {nombre} falló: {resultado.error.strip()}"
                )

        # La entrada agendada es la del generador vivo: `010` antes de la agenda.
        generador = pg.aplicar_migraciones((MIGRACION_GENERADOR,))
        if generador[MIGRACION_GENERADOR].codigo != 0:
            raise RuntimeError(
                f"la migración {MIGRACION_GENERADOR} no se pudo aplicar: "
                f"{generador[MIGRACION_GENERADOR].error.strip()}"
            )

        agenda = pg.aplicar_migraciones((MIGRACION_CRON,))
        if agenda[MIGRACION_CRON].codigo != 0:
            raise RuntimeError(
                f"la migración {MIGRACION_CRON} no se pudo aplicar: "
                f"{agenda[MIGRACION_CRON].error.strip()}"
            )

        cargada = pg.psql(SQL_SEMILLA)
        if cargada.codigo != 0:
            raise RuntimeError(f"la carga de la semilla falló: {cargada.error.strip()}")

        inicializada = pg.psql("select public.inicializar_simulacion();")
        if inicializada.codigo != 0:
            raise RuntimeError(
                f"la inicialización de la simulación falló: "
                f"{inicializada.error.strip()}"
            )

        # El reloj vivo arranca una hora atrás para que las corridas de la prueba
        # materialicen operación nueva en lugar de responder cero.
        vivo = pg.psql(SQL_RELOJ_VIVO)
        if vivo.codigo != 0:
            raise RuntimeError(
                f"no se pudo preparar el reloj vivo: {vivo.error.strip()}"
            )

        # Base sin pg_cron: prueba que la migración falla cerrada y no deja
        # objetos cuando el planificador no está disponible.
        pg.crear_base(BASE_SIN_CRON)
        previas = pg.aplicar_migraciones(MIGRACIONES_PREVIAS, base=BASE_SIN_CRON)
        for nombre, resultado in previas.items():
            if resultado.codigo != 0:
                raise RuntimeError(
                    f"la migración {nombre} falló en {BASE_SIN_CRON}: "
                    f"{resultado.error.strip()}"
                )

        # Una base desechable por entrada del contrato de crecimiento: la
        # generación es determinista por franja y cada entrada estrena ventana.
        for base in (BASE_MANUAL, BASE_CRON):
            _preparar_entrada(base)
    except unittest.SkipTest as omitida:
        # Sin Docker o sin la imagen local no es un fallo del comportamiento
        # probado: se omiten **solo** las pruebas que necesitan la base, con su
        # motivo, y el contrato estático (`PruebasContratoDeLaAgenda`) sigue
        # corriendo. Por eso no se propaga desde `setUpModule`, que omitiría el
        # módulo entero, ni se convierte en fallo como antes.
        _omitida_base = str(omitida) or "sin Docker o sin la imagen local"
        pg.detener()
    except Exception as error:  # noqa: BLE001 - se reporta como fallo, no como error
        _error_preparacion = f"no se pudo preparar la base desechable: {error}"
        pg.detener()


def tearDownModule() -> None:  # noqa: N802
    pg.detener()


class AgendaBase(unittest.TestCase):
    """Acceso compartido al Postgres desechable con pg_cron real."""

    pg = pg

    def setUp(self) -> None:
        if _omitida_base:
            self.skipTest(_omitida_base)
        if _error_preparacion:
            self.fail(_error_preparacion)

    # -- utilidades ------------------------------------------------------
    def psql_ok(self, sql: str, base: str = BASE, usuario: str = "postgres") -> str:
        resultado = self.pg.psql(sql, base=base, usuario=usuario)
        if resultado.codigo != 0:
            self.fail(f"la sentencia debía aceptarse: {resultado.error.strip()}")
        return resultado.salida

    def rechazo(
        self, sql: str, base: str = BASE, usuario: str = "postgres"
    ) -> str:
        """Ejecuta ``sql`` esperando un error y devuelve su salida verbosa."""
        resultado = self.pg.psql(
            "\\set VERBOSITY verbose\n" + sql, base=base, usuario=usuario
        )
        self.assertNotEqual(
            resultado.codigo, 0, "la sentencia debía rechazarse y se aceptó"
        )
        return resultado.error

    def trabajos(self) -> int:
        return int(self.pg.escalar(CONTEO_TRABAJOS))

    def trabajo(self) -> dict:
        filas = self.pg.filas(TRABAJO_SQL)
        self.assertEqual(len(filas), 1, f"se esperaba un solo trabajo: {filas}")
        jobid, agenda, base, usuario, activo, comando = filas[0].split("|", 5)
        return {
            "jobid": int(jobid),
            "agenda": agenda,
            "base": base,
            "usuario": usuario,
            "activo": activo,
            "comando": comando,
        }

    def estado(self) -> tuple[int, int]:
        paso, reloj = self.pg.escalar(SELECTOR_ESTADO).split("|")
        return int(paso), int(reloj)

    def ejecuciones(self) -> int:
        return int(self.pg.escalar(CONTEO_EJECUCIONES))

    def conteos_generados(self) -> dict[str, int]:
        """Filas realmente insertadas por el generador, por tabla."""

        return self.conteos(BASE, CONTEO_GENERADO)

    def conteos_semilla(self) -> dict[str, int]:
        """Filas de la semilla más ``interno.verdad_simulacion`` (no cambian)."""

        return self.conteos(BASE, CONTEO_SEMILLA)

    def conteos(self, base: str, consultas: dict[str, str]) -> dict[str, int]:
        """Diccionario ``tabla -> conteo`` leído como propietario de ``base``."""

        return {
            tabla: int(self.pg.escalar(sql, base=base))
            for tabla, sql in consultas.items()
        }

    def assert_en_base(self, base: str) -> None:
        """La base de la prueba existe y tiene la simulación inicializada."""

        self.assertEqual(
            self.pg.escalar(
                f"select count(*) from public.simulacion where simulacion_id = '{SIM}';",
                base=base,
            ),
            "1",
            f"la base {base} no está preparada",
        )

    def retroceder_reloj_vivo(self, minutos: int = 30) -> None:
        """Reancla la ventana viva: la próxima llamada materializa franjas."""

        self.psql_ok(
            "\n".join([
                "insert into public.generador_estado "
                "(simulacion_id, ancla_utc, reloj_utc, paso)",
                f"select '{SIM}',",
                "       date_bin('5 minutes', now(), "
                "'2000-01-01T00:00:00Z'::timestamptz)",
                f"           - interval '{int(minutos)} minutes',",
                "       date_bin('5 minutes', now(), "
                "'2000-01-01T00:00:00Z'::timestamptz)",
                f"           - interval '{int(minutos)} minutes',",
                "       0",
                "on conflict (simulacion_id) do update",
                "   set ancla_utc = excluded.ancla_utc,",
                "       reloj_utc = excluded.reloj_utc,",
                "       paso = excluded.paso;",
            ])
        )


class PruebasActivacion(AgendaBase):
    """Activación explícita, idempotente y con identidad confiable."""

    def test_la_migracion_aplicada_no_agenda_nada_por_si_sola(self):
        if self.trabajos():
            self.psql_ok(f"select cron.unschedule('{TRABAJO}');")
        self.assertEqual(self.trabajos(), 0)

        aplicada = self.pg.aplicar_migraciones((MIGRACION_CRON,))
        self.assertEqual(
            aplicada[MIGRACION_CRON].codigo,
            0,
            f"reejecutar la migración debía ser seguro: "
            f"{aplicada[MIGRACION_CRON].error.strip()}",
        )
        self.assertEqual(
            self.trabajos(), 0,
            "la migración no agenda: la activación es explícita y posterior",
        )

        self.psql_ok("select public.activar_cron_simulacion();")
        self.assertEqual(self.trabajos(), 1)

    def test_el_trabajo_queda_con_la_identidad_y_la_agenda_pactadas(self):
        self.psql_ok("select public.activar_cron_simulacion();")
        trabajo = self.trabajo()

        self.assertEqual(trabajo["agenda"], AGENDA)
        self.assertEqual(trabajo["base"], BASE)
        self.assertEqual(trabajo["comando"], COMANDO)
        self.assertEqual(trabajo["activo"], "true")

        # Identidad de planificador: confiable y separada de los logins del
        # API. En Supabase el rol de migraciones es miembro de muchos roles
        # (incluido `api_app`): lo que importa es que el trabajo no quede a
        # nombre del login compartido ni del rol del proceso web.
        self.assertNotIn(
            trabajo["usuario"],
            {"api_app", "authenticator", "anon", "authenticated"},
        )
        self.assertEqual(
            self.pg.escalar(
                "select public.cron_identidad_confiable("
                f"'{trabajo['usuario']}')::text;"
            ),
            "true",
        )
        self.assertNotEqual(trabajo["usuario"], "api_app")

    def test_repetir_la_activacion_no_duplica_el_trabajo(self):
        primera = json.loads(self.psql_ok("select public.activar_cron_simulacion()::text;"))
        segunda = json.loads(self.psql_ok("select public.activar_cron_simulacion()::text;"))

        self.assertEqual(self.trabajos(), 1)
        self.assertEqual(primera["jobid"], segunda["jobid"])
        self.assertEqual(segunda["trabajo"], TRABAJO)
        self.assertFalse(segunda["creado"])

    def test_la_activacion_exige_la_simulacion_inicializada(self):
        trabajos_antes = self.trabajos()
        # ``010`` ata ``generador_estado`` a ``public.simulacion``: para simular
        # una base sin inicializar hay que retirar también el estado del reloj vivo
        # (todo dentro de la transacción revertida).
        error = self.rechazo("\n".join([
            "begin;",
            "delete from public.simulacion_ejecucion;",
            "delete from public.generador_estado;",
            "delete from public.simulacion;",
            "select public.activar_cron_simulacion();",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(error), SQLSTATE_NO_INICIALIZADA)
        self.assertIn("no está inicializada", error)
        self.assertEqual(self.trabajos(), trabajos_antes)
        # La simulación sigue ahí: el rechazo no dejó estado.
        self.assertEqual(len(self.pg.filas(SELECTOR_ESTADO)), 1)

    def test_el_comando_del_cron_no_avanza_sobre_una_base_sin_simulacion(self):
        ejecuciones_antes = self.ejecuciones()
        paso_antes, _ = self.estado()
        error = self.rechazo("\n".join([
            "begin;",
            "delete from public.simulacion_ejecucion;",
            "delete from public.generador_estado;",
            "delete from public.simulacion;",
            COMANDO + ";",
            "rollback;",
        ]))
        self.assertEqual(sqlstate(error), SQLSTATE_NO_INICIALIZADA)
        self.assertIn("no está inicializada", error)
        # El rechazo no dejó estado: ni ejecuciones nuevas ni reloj movido.
        self.assertEqual(self.ejecuciones(), ejecuciones_antes)
        self.assertEqual(self.estado()[0], paso_antes)

    def test_el_login_del_api_no_activa_la_agenda(self):
        trabajos_antes = self.trabajos()
        # `SET SESSION AUTHORIZATION` (la identidad de sesión real que mira la
        # guarda) solo lo puede hacer un superusuario: por eso esta prueba entra
        # con el superusuario de la imagen y cambia la identidad a la del API.
        error = self.rechazo("\n".join([
            "begin;",
            # Defensa en profundidad: aunque una concesión equivocada diera
            # EXECUTE al API, la guarda de identidad rechaza igual.
            "grant execute on function public.activar_cron_simulacion() to api_login;",
            "set session authorization api_login;",
            "select public.activar_cron_simulacion();",
            "rollback;",
        ]), usuario=SUPERUSUARIO)
        self.assertEqual(sqlstate(error), SQLSTATE_PERMISO)
        self.assertIn("identidad de sesión confiable", error)
        self.assertEqual(self.trabajos(), trabajos_antes)

    def test_el_api_no_tiene_privilegio_sobre_la_activacion(self):
        privilegios = self.pg.filas(
            "select r || '|' || has_function_privilege("
            "r, 'public.activar_cron_simulacion()', 'EXECUTE')::text "
            "from unnest(array['api_app', 'anon', 'authenticated']) as r;"
        )
        self.assertEqual(
            privilegios,
            ["api_app|false", "anon|false", "authenticated|false"],
        )

    def test_la_identidad_del_trabajo_se_evalua_aparte_del_api(self):
        esperado = {
            "postgres": "true",
            "service_role": "true",
            "api_app": "false",
            "api_login": "false",
            "anon": "false",
            "authenticated": "false",
            "authenticator": "false",
            "rol_inexistente": "false",
        }
        for rol, valor in esperado.items():
            with self.subTest(rol=rol):
                self.assertEqual(
                    self.pg.escalar(
                        f"select public.cron_identidad_confiable('{rol}')::text;"
                    ),
                    valor,
                )

    def test_la_migracion_falla_sin_pg_cron_y_no_deja_objetos(self):
        sql = "\\set VERBOSITY verbose\n" + RUTA_MIGRACION.read_text(encoding="utf-8")
        resultado = self.pg.psql(sql, base=BASE_SIN_CRON)

        self.assertNotEqual(resultado.codigo, 0, "sin pg_cron la migración no se aplica")
        self.assertEqual(sqlstate(resultado.error), SQLSTATE_SIN_CRON)
        self.assertIn("pg_cron", resultado.error)
        # Atómica: no quedó la función de activación ni el helper de identidad.
        restos = self.pg.filas(
            "select oid::regprocedure::text from pg_proc "
            "where proname in ('activar_cron_simulacion', 'cron_identidad_confiable');",
            base=BASE_SIN_CRON,
        )
        self.assertEqual(restos, [])

    def test_la_clave_del_cron_no_depende_del_huso_de_la_sesion(self):
        """Regresión: la clave es UTC explícito, no el `TimeZone` de la sesión.

        El comando del trabajo calcula la clave con `now() at time zone 'utc'`.
        Se ejecuta el comando real dentro de una transacción con la sesión en
        `Pacific/Kiritimati` (UTC+14) y la clave registrada tiene que ser el
        minuto **UTC** del reloj, el mismo que calcula Python desde `epoch`.
        La variante ingenua (sin `at time zone 'utc'`) sí cambiaría de minuto:
        por eso el literal del comando lo exige.
        """
        salida = self.psql_ok("\n".join([
            "begin;",
            "set local timezone = 'Pacific/Kiritimati';",
            "select 'epoch|' || extract(epoch from now())::bigint::text;",
            "select 'ingenuo|' || to_char(now(), 'YYYYMMDDHH24MI');",
            "delete from public.simulacion_ejecucion;",
            COMANDO + ";",
            "select 'clave|' || clave_idempotencia from public.simulacion_ejecucion "
            "where origen = 'CRON';",
            "rollback;",
        ]))
        valores: dict[str, str] = {}
        for linea in salida.splitlines():
            etiqueta, separador, valor = linea.partition("|")
            if separador and etiqueta in {"epoch", "ingenuo", "clave"}:
                valores[etiqueta] = valor
        self.assertEqual(sorted(valores), ["clave", "epoch", "ingenuo"], salida)

        minuto_utc = datetime.datetime.fromtimestamp(
            int(valores["epoch"]), datetime.UTC
        ).strftime("%Y%m%d%H%M")
        self.assertEqual(valores["clave"], f"cron:{minuto_utc}")
        self.assertNotEqual(
            valores["ingenuo"],
            minuto_utc,
            "la sesión en UTC+14 debía mover el minuto local respecto del UTC",
        )

    def test_un_trabajo_ajeno_con_el_mismo_nombre_queda_intacto_tras_el_rechazo(self):
        """Regresión: pg_cron 1.6.4 indexa `cron.job` por (jobname, username).

        Un trabajo agendado a mano con otra identidad y el nombre pactado **no**
        se reescribe: `cron.schedule` agrega una segunda fila, la verificación
        de unicidad cuenta dos y `LAT07` revierte la fila propia. El trabajo
        ajeno queda como única fila, con su `username`; la recuperación es
        desagendarlo por `jobid` como superusuario (por nombre no se alcanza).
        """
        # Solo las filas de la identidad de migraciones: `unschedule('<nombre>')`
        # no alcanza un trabajo agendado con otra identidad.
        for propio in self.pg.filas(
            "select jobid from cron.job "
            f"where jobname = '{TRABAJO}' and username = current_user;"
        ):
            self.psql_ok(f"select cron.unschedule({propio});")

        # El trabajo ajeno se agenda **de verdad** con otra identidad (el login
        # del API), no con un INSERT de prueba: así pg_cron lo conoce y la
        # recuperación por `jobid` es la que haría un operador.
        ajeno = self.pg.escalar(
            "\n".join([
                "set session authorization api_login;",
                f"select cron.schedule('{TRABAJO}', '{AGENDA}', 'select 1')::text;",
            ]),
            usuario=SUPERUSUARIO,
        )
        self.assertRegex(ajeno, r"^\d+$")
        filtrar = (
            "select jobid || '|' || username || '|' || command from cron.job "
            f"where jobname = '{TRABAJO}' order by jobid;"
        )
        try:
            error = self.rechazo("select public.activar_cron_simulacion();")
            self.assertEqual(sqlstate(error), SQLSTATE_INTEGRIDAD, error)

            # Exactamente un trabajo: el ajeno, con su identidad y su comando.
            filas = self.pg.filas(filtrar, usuario=SUPERUSUARIO)
            self.assertEqual(filas, [f"{ajeno}|api_login|select 1"])
            self.assertEqual(self.trabajos(), 1)

            # Recuperación documentada: desagendar por `jobid` como superusuario.
            self.assertEqual(
                self.pg.escalar(
                    f"select cron.unschedule({ajeno})::text;",
                    usuario=SUPERUSUARIO,
                ),
                "true",
            )
            self.assertEqual(self.pg.filas(filtrar, usuario=SUPERUSUARIO), [])

            # Y desde la sesión de migraciones la activación vuelve a dejar un
            # único trabajo, ahora con identidad confiable.
            activada = json.loads(
                self.psql_ok("select public.activar_cron_simulacion()::text;")
            )
            self.assertNotIn(
                activada["usuario"], {"api_login", "api_app", "authenticator"}
            )
            self.assertEqual(self.trabajos(), 1)
        finally:
            # Estado limpio aunque falle una aserción: se desagenda solo la fila
            # ajena que quede, nunca el trabajo propio ya activado.
            restantes = self.pg.filas(
                "select jobid from cron.job "
                f"where jobname = '{TRABAJO}' and username = 'api_login';",
                usuario=SUPERUSUARIO,
            )
            for restante in restantes:
                self.pg.escalar(
                    f"select cron.unschedule({restante})::text;",
                    usuario=SUPERUSUARIO,
                )

    def test_el_manual_y_el_cron_comparten_la_misma_entrada(self):
        sub = CLAIMS_OPERADOR["sub"]
        salida = self.psql_ok("\n".join([
            "begin;",
            "set session authorization api_login;",
            _claims(CLAIMS_OPERADOR),
            "select public.avanzar_simulacion_generador("
            f"1, 'manual:cron-db', 'MANUAL', '{sub}')::text;",
            "reset session authorization;",
            "set session authorization cron_login;",
            "select public.avanzar_simulacion_generador("
            "1, 'cron:202607011600', 'CRON')::text;",
            "reset session authorization;",
            "select origen || '|' || alcance from public.simulacion_ejecucion "
            "order by ejecucion_id;",
            "rollback;",
        ]), usuario=SUPERUSUARIO)
        datos = [linea for linea in salida.splitlines() if linea != ""]
        manual = json.loads(datos[0])
        cron = json.loads(datos[1])
        self.assertFalse(manual["idempotente"])
        self.assertFalse(cron["idempotente"])
        self.assertEqual(datos[2], f"MANUAL|{sub}")
        self.assertEqual(datos[3], "CRON|cron")
        # La misma entrada devuelve los ocho campos de §5.5.
        for datos_llamada in (manual, cron):
            self.assertEqual(set(datos_llamada), {
                "simulacion_id", "paso", "reloj_utc", "estado", "idempotente",
                "eventos_generados", "alertas_generadas", "proximo_paso_utc",
            })

    def test_el_manual_y_el_cron_insertan_filas_y_los_contadores_las_reflejan(
        self,
    ):
        """Bases propias: cada entrada materializa su primera ventana viva.

        La generación es determinista por franja: dos llamadas sobre la **misma**
        ventana no insertan filas (el reloj vivo no retrocede). Por eso este
        contrato se prueba en dos bases desechables recién preparadas —una por
        entrada—: un avance manual del operador y la corrida del cron —la misma
        sentencia que agenda ``008_cron.sql``—. En los dos casos los contadores
        de la respuesta igualan las filas realmente insertadas y las filas de la
        semilla quedan iguales.
        """
        for nombre, base, script in (
            ("manual", BASE_MANUAL, self._llamada_manual()),
            ("cron", BASE_CRON, self._llamada_cron()),
        ):
            with self.subTest(entrada=nombre):
                self.assert_en_base(base)
                generado_antes = self.conteos(base, CONTEO_GENERADO)
                semilla_antes = self.conteos(base, CONTEO_SEMILLA)
                verdad_antes = int(self.pg.escalar(CONTEO_VERDAD, base=base))

                salida = self.psql_ok(script, base=base, usuario=SUPERUSUARIO)
                datos = json.loads(salida.strip().splitlines()[0])
                generado_despues = self.conteos(base, CONTEO_GENERADO)

                self.assertEqual(set(datos), {
                    "simulacion_id", "paso", "reloj_utc", "estado",
                    "idempotente", "eventos_generados", "alertas_generadas",
                    "proximo_paso_utc",
                })
                self.assertEqual(
                    datos["eventos_generados"],
                    generado_despues["evento_escaneo"]
                    - generado_antes["evento_escaneo"],
                    f"{nombre}: eventos_generados = escaneos insertados",
                )
                self.assertEqual(
                    datos["alertas_generadas"],
                    generado_despues["alerta"] - generado_antes["alerta"],
                    f"{nombre}: alertas_generadas = alertas insertadas",
                )
                self.assertGreater(
                    datos["eventos_generados"], 0,
                    f"la entrada {nombre} debía insertar escaneos",
                )
                self.assertGreater(
                    generado_despues["vuelo"], generado_antes["vuelo"]
                )
                self.assertGreater(
                    generado_despues["equipaje"], generado_antes["equipaje"]
                )
                # La semilla y la verdad del simulador no se tocan.
                self.assertEqual(self.conteos(base, CONTEO_SEMILLA), semilla_antes)
                self.assertEqual(
                    int(self.pg.escalar(CONTEO_VERDAD, base=base)), verdad_antes
                )

    def _llamada_manual(self) -> str:
        """La entrada que usa la ruta HTTP: operador verificado, ``MANUAL``."""

        sub = CLAIMS_OPERADOR["sub"]
        return "\n".join([
            "begin;",
            "set session authorization api_login;",
            _claims(CLAIMS_OPERADOR),
            "select public.avanzar_simulacion_generador("
            f"1, 'manual:vivo', 'MANUAL', '{sub}')::text;",
            "commit;",
        ])

    def _llamada_cron(self) -> str:
        """La sentencia agendada, con la identidad confiable del planificador."""

        return "\n".join([
            "begin;",
            "set session authorization cron_login;",
            COMANDO + ";",
            "commit;",
        ])


class PruebasEjecucionReal(AgendaBase):
    """El planificador de pg_cron ejecuta el trabajo dentro de un límite acotado.

    La agenda pactada es de cinco minutos, que no se pueden esperar dentro de una
    prueba acotada: en la base **desechable** se acerca temporalmente la agenda
    del mismo ``jobid`` a cada minuto (``cron.alter_job``), se observa una corrida
    real y se restaura ``*/5 * * * *``. El comando, el nombre, la base y la
    identidad no cambian.
    """

    ESPERA_MAXIMA = 150

    def esperar_corrida(self, jobid: int, desde: int) -> dict:
        inicio = time.monotonic()
        while time.monotonic() - inicio < self.ESPERA_MAXIMA:
            filas = self.pg.filas(
                "select runid || '|' || status || '|' || username || '|' || "
                "database || '|' || coalesce(return_message, '') || '|' || "
                "to_char(start_time at time zone 'utc', 'YYYYMMDDHH24MI') "
                "from cron.job_run_details "
                f"where jobid = {jobid} and runid > {desde} "
                "order by runid;"
            )
            terminadas = [f for f in filas if f.split("|")[1] != "running"]
            if terminadas:
                runid, status, usuario, base, mensaje, minuto = terminadas[0].split("|", 5)
                return {
                    "runid": int(runid),
                    "status": status,
                    "usuario": usuario,
                    "base": base,
                    "mensaje": mensaje,
                    "minuto_utc": minuto,
                }
            time.sleep(2)
        self.fail(
            f"el planificador no ejecutó el trabajo {jobid} en "
            f"{self.ESPERA_MAXIMA}s; logs: {self.pg.logs()}"
        )

    def test_el_planificador_real_avanza_el_reloj_como_cron(self):
        semilla_antes = self.conteos_semilla()
        self.retroceder_reloj_vivo()
        generados_antes = self.conteos_generados()
        self.psql_ok("select public.activar_cron_simulacion();")
        trabajo = self.trabajo()
        paso_antes, reloj_antes = self.estado()
        corridas_antes = int(self.pg.escalar(
            f"select coalesce(max(runid), 0) from cron.job_run_details "
            f"where jobid = {trabajo['jobid']};"
        ))

        self.psql_ok(
            f"select cron.alter_job({trabajo['jobid']}, schedule => '* * * * *');"
        )
        try:
            corrida = self.esperar_corrida(trabajo["jobid"], corridas_antes)
        finally:
            self.psql_ok(
                f"select cron.alter_job({trabajo['jobid']}, schedule => '{AGENDA}');"
            )

        self.assertEqual(corrida["status"], "succeeded", corrida)
        # La corrida usó la identidad y la base del trabajo, no el login del API.
        self.assertEqual(corrida["usuario"], trabajo["usuario"])
        self.assertEqual(corrida["base"], BASE)

        # Timing/UTC: la clave que escribió la corrida es el minuto UTC de arranque
        # con el prefijo `cron:`; la agenda queda restaurada en cinco minutos.
        clave = self.pg.escalar(
            "select clave_idempotencia from public.simulacion_ejecucion "
            "where origen = 'CRON' order by ejecucion_id desc limit 1;"
        )
        self.assertEqual(clave, f"cron:{corrida['minuto_utc']}")
        self.assertEqual(self.trabajo()["agenda"], AGENDA)

        # Efecto: cada corrida real movió el reloj un intervalo de 5 minutos y
        # además insertó operación nueva: el generador vivo es la entrada real.
        corridas = int(self.pg.escalar(
            "select count(*) from cron.job_run_details "
            f"where jobid = {trabajo['jobid']} and runid > {corridas_antes} "
            "and status = 'succeeded';"
        ))
        self.assertGreaterEqual(corridas, 1)
        paso_despues, reloj_despues = self.estado()
        self.assertEqual(paso_despues - paso_antes, corridas)
        self.assertEqual(reloj_despues - reloj_antes, corridas * 300)
        self.assertGreaterEqual(self.ejecuciones(), 1)

        generados_despues = self.conteos_generados()
        self.assertGreater(
            generados_despues["evento_escaneo"],
            generados_antes["evento_escaneo"],
            "una corrida del cron debía insertar escaneos generados",
        )
        self.assertGreater(
            generados_despues["equipaje"], generados_antes["equipaje"]
        )
        self.assertEqual(self.conteos_semilla(), semilla_antes)


if __name__ == "__main__":
    unittest.main()
