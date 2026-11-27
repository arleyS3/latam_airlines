"""Postgres local desechable para el recorte de eventos futuros (regresión de RLS).

Misma forma que ``api/pruebas/documentos_db/pg_local.py``: el patrón de base
desechable de los ``*_db`` del piloto, sin publicar puertos ni contactar ningún
servicio en la nube.

Reglas de la prueba:

- Solo Docker local con la imagen ``postgres:16-alpine`` ya presente en el
  equipo: nunca se descarga ni se instala nada y no se usa ninguna credencial.
- El contenedor arranca con ``--network none`` y sin puertos publicados; todas
  las consultas viajan por ``docker exec … psql``, así que no hace falta
  publicar ``5432`` ni usar ``psycopg``.
- El directorio ``api/migraciones`` se monta en solo lectura; la prueba nunca
  escribe en el árbol de trabajo (toda escritura ocurre dentro del contenedor).
- El contenedor se crea con ``--rm`` y se detiene al terminar el módulo, de modo
  que toda la base de datos es scratch descartable.
- Se aplica **solo** el tramo de la cadena del que depende esta unidad:
  ``001_esquema.sql`` (tablas, RLS activa, rol ``api_app``) y
  ``002_rls.sql`` (esquema ``seguridad``, ``seguridad.corte_utc()``,
  ``seguridad.equipaje_visible(text)`` y la política
  ``evento_lectura_por_rol``). Nada más: el generador y el detector no
  participan en lo que esta suite fija.
- Si Docker o la imagen no están disponibles, la prueba se omite con un motivo
  explícito: nunca falla por un entorno ausente.

Mutación de sensibilidad (solo evidencia, nunca en CI)
------------------------------------------------------
La suite debe demostrar que **falla** si la política protectora desaparece. Como
las pruebas viven en su propio contenedor efímero, el arranque acepta una
mutación declarada por entorno, aplicada después de las migraciones:

``EVENTOS_FUTUROS_MUTACION=sin_politica``
    ``drop policy evento_lectura_por_rol on public.evento_escaneo``: reproduce
    "alguien borró la política" (el modo de fallo que esta suite vigila).

``EVENTOS_FUTUROS_MUTACION=sin_cota``
    reescribe la política con la misma forma pero **sin** la cota de fecha
    (``using (seguridad.equipaje_visible(equipaje_id))``): reproduce "alguien
    reescribió la política y dejó fuera el recorte", el modo de fallo en el que
    el pasajero ve el futuro. Es la mutación que el test 1 debe cazar.

``EVENTOS_FUTUROS_MUTACION=permisiva``
    reescribe la política como ``using (true)``: el RLS ya no filtra nada.

``EVENTOS_FUTUROS_MUTACION=sin_recorte``
    reemplaza ``seguridad.corte_utc()`` por la misma función **sin**
    ``least(…, now())``: reproduce "alguien quitó el recorte del horizonte".

Sin la variable no se toca nada y el valor es un conjunto cerrado: cualquier
otro valor es un error de arranque, no SQL libre. Es una herramienta para la
evidencia de sensibilidad de la suite, no un modo de ejecución normal.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
DIR_MIGRACIONES = RAIZ_API / "migraciones"
#: Tramo mínimo del que depende la unidad: esquema y RLS con el corte.
MIGRACIONES = ("001_esquema.sql", "002_rls.sql")
IMAGEN = "postgres:16-alpine"

#: Base del escenario sintético de la prueba.
BASE = "latam_eventos_futuros"
USUARIO = "postgres"

#: Variable de la evidencia de sensibilidad y su conjunto cerrado de valores.
VAR_MUTACION = "EVENTOS_FUTUROS_MUTACION"
MUTACION_SIN_POLITICA = "sin_politica"
MUTACION_SIN_COTA = "sin_cota"
MUTACION_PERMISIVA = "permisiva"
MUTACION_SIN_RECORTE = "sin_recorte"

_MUTACIONES = {
    MUTACION_SIN_POLITICA: (
        "drop policy evento_lectura_por_rol on public.evento_escaneo;"
    ),
    #: La política reescrita sin la cota de fecha: el pasajero vería el futuro.
    MUTACION_SIN_COTA: """
        drop policy evento_lectura_por_rol on public.evento_escaneo;
        create policy evento_lectura_por_rol on public.evento_escaneo
            for select to api_app
            using (seguridad.equipaje_visible(equipaje_id));
    """,
    #: La política reescrita sin ningún filtro.
    MUTACION_PERMISIVA: """
        drop policy evento_lectura_por_rol on public.evento_escaneo;
        create policy evento_lectura_por_rol on public.evento_escaneo
            for select to api_app
            using (true);
    """,
    MUTACION_SIN_RECORTE: """
        create or replace function seguridad.corte_utc()
        returns timestamptz
        language sql
        stable
        set search_path = pg_catalog
        as $$
            select coalesce(
                nullif(current_setting('request.corte_utc', true), '')::timestamptz,
                now()
            )
        $$;
    """,
}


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


def mutacion_solicitada() -> str | None:
    """Mutación declarada por entorno, o ``None`` si no se pidió ninguna."""

    valor = os.environ.get(VAR_MUTACION, "").strip()
    if not valor:
        return None
    if valor not in _MUTACIONES:
        raise ErrorPostgres(
            f"{VAR_MUTACION}={valor!r} no es una mutación conocida: "
            f"usa una de {sorted(_MUTACIONES)}"
        )
    return valor


class PostgresLocal:
    """Un Postgres 16 efímero sin red ni puertos, con el tramo mínimo aplicado."""

    def __init__(self) -> None:
        self.nombre = f"latam-eventos-futuros-{uuid.uuid4().hex[:10]}"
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

    # -- setup como propietario (migraciones) ----------------------------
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

    def aplicar_mutacion(self, nombre: str) -> Resultado:
        """Aplica la mutación declarada (solo evidencia de sensibilidad)."""

        sql = _MUTACIONES.get(nombre)
        if sql is None:
            raise ErrorPostgres(f"mutación desconocida: {nombre!r}")
        return self.psql(sql)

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

    def ejecutar(self, sql: str) -> None:
        """Ejecuta un script de setup y falla con su error si no termina bien."""

        resultado = self.psql(sql)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"el setup falló: {resultado.error.strip()}")
