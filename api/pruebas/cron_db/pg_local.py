"""Postgres local desechable **con pg_cron real** para la agenda del avance (T14 · S8).

Reglas de la prueba:

- Solo Docker local y solo imágenes **ya presentes** en el equipo
  (``--pull=never``). Nada se descarga ni se instala.
- La imagen es la de Supabase para Postgres 17
  (``public.ecr.aws/supabase/postgres:17.11.0.006``), la misma familia que usa el
  proyecto: trae ``pg_cron`` 1.6.4 compilado, precargado
  (``shared_preload_libraries``) y con las concesiones del esquema ``cron`` al rol
  de migraciones. Por eso la prueba ejerce el **planificador real** y no un
  sustituto.
- El contenedor arranca con ``--network none``, sin puertos publicados, con
  ``--rm`` y se detiene al terminar el módulo: toda la base es scratch.
- El directorio ``api/migraciones`` se monta en solo lectura; la prueba nunca
  escribe en el árbol de trabajo.
- ``cron.database_name`` de la imagen es ``postgres`` (el valor por defecto de
  pg_cron) y ahí se crea la extensión: los trabajos se agendan en esa base. La
  verificación de que la migración no se puede aplicar fuera de esa base la hace
  el propio pg_cron y la cubre ``008_cron.sql`` con su guarda.
- La entrada agendada es ``public.avanzar_simulacion_generador``
  (``010_generador.sql``): el mismo generador vivo que usa el avance manual. Por
  eso la migración del generador se aplica **antes** de la agenda (ver
  :data:`MIGRACIONES_PREVIAS`).

Si Docker o la imagen local no están disponibles, la prueba se omite con un
motivo explícito; no se sustituye por una prueba falsa.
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

#: Imagen local con pg_cron real; nunca se descarga otra.
IMAGEN = "public.ecr.aws/supabase/postgres:17.11.0.006"

#: ``cron.database_name`` de la imagen: los trabajos solo se agendan aquí.
BASE = "postgres"
USUARIO = "postgres"

#: Rol superusuario de la imagen (dueño de los roles del proyecto Supabase).
SUPERUSUARIO = "supabase_admin"

#: Migraciones previas que la agenda necesita. La entrada agendada es la del
#: generador vivo (``010``), que a su vez delega el reloj de demostración en la
#: función de ``004``: por eso ``010`` va **antes** de ``008``.
MIGRACIONES_BASE = ("001_esquema.sql",)
MIGRACIONES_AVANCE = ("002_rls.sql", "003_alerta.sql", "004_simulacion.sql")
MIGRACION_GENERADOR = "010_generador.sql"
MIGRACIONES_GENERADOR = (MIGRACION_GENERADOR,)
MIGRACIONES_PREVIAS = MIGRACIONES_BASE + MIGRACIONES_AVANCE + MIGRACIONES_GENERADOR
MIGRACION_CRON = "008_cron.sql"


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


def imagen_disponible() -> bool:
    """Docker operativo y la imagen con pg_cron ya presente (nunca se descarga)."""
    if shutil.which("docker") is None:
        return False
    return _docker("image", "inspect", IMAGEN).returncode == 0


@dataclass(frozen=True)
class Resultado:
    codigo: int
    salida: str
    error: str


class PostgresCron:
    """Un Postgres 17 efímero con pg_cron real, aislado de red y del árbol."""

    def __init__(self) -> None:
        self.nombre = f"latam-cron-{uuid.uuid4().hex[:10]}"
        self._activo = False

    # -- ciclo de vida ---------------------------------------------------
    def iniciar(self) -> None:
        if not imagen_disponible():
            raise unittest.SkipTest(
                "sin Docker operativo o sin la imagen local "
                f"{IMAGEN}: no se prueba el planificador real "
                "(no se descarga ni se instala nada)"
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
        )
        if proceso.returncode != 0:
            raise ErrorPostgres(
                f"no se pudo iniciar el postgres local con pg_cron: "
                f"{proceso.stderr.strip()}"
            )
        self._activo = True
        self._esperar_listo()

    def _esperar_listo(self, limite: int = 150) -> None:
        # El entrypoint de la imagen arranca un servidor temporal -sin TCP- para
        # las migraciones internas y luego lo reemplaza por el definitivo: una
        # consulta por socket respondería durante ese tramo y se cerraría en
        # medio de la preparación. Solo el servidor definitivo escucha en
        # loopback, así que la señal de "listo" es una consulta por TCP.
        inicio = time.monotonic()
        while time.monotonic() - inicio < limite:
            listo = _docker(
                "exec", self.nombre, "psql", "-X", "-q", "-h", "127.0.0.1",
                "-U", USUARIO, "-d", BASE, "-c", "select 1", timeout=20,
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
        timeout: int = 180,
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
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""),
                          timeout=timeout)
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def crear_base(self, nombre: str) -> None:
        resultado = self.psql(f'create database "{nombre}";')
        if resultado.codigo != 0:
            raise ErrorPostgres(
                f"no se pudo crear la base {nombre}: {resultado.error.strip()}"
            )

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

    def consulta(self, sql: str, base: str = BASE, usuario: str = USUARIO) -> str:
        resultado = self.psql(sql, base=base, usuario=usuario)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(
        self, sql: str, base: str = BASE, usuario: str = USUARIO
    ) -> str:
        return self.consulta(sql, base=base, usuario=usuario).strip()

    def filas(
        self, sql: str, base: str = BASE, usuario: str = USUARIO
    ) -> list[str]:
        salida = self.consulta(sql, base=base, usuario=usuario)
        return [linea for linea in salida.splitlines() if linea != ""]
