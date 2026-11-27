"""Postgres local desechable para el repositorio de alertas de rampa (T07/T08 · S5·S7).

Reglas de la prueba:

- Solo Docker local con la imagen ``postgres:16-alpine`` ya presente en el
  equipo: nunca se descarga ni se instala nada, y no se contacta ningún
  servicio en la nube ni se usa credencial o secreto del proyecto.
- El puerto se publica **solo en loopback** (``127.0.0.1::5432``) porque el
  repositorio se ejercita con ``psycopg`` desde el intérprete de pruebas; el
  contenedor no expone nada fuera de la máquina.
- El directorio ``api/migraciones`` se monta en solo lectura y el contenedor se
  crea con ``--rm`` y se detiene al terminar el módulo: toda la base es scratch
  descartable y la prueba nunca escribe en el árbol de trabajo.
- Se aplican **solo** las migraciones commiteadas ``001_esquema.sql``,
  ``002_rls.sql`` y ``003_alerta.sql`` (S5, S7) en las bases del corte de
  alertas. La base :data:`BASE_RIESGO` añade además las migraciones
  **opcionales** ``005_puntaje_riesgo.sql`` y ``007_publicacion_riesgo.sql``
  (``T16``): es la única donde existe
  ``public.riesgo_publicado_alerta(text)``. ``004_simulacion.sql`` y
  ``006_consultas.sql`` no pertenecen a estas unidades y no se aplican.
- La carga inicial la ejecuta ``psql`` como propietario, igual que las
  migraciones y el importador. El **camino de petición** de la prueba nunca usa
  esa conexión privilegiada: ``api_login`` es un rol de acceso sin privilegios
  de súper usuario ni ``bypassrls``, miembro de ``api_app`` (el rol del API,
  §8).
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
MIGRACIONES = ("001_esquema.sql", "002_rls.sql", "003_alerta.sql")
IMAGEN = "postgres:16-alpine"

#: Base del fixture histórico documentado (``datasets/``, §7.3).
BASE = "latam_rampa"
#: Base con empates sintéticos de ``(prioridad, fecha_alerta_utc)``.
BASE_EMPATES = "latam_rampa_empates"
#: Base de defensa: propiedad y RLS manipuladas fuera del escenario normal.
BASE_DEFENSA = "latam_rampa_defensa"
#: Base con las migraciones **opcionales** del puntaje de riesgo (``T16``).
#: Es la única base donde existe ``public.riesgo_publicado_alerta(text)``, así
#: que sirve para probar la variante ``disponible: true`` y, por contraste, la
#: ausencia de la migración en :data:`BASE`.
BASE_RIESGO = "latam_rampa_riesgo"

#: Migraciones opcionales de ``T16``: se aplican encima de :data:`MIGRACIONES`.
#: No forman parte del corte de alertas y por eso no van en la tupla anterior.
MIGRACIONES_RIESGO = ("005_puntaje_riesgo.sql", "007_publicacion_riesgo.sql")

#: Escenario sintético del lector de riesgo, compartido por las suites de rampa:
#: el par publicado es el de esta alerta histórica y la marca de la evidencia se
#: fija en una alerta sintética **igual o posterior** a ``observado_en``.
ALERTA_RIESGO = "ALT-00011"
ALERTA_OBSERVADA = "ALT-00091"
CASO_OBSERVADO = "CAS-0091"
PUNTAJE_RIESGO = 0.75
UMBRAL_RIESGO = 0.5
MODELO_RIESGO = "SVM-RBF-C0.1"
CORTE_PUNTAJE = "2026-09-02T10:30:00Z"

USUARIO = "postgres"

#: Rol de acceso del camino de petición: login sin privilegios, miembro de
#: ``api_app`` (el rol que usa el API, §8). Nunca es propietario ni ``service_role``.
LOGIN = "api_login"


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
        self.nombre = f"latam-rampa-{uuid.uuid4().hex[:10]}"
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
    def psql(
        self, sql: str | None = None, archivo: str | None = None, base: str = BASE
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
            USUARIO,
            "-d",
            base,
            "-v",
            "ON_ERROR_STOP=1",
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""))
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def aplicar_migraciones(self, base: str = BASE) -> dict[str, Resultado]:
        """Aplica, en orden, las migraciones commiteadas de la unidad."""
        aplicadas: dict[str, Resultado] = {}
        for nombre in MIGRACIONES:
            if not (DIR_MIGRACIONES / nombre).is_file():
                aplicadas[nombre] = Resultado(
                    1, "", f"falta la migración {DIR_MIGRACIONES / nombre}"
                )
                continue
            aplicadas[nombre] = self.psql(archivo=f"/migraciones/{nombre}", base=base)
        return aplicadas

    def crear_base(self, nombre: str) -> Resultado:
        """Base adicional dentro del mismo contenedor desechable."""
        return self.psql(f"create database {nombre};")

    def consulta(self, sql: str, base: str = BASE) -> str:
        resultado = self.psql(sql, base=base)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str, base: str = BASE) -> str:
        return self.consulta(sql, base=base).strip()

    def dsn(self, usuario: str = LOGIN, base: str = BASE) -> str:
        """Cadena de conexión de ``usuario`` (por defecto, el rol de acceso)."""
        if self.puerto is None:
            raise ErrorPostgres("el postgres local no está iniciado")
        return (
            f"host=127.0.0.1 port={self.puerto} dbname={base} "
            f"user={usuario} connect_timeout=10"
        )
