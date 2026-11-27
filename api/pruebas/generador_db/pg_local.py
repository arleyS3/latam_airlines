"""Postgres local desechable para el generador vivo (T13/T14 · S8).

Reglas de la prueba:

- Solo Docker local: el contenedor arranca con ``--network none`` y sin puertos
  publicados, así que ninguna credencial ni servicio en la nube participa.
- El directorio ``api/migraciones`` se monta en solo lectura; la prueba nunca
  escribe en el árbol de trabajo (toda escritura ocurre dentro del contenedor).
- El contenedor se crea con ``--rm`` y se detiene al terminar el módulo, de modo
  que toda la base de datos es scratch descartable.
- Se crean **dos** bases idénticas en el mismo contenedor:

  ``latam_generador``
      el escenario completo: ``001``, ``002``, ``003`` y ``004``, los
      privilegios por defecto que simula el proyecto Supabase, objetos ajenos al
      piloto, la semilla real de ``datasets/`` y, al final,
      ``010_generador.sql``, ``015_detector_alertas.sql``, que reemplaza la
      entrada de generación para que deje de crear casos y alertas, y
      ``018_verdad_simulacion.sql``, que vuelve a reemplazarla para que escriba
      la verdad del simulador en ``interno.verdad_simulacion``;

  ``latam_generador_par``
      la misma secuencia, en otro par de bases, para comprobar que dos
      historias idénticas producen las mismas filas generadas (determinismo del
      paso) sin depender del orden físico del almacenamiento;

  ``latam_generador_libre``
      la misma secuencia, reservada a la prueba que **confirma** la generación
      para comparar la huella de la semilla desde otra sesión.

  ``latam_generador_tardia``
      la secuencia **sin** ``018``: ``001``–``004``, la semilla, ``010`` y
      ``015``, con operación real ya fabricada y alertas ya derivadas. Es la
      base que reproduce a la del piloto —generó antes de que existiera la
      migración de la verdad— y sobre la que el test aplica ``018``.

- Los privilegios por defecto se simulan **antes** de aplicar ``010``, para que
  la prueba compruebe que la migración retira de verdad los ``GRANT`` que
  Supabase concede a ``anon``, ``authenticated`` y ``service_role`` sobre las
  tablas y funciones nuevas.
- Si Docker o la imagen ``postgres:16-alpine`` no están disponibles, la prueba
  se omite con un motivo explícito: no se descarga ni se instala nada.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
DIR_MIGRACIONES = RAIZ_API / "migraciones"
MIGRACION_GENERADOR = DIR_MIGRACIONES / "010_generador.sql"
#: ``015`` reemplaza ``public.avanzar_simulacion_generador``: la generación deja
#: de crear casos y alertas y el detector las deriva del flujo de eventos. Se
#: aplica después de ``010`` porque la reemplaza y necesita su ``generador_estado``.
MIGRACION_DETECTOR = DIR_MIGRACIONES / "015_detector_alertas.sql"
#: ``018`` reemplaza otra vez ``public.avanzar_simulacion_generador``: la
#: generación escribe además la verdad del simulador por maleta. Se aplica
#: después de ``015`` porque parte de esa versión de la función.
MIGRACION_VERDAD = DIR_MIGRACIONES / "018_verdad_simulacion.sql"
MIGRACIONES_GENERADOR = (
    MIGRACION_GENERADOR.name, MIGRACION_DETECTOR.name, MIGRACION_VERDAD.name
)
MIGRACIONES_PREVIAS = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
    "004_simulacion.sql",
)
IMAGEN = "postgres:16-alpine"
BASE = "latam_generador"
BASE_PAR = "latam_generador_par"
#: Base propia para la prueba de semilla intacta: la generación se confirma y
#: la huella se lee desde otra sesión, así que el resto de las pruebas nunca la
#: usa y su estado no contamina a las demás.
BASE_LIBRE = "latam_generador_libre"
#: Base propia de la verdad retroactiva: generó con ``015`` **antes** de que
#: existiera ``018``, así que el test comprueba que el backfill no deja ninguna
#: maleta vieja sin etiqueta. El resto de las pruebas nunca la usa, de modo que
#: aplicar ``018`` sobre ella no altera el estado compartido.
BASE_TARDIA = "latam_generador_tardia"
USUARIO = "postgres"


class ErrorPostgres(RuntimeError):
    """Falla de la base desechable; no es un fallo de comportamiento probado."""


def _docker(*argumentos: str, entrada: str | None = None, timeout: int = 600):
    return subprocess.run(
        ["docker", *argumentos],
        input=entrada,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def docker_disponible() -> bool:
    """Docker operativo y la imagen ya presente en el equipo (nunca se descarga)."""
    if shutil.which("docker") is None:
        return False
    return _docker("image", "inspect", IMAGEN).returncode == 0


@dataclass(frozen=True)
class Resultado:
    codigo: int
    salida: str
    error: str


class PostgresLocal:
    """Un Postgres 16 efímero con dos bases scratch, aislado de red y del árbol."""

    def __init__(self) -> None:
        self.nombre = f"latam-generador-{uuid.uuid4().hex[:10]}"
        self._activo = False

    # -- ciclo de vida ---------------------------------------------------
    def iniciar(self) -> None:
        if not docker_disponible():
            raise unittest.SkipTest(
                f"sin Docker operativo o sin la imagen local {IMAGEN}: "
                "prueba de base desechable no disponible (no se instala nada)"
            )
        if not DIR_MIGRACIONES.is_dir():
            raise ErrorPostgres(f"falta el directorio de migraciones {DIR_MIGRACIONES}")
        proceso = _docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--name",
            self.nombre,
            "--network",
            "none",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e",
            f"POSTGRES_DB={BASE}",
            "-v",
            f"{DIR_MIGRACIONES}:/migraciones:ro",
            IMAGEN,
            "-c",
            "timezone=UTC",
            "-c",
            "fsync=off",
            "-c",
            "full_page_writes=off",
        )
        if proceso.returncode != 0:
            raise ErrorPostgres(
                f"no se pudo iniciar el postgres local: {proceso.stderr.strip()}"
            )
        self._activo = True
        self._esperar_listo()

    def _esperar_listo(self, limite: int = 90) -> None:
        # pg_isready responde durante el servidor temporal de initdb, antes de
        # que exista la base: solo una consulta real confirma que está lista.
        inicio = time.monotonic()
        while time.monotonic() - inicio < limite:
            listo = _docker(
                "exec", self.nombre, "psql", "-X", "-q", "-U", USUARIO, "-d", BASE,
                "-c", "select 1", timeout=20,
            )
            if listo.returncode == 0:
                return
            time.sleep(0.5)
        raise ErrorPostgres(f"el postgres local no respondió a tiempo: {self.logs()}")

    def logs(self) -> str:
        return _docker("logs", "--tail", "40", self.nombre).stderr

    def detener(self) -> None:
        if self._activo:
            _docker("stop", "--time", "2", self.nombre)
            self._activo = False

    # -- consultas -------------------------------------------------------
    def psql(
        self,
        sql: str | None = None,
        archivo: str | None = None,
        base: str = BASE,
        usuario: str = USUARIO,
    ) -> Resultado:
        argumentos = [
            "exec",
            "-i",
            "-e",
            "PGTZ=UTC",
            self.nombre,
            "psql",
            "-X",
            "-q",
            "-A",
            "-t",
            "-F",
            "|",
            "-U",
            usuario,
            "-d",
            base,
            "-v",
            "ON_ERROR_STOP=1",
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""))
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def crear_base(self, nombre: str) -> None:
        resultado = self.psql(f'create database "{nombre}";')
        if resultado.codigo != 0:
            raise ErrorPostgres(f"no se pudo crear la base {nombre}: {resultado.error.strip()}")

    def aplicar_migraciones(
        self, nombres: tuple[str, ...], base: str = BASE
    ) -> dict[str, Resultado]:
        """Aplica, en orden, las migraciones pedidas que existan en el directorio montado."""
        aplicadas: dict[str, Resultado] = {}
        for nombre in nombres:
            if not (DIR_MIGRACIONES / nombre).is_file():
                aplicadas[nombre] = Resultado(
                    1, "", f"falta la migración {DIR_MIGRACIONES / nombre}"
                )
                continue
            aplicadas[nombre] = self.psql(archivo=f"/migraciones/{nombre}", base=base)
        return aplicadas

    def simular_privilegios_por_defecto(self, base: str) -> Resultado:
        """Simula los privilegios por defecto del proyecto Supabase, sin tocarlo.

        Supabase concede por defecto a ``anon`` y ``authenticated`` privilegios
        sobre los objetos nuevos de ``public`` creados por el rol de migraciones
        (y a ``service_role`` en el ``public`` del proyecto). Aquí se reproducen
        esos roles y esos ``ALTER DEFAULT PRIVILEGES`` en la base desechable,
        **antes** de la migración nueva, para comprobar que la migración los
        retira de sus propios objetos sin tocar los ajenos. Ningún servicio real
        participa.
        """
        sql = f"""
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
            if not exists (select 1 from pg_roles where rolname = 'api_app') then
                create role api_app nologin;
            end if;
        end
        $$;
        grant usage on schema public to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant all on tables to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant all on sequences to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant execute on functions to anon, authenticated, service_role;
        """
        return self.psql(sql, base=base)

    def crear_objetos_ajenos(self, base: str) -> Resultado:
        """Objetos del proyecto fuera del piloto, con privilegios previos.

        La migración del generador no debe tocar sus privilegios: son la
        referencia de regresión para comprobar que las revocaciones son
        explícitas sobre los objetos nuevos y no de esquema completo.
        """
        sql = """
        create table public.objeto_ajeno (id integer);
        create sequence public.objeto_ajeno_seq;
        create function public.funcion_ajena() returns integer
        language sql immutable as $$ select 1 $$;
        grant all on public.objeto_ajeno to anon, authenticated;
        grant all on sequence public.objeto_ajeno_seq to anon, authenticated;
        grant execute on function public.funcion_ajena() to anon, authenticated;
        grant select on public.objeto_ajeno to api_app;
        grant select on public.objeto_ajeno to service_role;
        """
        return self.psql(sql, base=base)

    def crear_sesiones_confiables(self, base: str) -> Resultado:
        """Roles de login reales para probar el límite de identidad de sesión.

        Esta prueba no usa ``SET ROLE`` para simular al API: cambiaría
        ``current_user`` pero no ``session_user``, que es justo la frontera que
        verifica la migración. Los roles creados son:

        ``api_login``
            login miembro de ``api_app``: la identidad real del API.
        ``cron_login``
            login miembro de ``service_role``: la identidad confiable del
            planificador (§7.4, T14).
        """
        sql = """
        do $$
        begin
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
        """
        return self.psql(sql, base=base)

    def cargar_semilla(self, sql: str, base: str = BASE) -> Resultado:
        """Ejecuta el SQL de carga de la semilla (un solo script, ya transaccional)."""
        return self.psql(sql, base=base)

    def consulta(self, sql: str, base: str = BASE) -> str:
        resultado = self.psql(sql, base=base)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str, base: str = BASE) -> str:
        return self.consulta(sql, base=base).strip()

    def filas(self, sql: str, base: str = BASE) -> list[str]:
        return [linea for linea in self.consulta(sql, base=base).splitlines() if linea != ""]
