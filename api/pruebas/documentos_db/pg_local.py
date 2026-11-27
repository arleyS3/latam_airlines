"""Postgres local desechable para el catálogo de conocimiento (T5 · S1).

Reglas de la prueba:

- Solo Docker local con la imagen ``postgres:16-alpine`` ya presente en el
  equipo: nunca se descarga ni se instala nada, no se contacta ningún servicio
  en la nube y no se usa credencial ni secreto del proyecto.
- El puerto se publica **solo en loopback** (``127.0.0.1::5432``) porque la
  prueba ejercita el cargador y el lector con ``psycopg`` desde el host; el
  contenedor no expone nada fuera de la máquina.
- El directorio ``api/migraciones`` se monta en solo lectura y el contenedor se
  crea con ``--rm`` y se detiene al terminar el módulo: toda la base es scratch
  descartable y la prueba nunca escribe en el árbol de trabajo.
- Se aplican **solo** las migraciones commiteadas ``001_esquema.sql``,
  ``002_rls.sql`` y ``017_documento_conocimiento.sql``, en ese orden: es el
  tramo de la cadena documentada del que depende esta unidad.
- La carga la ejecuta ``psql`` como propietario, igual que las migraciones. El
  **camino de lectura** de la prueba nunca usa esa conexión privilegiada:
  ``api_login`` es un rol de acceso sin privilegios de súper usuario ni
  ``bypassrls``, miembro de ``api_app`` (el rol del API, §8).
- La escala de privilegios del proyecto Supabase se simula en local (roles
  ``anon``, ``authenticated`` y ``service_role`` más default ACL del rol de
  migraciones), para comprobar que la migración retira de sus objetos los
  privilegios amplios y deja solo el mínimo.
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
#: Tramo de la cadena del que depende el catálogo: esquema, RLS y la unidad.
MIGRACIONES = (
    "001_esquema.sql",
    "002_rls.sql",
    "017_documento_conocimiento.sql",
)
IMAGEN = "postgres:16-alpine"

#: Base del escenario sintético de la prueba.
BASE = "latam_documentos"
USUARIO = "postgres"

#: Rol de acceso del camino de lectura: login sin privilegios, miembro de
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
        self.nombre = f"latam-documentos-{uuid.uuid4().hex[:10]}"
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

    # -- setup como propietario (migraciones y cargador) -----------------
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
        ``service_role`` privilegios sobre las tablas y funciones de ``public``
        creadas por el rol de migraciones. Aquí se reproducen esos roles y esos
        grants, **incluido** ``api_app``, para comprobar que la migración retira
        los privilegios amplios de sus objetos y deja solo el mínimo. Sin esa
        concesión previa el revoke explícito no se podría distinguir de un
        objeto que nunca tuvo permisos. Ningún servicio real participa.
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
            grant execute on functions to anon, authenticated, service_role, api_app;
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

    # -- consultas -------------------------------------------------------
    def consulta(self, sql: str) -> str:
        resultado = self.psql(sql)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str) -> str:
        return self.consulta(sql).strip()

    def filas(self, sql: str) -> list[str]:
        return [linea for linea in self.consulta(sql).splitlines() if linea != ""]

    def cuenta(self, tabla: str, condicion: str = "") -> int:
        sufijo = f" where {condicion}" if condicion else ""
        return int(self.escalar(f"select count(*) from {tabla}{sufijo}"))

    def dsn(self, usuario: str = LOGIN) -> str:
        """Cadena de conexión de ``usuario`` (por omisión, el rol de acceso)."""

        if self.puerto is None:
            raise ErrorPostgres("el postgres local no está iniciado")
        return (
            f"host=127.0.0.1 port={self.puerto} dbname={BASE} "
            f"user={usuario} connect_timeout=10"
        )
