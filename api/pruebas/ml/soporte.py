#!/usr/bin/env python3
"""Soporte de las pruebas del puntaje de riesgo SVM (T16 · S7-S8).

No contiene reglas del modelo: solo utilidades de prueba para

- generar un ``ml_features.csv`` sintético válido y sus variantes malformadas
  (siempre en un directorio temporal del sistema, nunca dentro del árbol);
- lanzar la CLI como proceso aparte y comprobar que no escribe archivos;
- leer **solo el JSON** del cuaderno predictivo sin credenciales, para fijar la
  fidelidad de la configuración reproducida (nunca se ejecuta una celda);
- arrancar el Postgres 16 desechable de ``api/ml/publicar.py`` (Docker local, red
  apagada salvo el puerto de loopback, migraciones montadas en solo lectura) y
  sembrarlo con los CSV de ``datasets/``, que se leen como referencia.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]
RAIZ_API = RAIZ_PRUEBAS.parent
RAIZ_REPO = RAIZ_API.parent

RUTA_MODULO = RAIZ_API / "ml" / "riesgo.py"
RUTA_PUBLICAR = RAIZ_API / "ml" / "publicar.py"
RUTA_DATOS_REALES = RAIZ_REPO / "datasets" / "derivados" / "ml_features.csv"
RUTA_CUADERNO = RAIZ_REPO / "notebooks" / "LATAM_Equipaje_Modelo_Predictivo.ipynb"
DIR_MIGRACIONES = RAIZ_API / "migraciones"
DIR_DATOS = RAIZ_REPO / "datasets"

PARTICIONES = ("entrenamiento", "validacion", "prueba")
MESES = {"entrenamiento": 7, "validacion": 8, "prueba": 9}

CABECERA = (
    "equipaje_id",
    "vuelo_id",
    "fecha_corte_utc",
    "particion",
    "anticipacion_checkin_min",
    "peso_kg",
    "tipo_equipaje",
    "cantidad_equipajes_vuelo",
    "hora_salida_programada_scl",
    "dia_semana",
    "mes",
    "escaneos_confirmados",
    "clasificacion_origen_confirmada",
    "minutos_desde_ultimo_escaneo",
    "incidencia_final",
)


def filas_sinteticas(vuelos: int = 4, maletas: int = 4) -> list[dict[str, str]]:
    """Construye filas deterministas con las tres particiones bien separadas.

    Cada partición usa su propio mes (7, 8 y 9 de 2026) para que el orden
    temporal ``entrenamiento → validación → prueba`` sea estricto, y cada
    partición contiene las dos clases.
    """
    filas: list[dict[str, str]] = []
    numero = 1
    for indice, particion in enumerate(PARTICIONES):
        for vuelo in range(vuelos):
            vuelo_id = f"VUE-{indice * 10 + vuelo:04d}"
            for maleta in range(maletas):
                filas.append(
                    {
                        "equipaje_id": f"BAG-{numero:06d}",
                        "vuelo_id": vuelo_id,
                        "fecha_corte_utc": (
                            f"2026-{MESES[particion]:02d}-{1 + vuelo:02d}"
                            f"T12:{maleta:02d}:00+00:00"
                        ),
                        "particion": particion,
                        "anticipacion_checkin_min": str(60 + 15 * maleta + 5 * vuelo),
                        "peso_kg": f"{10.0 + 2 * maleta:.2f}",
                        "tipo_equipaje": "Regular" if maleta % 2 == 0 else "Especial",
                        "cantidad_equipajes_vuelo": str(vuelos * maletas + vuelo),
                        "hora_salida_programada_scl": ("6", "10", "15", "19")[vuelo % 4],
                        "dia_semana": str(vuelo % 7),
                        "mes": str(MESES[particion]),
                        "escaneos_confirmados": str(maleta),
                        "clasificacion_origen_confirmada": str(maleta % 2),
                        "minutos_desde_ultimo_escaneo": f"{20.0 + 10 * maleta:.2f}",
                        "incidencia_final": "1" if maleta == 0 and vuelo % 2 == 0 else "0",
                    }
                )
                numero += 1
    return filas


def escribir_csv(destino: Path, filas: list[dict[str, str]], cabecera=CABECERA) -> Path:
    """Escribe el CSV con BOM y CRLF, como los archivos de ``datasets/``."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    with destino.open("w", encoding="utf-8-sig", newline="") as archivo:
        archivo.write(",".join(cabecera) + "\r\n")
        for fila in filas:
            archivo.write(",".join(str(fila[columna]) for columna in cabecera) + "\r\n")
    return destino


