"""Postgres local desechable **con pg_cron** para el detector de alertas (T31 · S8).

Reglas de la prueba:

- Solo Docker local y solo imágenes **ya presentes** en el equipo
  (``--pull=never``). Nada se descarga ni se instala.
- La imagen es la de Supabase para Postgres 17
  (``public.ecr.aws/supabase/postgres:17.11.0.006``), la misma que usa la prueba
  de la agenda (`api/pruebas/cron_db/`): trae ``pg_cron`` 1.6.4 compilado y
  precargado. La suite necesita el planificador real para probar que el tercer
  trabajo convive con los otros dos.
- El contenedor arranca con ``--network none``, sin puertos publicados, con
  ``--rm`` y se detiene al terminar el módulo: toda la base es scratch. El
  directorio ``api/migraciones`` se monta en solo lectura y la prueba nunca
  escribe en el árbol de trabajo.
- La cadena de migraciones es la real: ``001``–``004``, ``010`` (generador),
  ``011`` (decisión humana, que cierra alertas y libera cupo), ``008`` (agenda
  del avance), ``014`` (agenda del despacho, que convive como segundo trabajo) y
  ``015`` (detector de alertas, el objeto de esta suite).
- ``cron.database_name`` de la imagen es ``postgres`` y ahí se crea la
  extensión: los trabajos se agendan en esa base, así que la base scratch es
  ``postgres``.

La suite **no** carga los 200 vuelos y 10 000 maletas del escenario: el detector
solo necesita nodos y conexiones reales (para las FK de ``caso_busqueda``) y
filas construidas por la prueba. La semilla se representa con filas de origen
``SEMILLA`` (formato de identificador del CSV) para probar que el detector nunca
alerta sobre ellas. Así cada caso fija el horizonte al minuto exacto del umbral y
lo coloca en un año futuro, que es la prueba de que no se usa ``now()``.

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

#: Orden real de despliegue: ``008`` va después de ``010`` (agenda la entrada del
#: generador), ``014`` después de ``008`` (reutiliza su guarda de identidad) y
#: ``015`` al final (reemplaza el generador y añade el detector).
MIGRACIONES = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
    "004_simulacion.sql",
    "010_generador.sql",
    "011_decision_alerta.sql",
    "008_cron.sql",
    "014_operador_asignacion.sql",
    "015_detector_alertas.sql",
)

#: Semilla mínima para las FK y el grafo: nodos y conexiones reales, en solo
#: lectura desde ``datasets/busqueda/``.
DIR_DATOS = Path(__file__).resolve().parents[3] / "datasets" / "busqueda"

#: Ventana sintética del reloj de la simulación. No se llama a
#: ``inicializar_simulacion()`` (exige el escenario completo): la suite fija una
#: ventana amplia alrededor de 2040 y mueve el reloj al minuto exacto de cada
#: umbral. Que el horizonte esté en el futuro lejano es deliberado: demuestra que
#: el detector nunca lee el reloj del sistema.
SIMULACION_INICIO = "2039-12-01T00:00:00Z"
SIMULACION_FIN = "2040-03-01T00:00:00Z"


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


class PostgresDetector:
    """Un Postgres 17 efímero con pg_cron real, aislado de red y del árbol."""

    def __init__(self) -> None:
        self.nombre = f"latam-detector-{uuid.uuid4().hex[:10]}"
        self._activo = False

    # -- ciclo de vida ---------------------------------------------------
    def iniciar(self) -> None:
        if not imagen_disponible():
            raise unittest.SkipTest(
                "sin Docker operativo o sin la imagen local "
                f"{IMAGEN}: no se prueba el detector ni el planificador real "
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
        # El entrypoint de la imagen arranca un servidor temporal sin TCP para
        # sus migraciones internas: solo el servidor definitivo escucha en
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
        host: str | None = None,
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
        ]
        if host is not None:
            argumentos += ["-h", host]
        argumentos += ["-U", usuario, "-d", base, "-v", "ON_ERROR_STOP=1"]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(
            *argumentos, entrada=None if archivo else (sql or ""), timeout=timeout
        )
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def psql_como(self, usuario: str, sql: str) -> Resultado:
        """Una conexión **nueva** con ``usuario`` como login real (``session_user``).

        La imagen solo admite autenticación de confianza por TCP, así que la
        prueba de identidad abre una sesión propia en vez de simular el login con
        ``SET ROLE`` o ``SET SESSION AUTHORIZATION``: solo una conexión real fija
        ``session_user``, que es la frontera que verifican ``sesion_confiable()`` y
        ``cron_identidad_confiable()``.
        """
        return self.psql(sql, usuario=usuario, host="127.0.0.1")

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

    def consulta(self, sql: str, base: str = BASE) -> str:
        resultado = self.psql(sql, base=base)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str, base: str = BASE) -> str:
        return self.consulta(sql, base=base).strip()

    def filas(self, sql: str, base: str = BASE) -> list[str]:
        return [linea for linea in self.consulta(sql, base=base).splitlines() if linea != ""]

    # -- preparación -----------------------------------------------------
    def preparar(self, sql_grafo: str) -> None:
        """Extensión, cadena de migraciones, identidades de sesión y reloj."""
        extension = self.psql(
            "create extension if not exists pg_cron;")
        if extension.codigo != 0:
            raise ErrorPostgres(
                f"no se pudo habilitar pg_cron en la base desechable: "
                f"{extension.error.strip()}"
            )

        aplicadas = self.aplicar_migraciones(MIGRACIONES)
        for nombre, resultado in aplicadas.items():
            if resultado.codigo != 0:
                raise ErrorPostgres(
                    f"la migración {nombre} falló: {resultado.error.strip()}"
                )

        identidades = self.psql(
            """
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
        )
        if identidades.codigo != 0:
            raise ErrorPostgres(
                f"no se pudieron crear las identidades de sesión: "
                f"{identidades.error.strip()}"
            )

        grafo = self.psql(sql_grafo)
        if grafo.codigo != 0:
            raise ErrorPostgres(
                f"no se pudo cargar el grafo de nodos y conexiones: {grafo.error.strip()}"
            )

        # Reloj de la simulación: ventana sintética, sin escenario completo. El
        # detector solo lee `reloj_utc`; la semilla de las pruebas se construye
        # por caso. `inicializar_simulacion()` exigiría el escenario entero.
        reloj = self.psql(
            f"""
            insert into public.simulacion (
                simulacion_id, paso, estado, reloj_utc, inicio_utc, fin_utc
            ) values (
                'SIM-PILOTO-2026', 0, 'EN_CURSO',
                '{SIMULACION_INICIO}'::timestamptz,
                '{SIMULACION_INICIO}'::timestamptz,
                '{SIMULACION_FIN}'::timestamptz
            );
            """
        )
        if reloj.codigo != 0:
            raise ErrorPostgres(
                f"no se pudo fijar el reloj de la simulación: {reloj.error.strip()}"
            )
