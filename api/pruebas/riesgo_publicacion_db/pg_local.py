"""Postgres local desechable para la publicación observada del puntaje (T16 · S7-S8).

Reglas de la prueba:

- Solo Docker local: el contenedor arranca con ``--network none`` y sin puertos
  publicados, así que ninguna credencial ni servicio en la nube participa.
- El directorio ``api/migraciones`` se monta en solo lectura; la prueba nunca
  escribe en el árbol de trabajo (toda escritura ocurre dentro del contenedor).
- El contenedor se crea con ``--rm`` y se detiene al terminar el módulo, de modo
  que toda la base de datos es scratch descartable.
- La escala de privilegios del proyecto Supabase se simula en local (roles
  ``anon``, ``authenticated`` y ``service_role`` más default ACL) y se crean
  objetos ajenos al piloto, para comprobar que ``007_publicacion_riesgo.sql``
  solo revoca y concede sobre sus propios objetos.
- Se aplican **solo** las migraciones comprometidas ``001``–``003`` y ``005`` y
  después ``007``: ``004_simulacion.sql`` y ``006_consultas.sql`` son otras
  unidades y no son prerrequisito. Así la prueba demuestra que ``007`` es
  independiente de esas rebanadas y que se apoya en ``005`` (tabla
  ``puntaje_riesgo``) y en ``003`` (tabla ``alerta``).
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
MIGRACION_PUBLICACION = DIR_MIGRACIONES / "007_publicacion_riesgo.sql"
MIGRACIONES_PREVIAS = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
    "005_puntaje_riesgo.sql",
)
IMAGEN = "postgres:16-alpine"
BASE = "latam_publicacion_riesgo"
USUARIO = "postgres"


class ErrorPostgres(RuntimeError):
    """Falla de la base desechable; no es un fallo de comportamiento probado."""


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


@dataclass(frozen=True)
class Resultado:
    codigo: int
    salida: str
    error: str


class PostgresLocal:
    """Un Postgres 16 efímero, aislado de red y del árbol de trabajo."""

    def __init__(self) -> None:
        self.nombre = f"latam-publicacion-{uuid.uuid4().hex[:10]}"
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
            raise ErrorPostgres(f"no se pudo iniciar el postgres local: {proceso.stderr.strip()}")
        self._activo = True
        self._esperar_listo()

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
        *,
        base: str = BASE,
        usuario: str = USUARIO,
    ) -> Resultado:
        """Ejecuta ``sql`` o ``archivo`` en ``base`` con el rol de login ``usuario``.

        ``base`` y ``usuario`` permiten disponer de varias bases desechables en
        el mismo contenedor (por ejemplo, el estado base y el estado con una
        migración nueva) y ejercer guardas que comparan ``session_user``, que
        ``set role`` no cambia. Sin ellos, el comportamiento es el de siempre.
        """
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

    def crear_base(self, nombre: str) -> Resultado:
        """Crea una base adicional dentro del mismo contenedor desechable."""
        return self.psql(f'create database "{nombre}";')

    def aplicar_migraciones(
        self, nombres: tuple[str, ...], *, base: str = BASE
    ) -> dict[str, Resultado]:
        """Aplica, en orden, las migraciones pedidas que existan en el directorio montado."""
        aplicadas: dict[str, Resultado] = {}
        for nombre in nombres:
            if not (DIR_MIGRACIONES / nombre).is_file():
                aplicadas[nombre] = Resultado(
                    1, "", f"falta la migración {DIR_MIGRACIONES / nombre}"
                )
                continue
            aplicadas[nombre] = self.psql(
                archivo=f"/migraciones/{nombre}", base=base
            )
        return aplicadas

    def simular_privilegios_por_defecto(self, *, base: str = BASE) -> Resultado:
        """Simula los privilegios por defecto del proyecto Supabase, sin tocarlo.

        Supabase concede por defecto a ``anon``, ``authenticated`` y
        ``service_role`` privilegios sobre las tablas y funciones de ``public``
        creadas por el rol de migraciones. Aquí se reproducen esos roles y esos
        grants en la base desechable para comprobar que la migración retira los
        privilegios amplios de sus objetos y deja solo el mínimo. Ningún
        servicio real participa.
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
        grant all on all tables in schema public to anon, authenticated, service_role;
        grant all on all sequences in schema public to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant all on tables to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant all on sequences to anon, authenticated, service_role;
        alter default privileges for role {USUARIO} in schema public
            grant execute on functions to anon, authenticated, service_role;
        """
        return self.psql(sql, base=base)

    def crear_objetos_ajenos(self, *, base: str = BASE) -> Resultado:
        """Objetos del proyecto fuera del piloto, con privilegios previos.

        La migración de publicación no debe tocar sus grants: son la referencia
        de regresión para comprobar que las revocaciones son explícitas sobre
        los objetos nuevos y no de esquema completo.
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

    def consulta(self, sql: str, *, base: str = BASE) -> str:
        resultado = self.psql(sql, base=base)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str, *, base: str = BASE) -> str:
        return self.consulta(sql, base=base).strip()

    def filas(self, sql: str, *, base: str = BASE) -> list[str]:
        return [
            linea
            for linea in self.consulta(sql, base=base).splitlines()
            if linea != ""
        ]