def ejecutar_cli(*argumentos: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Ejecuta la CLI con un intérprete real, fuera del árbol de trabajo."""
    return subprocess.run(
        [sys.executable, str(RUTA_MODULO), *argumentos],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def fuentes_del_cuaderno() -> list[str]:
    """Devuelve el texto de las celdas de código del cuaderno, sin ejecutarlas."""
    contenido = json.loads(RUTA_CUADERNO.read_text(encoding="utf-8"))
    return [
        "".join(celda["source"])
        for celda in contenido["cells"]
        if celda["cell_type"] == "code"
    ]


def ejecutar_publicador(
    *argumentos: str,
    cwd: Path,
    entorno: dict[str, str] | None = None,
    quitar: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Lanza ``api/ml/publicar.py`` como proceso aparte, con el entorno indicado.

    Sin ``entorno`` el proceso hereda el del intérprete de pruebas: así se puede
    comprobar qué ocurre cuando la variable del DSN no existe y cuándo el DSN se
    pasa solo por entorno (nunca por ``argv``). ``quitar`` retira del entorno
    heredado las variables indicadas antes de aplicar ``entorno``: la guarda del
    publicador lee las variables de libpq (``PGHOST``, ``PGPORT``,
    ``PGDATABASE``, ``PGUSER``, ``PGSERVICE``, ``PGSERVICEFILE``), así que una
    prueba debe poder fijarlas o retirarlas sin depender del shell del operador.
    """
    heredado = {
        clave: valor for clave, valor in os.environ.items() if clave not in quitar
    }
    return subprocess.run(
        [sys.executable, str(RUTA_PUBLICAR), *argumentos],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=(
            None
            if entorno is None and not quitar
            else {**heredado, **(entorno or {})}
        ),
    )


# ---------------------------------------------------------------------------
# Postgres 16 desechable para el publicador (T16 · S7-S8)
# ---------------------------------------------------------------------------
#
# Reglas de la prueba:
#
# - Solo Docker local con la imagen ``postgres:16-alpine`` ya presente: nunca se
#   descarga ni se instala nada y no se contacta ningún servicio en la nube.
# - El puerto se publica **solo en loopback** (``127.0.0.1::5432``) porque el
#   publicador se ejercita con ``psycopg`` desde el intérprete de pruebas; el
#   contenedor no expone nada fuera de la máquina.
# - ``api/migraciones`` se monta en solo lectura y el contenedor se crea con
#   ``--rm`` y se detiene al terminar el módulo: toda la base es scratch y la
#   prueba nunca escribe en el árbol de trabajo.
# - Se aplican **solo** ``001``, ``002``, ``003``, ``005`` y ``007``: ``004``,
#   ``006``, ``008`` y ``009`` son otras unidades y no son prerrequisito. La
#   auditoría de métricas (``012``) la agrega el módulo que la prueba; este
#   soporte no la aplica por omisión.
# - Un mismo contenedor puede alojar **varias bases** (``crear_base``): así el
#   estado vacío de una lectura se prueba sin que la publicación de otra prueba
#   lo contamine. ``psql``, ``aplicar``, ``consulta``, ``escalar``, ``filas`` y
#   ``dsn`` aceptan ``base`` y, sin él, siguen apuntando a :data:`BASE_POSTGRES`.
# - Si Docker o la imagen no están disponibles, la prueba se omite con motivo
#   explícito.

IMAGEN_POSTGRES = "postgres:16-alpine"
BASE_POSTGRES = "latam_publicar"
USUARIO_POSTGRES = "postgres"
MIGRACIONES_PUBLICAR = (
    "001_esquema.sql",
    "002_rls.sql",
    "003_alerta.sql",
    "005_puntaje_riesgo.sql",
    "007_publicacion_riesgo.sql",
)

#: Rol de escritura del lote offline: login de prueba, miembro de ``service_role``
#: (que ``005``/``007`` autorizan) y con ``bypassrls`` como en Supabase (§8).
USUARIO_LOTE = "lote_offline"

#: Rol de acceso del camino de petición: login de prueba sin privilegios que solo
#: disfruta de ``api_app`` (§8). Es el que usa la prueba del lector HTTP.
USUARIO_API = "api_login"

#: Claims del operador que ejerce el lector acotado ``riesgo_publicado_alerta``.
OPERADOR = "operador"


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
    return _docker("image", "inspect", IMAGEN_POSTGRES).returncode == 0


@dataclass(frozen=True)
class Resultado:
    codigo: int
    salida: str
    error: str


class ErrorPostgres(RuntimeError):
    """Falla de la base desechable; no es un fallo de comportamiento probado."""


class PostgresLocal:
    """Un Postgres 16 efímero con el puerto publicado solo en loopback."""

    def __init__(self) -> None:
        self.nombre = f"latam-publicar-{uuid.uuid4().hex[:10]}"
        self._activo = False
        self.puerto: int | None = None

    # -- ciclo de vida ---------------------------------------------------
    def iniciar(self) -> None:
        if not docker_disponible():
            raise unittest.SkipTest(
                f"sin Docker operativo o sin la imagen local {IMAGEN_POSTGRES}: "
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
            f"POSTGRES_DB={BASE_POSTGRES}",
            "-v",
            f"{DIR_MIGRACIONES}:/migraciones:ro",
            IMAGEN_POSTGRES,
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
                "exec", self.nombre, "psql", "-X", "-q", "-U", USUARIO_POSTGRES,
                "-d", BASE_POSTGRES, "-c", "select 1", timeout=20,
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

    # -- consultas como propietario (migraciones y fixtures) --------------
    def psql(
        self,
        sql: str | None = None,
        archivo: str | None = None,
        base: str = BASE_POSTGRES,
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
            USUARIO_POSTGRES,
            "-d",
            base,
            "-v",
            "ON_ERROR_STOP=1",
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(*argumentos, entrada=None if archivo else (sql or ""))
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def aplicar(self, nombre: str, base: str = BASE_POSTGRES) -> Resultado:
        if not (DIR_MIGRACIONES / nombre).is_file():
            return Resultado(1, "", f"falta la migración {DIR_MIGRACIONES / nombre}")
        return self.psql(archivo=f"/migraciones/{nombre}", base=base)

    def crear_base(self, nombre: str) -> Resultado:
        """Base adicional dentro del mismo contenedor desechable."""
        return self.psql(f"create database {nombre};")

    def crear_rol_api(self) -> Resultado:
        """Login de acceso sin privilegios que solo disfruta de ``api_app`` (§8).

        Es el rol del camino de petición: no es superusuario, no tiene
        ``bypassrls`` y no pertenece a ``service_role``, así que la guarda de
        ``app.db.rampa`` lo acepta y la del escritor offline no.
        """
        return self.psql(
            f"""
            do $$
            begin
                if not exists (
                    select 1 from pg_roles where rolname = '{USUARIO_API}'
                ) then
                    create role {USUARIO_API} login in role api_app;
                    alter role {USUARIO_API}
                        nosuperuser nobypassrls nocreatedb nocreaterole;
                end if;
            end
            $$;
            """
        )

    def simular_privilegios_supabase(self, base: str = BASE_POSTGRES) -> Resultado:
        """Roles y privilegios por defecto del proyecto Supabase, en local.

        ``001`` ya crea ``api_app``; aquí se reproducen ``anon``,
        ``authenticated`` y ``service_role`` **antes** de ``002``, ``005`` y
        ``007`` para que sus concesiones condicionales a ``service_role``
        apliquen. ``lote_offline`` es el login de prueba del publicador: hereda
        los privilegios de ``service_role`` y tiene ``bypassrls``, como el
        escritor offline confiable de §8. Ningún servicio real participa.
        """
        return self.psql(
            base=base,
            sql=f"""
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
                if not exists (select 1 from pg_roles where rolname = '{USUARIO_LOTE}') then
                    create role {USUARIO_LOTE} login bypassrls in role service_role;
                end if;
            end
            $$;
            grant usage on schema public to anon, authenticated, service_role, {USUARIO_LOTE};
            grant all on all tables in schema public to anon, authenticated, service_role;
            grant all on all sequences in schema public to anon, authenticated, service_role;
            -- Como en el proyecto Supabase, los objetos que crean 002, 003, 005 y
            -- 007 heredan esos privilegios por default ACL: así `service_role`
            -- conserva la lectura de `alerta` y `lote_offline` la hereda. Cada
            -- migración retira después lo que no corresponde a su tabla.
            alter default privileges for role {USUARIO_POSTGRES} in schema public
                grant all on tables to anon, authenticated, service_role;
            alter default privileges for role {USUARIO_POSTGRES} in schema public
                grant all on sequences to anon, authenticated, service_role;
            alter default privileges for role {USUARIO_POSTGRES} in schema public
                grant execute on functions to anon, authenticated, service_role;
            """
        )

    def consulta(self, sql: str, base: str = BASE_POSTGRES) -> str:
        resultado = self.psql(sql, base=base)
        if resultado.codigo != 0:
            raise ErrorPostgres(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str, base: str = BASE_POSTGRES) -> str:
        return self.consulta(sql, base=base).strip()

    def filas(self, sql: str, base: str = BASE_POSTGRES) -> list[str]:
        return [
            linea
            for linea in self.consulta(sql, base=base).splitlines()
            if linea != ""
        ]

    def dsn(self, usuario: str = USUARIO_LOTE, base: str = BASE_POSTGRES) -> str:
        """Cadena de conexión de ``usuario`` (por defecto, el lote offline)."""
        if self.puerto is None:
            raise ErrorPostgres("el postgres local no está iniciado")
        return (
            f"host=127.0.0.1 port={self.puerto} dbname={base} "
            f"user={usuario} connect_timeout=10"
        )


# ---------------------------------------------------------------------------
# Fixtures: CSV de ``datasets/`` en solo lectura y literales SQL
# ---------------------------------------------------------------------------
def leer_csv(ruta: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Lee un CSV de ``datasets/`` (con BOM) sin modificarlo."""
    with ruta.open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


def literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def sql_insertar(tabla: str, columnas: list[str], filas: list[dict[str, str]]) -> str:
    valores = ",\n".join(
        "(" + ", ".join(literal(fila[columna]) for columna in columnas) + ")"
        for fila in filas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values\n{valores};"


def sql_insertar_con_fecha(
    tabla: str, columnas: list[str], fila: dict[str, str], fecha: str
) -> str:
    """``INSERT`` de una fila del CSV con ``fecha_alerta_utc`` como expresión."""
    valores = (
        "("
        + ", ".join(
            fecha if columna == "fecha_alerta_utc" else literal(fila[columna])
            for columna in columnas
        )
        + ")"
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values {valores};"


def claims(rol: str | None = None, aeropuerto: str | None = None) -> dict:
    """Claims de ``app_metadata`` (nunca ``user_metadata``), como el router §8."""
    metadatos: dict[str, str] = {}
    if rol is not None:
        metadatos["rol"] = rol
    if aeropuerto is not None:
        metadatos["aeropuerto"] = aeropuerto
    return {"sub": "99999999-9999-4999-8999-999999999999", "app_metadata": metadatos}


def sql_claims(claims_valor: dict) -> str:
    return (
        "select set_config('request.jwt.claims', "
        + literal(json.dumps(claims_valor, ensure_ascii=False))
        + ", true);"
    )
