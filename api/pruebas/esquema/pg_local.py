"""Postgres local desechable para las pruebas del esquema (T02 · S4).

Reglas de la prueba:

- Solo Docker local: el contenedor arranca con ``--network none`` y sin puertos
  publicados, así que ninguna credencial ni servicio en la nube participa.
- El directorio ``api/migraciones`` se monta en solo lectura; la prueba nunca
  escribe en el árbol de trabajo.
- El contenedor se crea con ``--rm`` y se detiene al terminar el módulo, de modo
  que toda la base de datos es scratch descartable.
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
MIGRACION = DIR_MIGRACIONES / "001_esquema.sql"
IMAGEN = "postgres:16-alpine"
BASE = "latam_esquema"
USUARIO = "postgres"


class ErrorPostgres(RuntimeError):
    """Falla de la base desechable; no es un fallo de comportamiento del esquema."""


def _docker(*argumentos: str, entrada: str | None = None, timeout: int = 120):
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
        self.nombre = f"latam-esquema-{uuid.uuid4().hex[:10]}"
        self._activo = False

    # -- ciclo de vida ---------------------------------------------------
    def iniciar(self) -> None:
        if not docker_disponible():
            raise unittest.SkipTest(
                f"sin Docker operativo o sin la imagen local {IMAGEN}: "
                "prueba de base desechable no disponible (no se instala nada)"
            )
        if not MIGRACION.is_file():
            raise ErrorPostgres(f"falta el archivo de migración {MIGRACION}")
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
            f"{MIGRACION}:/migraciones/{MIGRACION.name}:ro",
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
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""))
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def aplicar_migracion(self) -> Resultado:
        if not MIGRACION.is_file():
            raise ErrorPostgres(f"falta el archivo de migración {MIGRACION}")
        return self.psql(archivo=f"/migraciones/{MIGRACION.name}")

    def consulta(self, sql: str) -> str:
        resultado = self.psql(sql)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str) -> str:
        return self.consulta(sql).strip()

    def filas(self, sql: str) -> list[str]:
        return [linea for linea in self.consulta(sql).splitlines() if linea != ""]
