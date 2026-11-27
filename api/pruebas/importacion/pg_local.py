"""Postgres local desechable para las pruebas del importador (T04 · S6).

Reglas de la prueba:

- Solo Docker local: el contenedor se crea con ``--rm`` y su puerto 5432 se
  publica **solo en 127.0.0.1** (puerto aleatorio) para que el ``psycopg`` 3 del
  host pueda abrirlo. Nada sale a la nube y no se usan credenciales: el
  contenedor arranca con ``POSTGRES_HOST_AUTH_METHOD=trust``.
- El directorio de migraciones se monta en solo lectura; la prueba nunca
  escribe en el árbol de trabajo.
- El contenedor se crea con ``--rm`` y se detiene al terminar el módulo: toda la
  base de datos es scratch descartable.
- Cada prueba recibe una base nueva dentro del mismo contenedor, de modo que el
  estado de una prueba no filtra a la siguiente.
- Si Docker o la imagen ``postgres:16-alpine`` no están disponibles, las pruebas
  se omiten con un motivo explícito: no se descarga ni se instala nada.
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
MIGRACION = DIR_MIGRACIONES / "001_esquema.sql"
# El importador de los siete archivos solo necesita el esquema; las alertas
# (T07) viven en 003_alerta.sql y su política depende de 002_rls.sql.
MIGRACIONES_BASE: tuple[str, ...] = (MIGRACION.name,)
MIGRACIONES_ALERTAS: tuple[str, ...] = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
)
# `agentes/consultas.csv` → `public.consulta` nace en 006, que exige la tabla
# `alerta` de 003 (su FK compuesta) y las guardas de `seguridad` de 002. La
# corrida opt-in de `agentes/` carga alertas y después consultas, así que su
# base es esta: esquema, RLS, alertas y consultas.
MIGRACIONES_AGENTES: tuple[str, ...] = (*MIGRACIONES_ALERTAS, "006_consultas.sql")
IMAGEN = "postgres:16-alpine"
USUARIO = "postgres"
BASE_ADMIN = "postgres"
BASE_INICIAL = "latam_import"


class ErrorPostgres(RuntimeError):
    """Falla de la base desechable; no es un fallo de comportamiento probado."""


def _docker(*argumentos: str, entrada: str | None = None, timeout: int = 300):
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
    """Un Postgres 16 efímero, solo en loopback y fuera del árbol de trabajo."""

    def __init__(self) -> None:
        self.nombre = f"latam-import-{uuid.uuid4().hex[:10]}"
        self._activo = False
        self._puerto = ""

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
            "-p",
            "127.0.0.1::5432",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e",
            f"POSTGRES_DB={BASE_INICIAL}",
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

    def puerto(self) -> str:
        """Puerto de loopback publicado por el contenedor."""
        if self._puerto:
            return self._puerto
        publicado = _docker("port", self.nombre, "5432/tcp").stdout.strip()
        # Formato: "127.0.0.1:54321"
        if not publicado or ":" not in publicado:
            return ""
        self._puerto = publicado.rsplit(":", 1)[1].strip()
        return self._puerto

    def _responde(self) -> bool:
        listo = _docker(
            "exec", self.nombre, "psql", "-X", "-q", "-U", USUARIO, "-d", BASE_ADMIN,
            "-c", "select 1", timeout=20,
        )
        return listo.returncode == 0

    def _esperar_listo(self, limite: int = 120) -> None:
        # El entrypoint de la imagen arranca un servidor temporal para initdb, lo
        # detiene y vuelve a arrancar: una respuesta aislada puede caer en el
        # hueco entre ambos, así que se exigen dos respuestas separadas por una
        # pausa antes de tocar la base.
        inicio = time.monotonic()
        while time.monotonic() - inicio < limite:
            if self._responde() and self.puerto():
                time.sleep(2.0)
                if self._responde() and self.puerto():
                    return
            time.sleep(0.5)
        raise ErrorPostgres(f"el postgres local no respondió a tiempo: {self.logs()}")

    def logs(self) -> str:
        return _docker("logs", "--tail", "40", self.nombre).stderr

    def detener(self) -> None:
        if self._activo:
            _docker("stop", "--time", "2", self.nombre)
            self._activo = False

    # -- bases por prueba -------------------------------------------------
    def crear_base(self, migraciones: tuple[str, ...] = MIGRACIONES_BASE) -> str:
        """Crea una base nueva y aplica, en orden, las migraciones pedidas.

        Por omisión solo se aplica el esquema (lo que necesitan las pruebas de
        los siete archivos); las pruebas que cargan `alerta` piden además RLS y
        la migración de alertas.
        """
        base = f"latam_import_{uuid.uuid4().hex[:10]}"
        creada = self.psql(f'create database "{base}"', base=BASE_ADMIN)
        if creada.codigo != 0:
            raise ErrorPostgres(f"no se pudo crear la base {base}: {creada.error.strip()}")
        for nombre in migraciones:
            if not (DIR_MIGRACIONES / nombre).is_file():
                raise ErrorPostgres(f"falta la migración {DIR_MIGRACIONES / nombre}")
            aplicada = self.psql(archivo=f"/migraciones/{nombre}", base=base)
            if aplicada.codigo != 0:
                raise ErrorPostgres(
                    f"no se pudo aplicar {nombre} en {base}: {aplicada.error.strip()}"
                )
        return base

    def dsn(self, base: str) -> str:
        """Cadena de conexión de una base scratch (loopback, trust, sin credenciales)."""
        puerto = self.puerto()
        if not puerto:
            raise ErrorPostgres("el contenedor no publicó el puerto 5432 en loopback")
        return f"postgresql://{USUARIO}@127.0.0.1:{puerto}/{base}"

    # -- consultas -------------------------------------------------------
    def psql(self, sql: str | None = None, archivo: str | None = None,
             base: str = BASE_INICIAL) -> Resultado:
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
            base,
            "-v",
            "ON_ERROR_STOP=1",
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""))
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def consulta(self, sql: str, base: str) -> str:
        resultado = self.psql(sql, base=base)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str, base: str) -> str:
        return self.consulta(sql, base).strip()

    def cuenta(self, tabla: str, base: str, condicion: str = "") -> int:
        sufijo = f" where {condicion}" if condicion else ""
        return int(self.escalar(f"select count(*) from public.{tabla}{sufijo}", base))
