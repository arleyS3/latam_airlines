"""Postgres local desechable para el almacenamiento de consultas (T12 · S3·S5·S8).

Reglas de la prueba:

- Solo Docker local con la imagen ``postgres:16-alpine`` ya presente en el
  equipo: nunca se descarga ni se instala nada, no se contacta ningún servicio
  en la nube y no se usa credencial ni secreto del proyecto.
- El puerto se publica **solo en loopback** (``127.0.0.1::5432``) porque la
  prueba ejercita el camino de petición con ``psycopg``; el contenedor no
  expone nada fuera de la máquina.
- El directorio ``api/migraciones`` se monta en solo lectura y el contenedor se
  crea con ``--rm`` y se detiene al terminar el módulo: toda la base es scratch
  descartable y la prueba nunca escribe en el árbol de trabajo.
- Se aplican **solo** las migraciones commiteadas ``001_esquema.sql``,
  ``002_rls.sql`` y ``003_alerta.sql`` y después ``006_consultas.sql`` y su
  reemplazo aditivo ``009_consulta_fuente_opcional.sql``.
  ``004_simulacion.sql``, ``005_puntaje_riesgo.sql``, ``007_publicacion_riesgo.sql``
  y ``008_cron.sql`` son otras unidades y no son prerrequisito de esta: la
  prueba comprueba que sus objetos no existen.
- La carga inicial la ejecuta ``psql`` como propietario, igual que las
  migraciones y el importador. El **camino de petición** de la prueba nunca usa
  esa conexión privilegiada: ``api_login`` es un rol de acceso sin privilegios
  de súper usuario ni ``bypassrls``, miembro de ``api_app`` (el rol del API, §8).
- La escala de privilegios del proyecto Supabase se simula en local (roles
  ``anon``, ``authenticated`` y ``service_role`` más default ACL del rol de
  migraciones) y se crean objetos ajenos al piloto, para comprobar que
  ``006_consultas.sql`` revoca y concede solo sobre sus propios objetos.
- Si Docker o la imagen no están disponibles, la prueba se omite con motivo
  explícito.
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
MIGRACIONES_PREVIAS = ("001_esquema.sql", "002_rls.sql", "003_alerta.sql")
MIGRACION_CONSULTAS = "006_consultas.sql"
MIGRACION_FUENTE_OPCIONAL = "009_consulta_fuente_opcional.sql"
MIGRACIONES = (
    *MIGRACIONES_PREVIAS,
    MIGRACION_CONSULTAS,
    MIGRACION_FUENTE_OPCIONAL,
)
IMAGEN = "postgres:16-alpine"

#: Base del escenario sintético de la prueba.
BASE = "latam_consultas"
USUARIO = "postgres"

#: Rol de acceso del camino de petición: login sin privilegios, miembro de
#: ``api_app`` (el rol que usa el API, §8). Nunca es propietario ni ``service_role``.
LOGIN = "api_login"
#: Login sin ningún privilegio: sirve de control negativo de las concesiones.
SIN_ROL = "api_sin_rol"


class ErrorPostgres(RuntimeError):
    """Falla de la base desechable; no es un fallo de comportamiento probado."""


@dataclass(frozen=True)
class Resultado:
    codigo: int
    salida: str
    error: str


def _docker(*argumentos: str, entrada: str | None = None, timeout: int = 180):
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


class PostgresLocal:
    """Un Postgres 16 efímero con el puerto publicado solo en loopback."""

    def __init__(self) -> None:
        self.nombre = f"latam-consultas-{uuid.uuid4().hex[:10]}"
        self._activo = False
        self.puerto: int | None = None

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
            # Solo loopback: el puerto no sale de la máquina.
            "--publish",
            "127.0.0.1::5432",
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
        self.puerto = self._puerto_publicado()

    def _esperar_listo(self, limite: int = 90) -> None:
        # pg_isready responde durante el servidor temporal de initdb, antes de que
        # exista la base: solo una consulta real confirma que está lista.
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

    def _puerto_publicado(self) -> int:
        mapeo = _docker("port", self.nombre, "5432/tcp")
        if mapeo.returncode != 0:
            raise ErrorPostgres(
                f"no se pudo leer el puerto publicado: {mapeo.stderr.strip()}"
            )
        for linea in mapeo.stdout.splitlines():
            if linea.strip():
                return int(linea.strip().rsplit(":", 1)[-1])
        raise ErrorPostgres("el postgres local no publicó el puerto 5432")

    def logs(self) -> str:
        return _docker("logs", "--tail", "40", self.nombre).stderr

    def detener(self) -> None:
        if self._activo:
            _docker("stop", "--time", "2", self.nombre)
            self._activo = False

    # -- setup como propietario (migraciones e importador) ---------------
    def psql(self, sql: str | None = None, archivo: str | None = None) -> Resultado:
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
            USUARIO,
            "-d",
            BASE,
            "-v",
            "ON_ERROR_STOP=1",
            # SQLSTATE visible en los errores: las pruebas fijan el código, no
            # el texto del mensaje.
            "-v",
            "VERBOSITY=verbose",
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""))
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def aplicar_migraciones(
        self, nombres: tuple[str, ...] = MIGRACIONES
    ) -> dict[str, Resultado]:
        """Aplica, en orden, las migraciones pedidas que existan en el montaje."""
        aplicadas: dict[str, Resultado] = {}
        for nombre in nombres:
            if not (DIR_MIGRACIONES / nombre).is_file():
                aplicadas[nombre] = Resultado(
                    1, "", f"falta la migración {DIR_MIGRACIONES / nombre}"
                )
                continue
            aplicadas[nombre] = self.psql(archivo=f"/migraciones/{nombre}")
        return aplicadas

    def simular_privilegios_por_defecto(self) -> Resultado:
        """Simula los privilegios por defecto del proyecto Supabase, sin tocarlo.

        Supabase concede por defecto a ``anon``, ``authenticated`` y
        ``service_role`` privilegios sobre las tablas, secuencias y funciones de
        ``public`` creadas por el rol de migraciones. Aquí se reproducen esos
        roles y esos grants en la base desechable, **incluido** ``api_app``,
        para comprobar que ``006_consultas.sql`` retira los privilegios amplios
        de sus objetos y deja solo el mínimo. Sin esa concesión previa el
        revoke explícito de la migración no se podría distinguir de un objeto
        que nunca tuvo permisos. Ningún servicio real participa.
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
        end
        $$;
        grant usage on schema public to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant all on tables to anon, authenticated, service_role, api_app;
        alter default privileges for role {USUARIO} in schema public
            grant all on sequences to anon, authenticated, service_role, api_app;
        alter default privileges for role {USUARIO} in schema public
            grant execute on functions to anon, authenticated, service_role, api_app;
        """
        return self.psql(sql)

    def crear_objetos_ajenos(self) -> Resultado:
        """Objetos del proyecto fuera del piloto, con privilegios previos.

        La migración de consultas no debe tocar sus grants: son la referencia de
        regresión para comprobar que las revocaciones son explícitas sobre los
        objetos nuevos y no de esquema completo.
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
        return self.psql(sql)

    def crear_roles_de_acceso(self) -> Resultado:
        """Roles de login de la prueba: uno hereda ``api_app`` y otro nada."""
        return self.psql(
            f"create role {LOGIN} login in role api_app;\n"
            f"alter role {LOGIN} nosuperuser nobypassrls nocreatedb nocreaterole;\n"
            f"create role {SIN_ROL} login;\n"
            f"alter role {SIN_ROL} nosuperuser nobypassrls nocreatedb nocreaterole;\n"
        )

    def consulta(self, sql: str) -> str:
        resultado = self.psql(sql)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str) -> str:
        return self.consulta(sql).strip()

    def filas(self, sql: str) -> list[str]:
        return [linea for linea in self.consulta(sql).splitlines() if linea != ""]

    def dsn(self, usuario: str = LOGIN, base: str = BASE) -> str:
        """Cadena de conexión de ``usuario`` (por defecto, el rol de acceso)."""
        if self.puerto is None:
            raise ErrorPostgres("el postgres local no está iniciado")
        return (
            f"host=127.0.0.1 port={self.puerto} dbname={base} "
            f"user={usuario} connect_timeout=10"
        )
