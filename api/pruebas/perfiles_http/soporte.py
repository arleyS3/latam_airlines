#!/usr/bin/env python3
"""Soporte de las pruebas del perfil retrospectivo por vuelo (T26 · S7).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT
commiteada y un almacén Postgres desechable. Todo lo que esta carpeta reutiliza
se importa **de solo lectura** desde las piezas ya commiteadas, sin copiarlas ni
modificarlas:

- ``api/pruebas/rampa_http/soporte.py``: el contenedor Postgres 16 efímero
  (``001_esquema.sql``, ``002_rls.sql`` y ``003_alerta.sql``), las filas de solo
  lectura de ``datasets/`` que forman el escenario de alertas, el rol de acceso
  no privilegiado ``api_login`` (solo disfruta de ``api_app``, §8), la app real
  con el verificador inyectado y los tokens sintéticos firmados de verdad;
- ``api/pruebas/rampa_db/pg_local.py``: el ciclo de vida del contenedor y la
  creación de bases adicionales dentro del mismo contenedor desechable;
- ``api/ml/cargar_perfiles.py`` (``T26``): el cargador del CSV que exporta
  ``api/ml/kmeans.py``. Aquí se ejecuta como CLI en un subproceso con el mismo
  intérprete de la suite (``api/.venv``, que tiene ``psycopg`` 3), así que la
  prueba ejercita el binario real y no una copia de su lógica.

Sobre ese escenario esta unidad agrega **solo** lo suyo: aplica
``013_perfil_vuelo.sql`` a la base del corte (``001``–``003`` + fixtures) y
ofrece ayudantes para escribir el CSV de exportación, cargarlo, contar filas y
ejecutar el lector acotado como ``api_app``.

Nada aquí toca la red: el JWKS se sirve con una función inyectada, el reloj del
caché es falso y la base es un contenedor local publicado solo en loopback. Los
CSV de trabajo viven en un directorio temporal del sistema, fuera del árbol de
trabajo, y cada clase de prueba lo elimina al terminar.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = RAIZ_API.parent
RAIZ_PRUEBAS = RAIZ_API / "pruebas"
DIR_DATOS = RAIZ_REPO / "datasets"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))


def _cargar(nombre: str, ruta: Path) -> ModuleType:
    """Carga un módulo de apoyo commiteado sin copiarlo ni instalarlo."""

    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    if especificacion is None or especificacion.loader is None:  # pragma: no cover
        raise ImportError(f"no se pudo cargar {ruta}")
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


#: Arnés commiteado de las alertas de rampa (app real, escenario y tokens).
rampa = _cargar("perfiles_http_rampa", RAIZ_PRUEBAS / "rampa_http" / "soporte.py")

#: Firmas efímeras y tokens de ``pruebas/autenticacion`` (reexportado).
autenticacion = rampa.autenticacion
PostgresLocal = rampa.PostgresLocal
crear_app = rampa.crear_app
token = rampa.token
cabecera = rampa.cabecera
BASE = rampa.BASE
LOGIN = rampa.LOGIN
VUELOS = rampa.VUELOS
VUELOS_COLUMNAS = rampa.VUELOS_COLUMNAS
ALERTAS = rampa.ALERTAS

#: Migración de esta unidad.
MIGRACION = "013_perfil_vuelo.sql"
#: Migraciones de la base del corte que la unidad reutiliza (001–003).
MIGRACIONES_CORTE = ("001_esquema.sql", "002_rls.sql", "003_alerta.sql")
#: Usuario propietario del contenedor: aplica migraciones y carga fixtures.
USUARIO_PROPIETARIO = "postgres"
#: Ruta del cargador de esta unidad.
RUTA_CARGADOR = RAIZ_API / "ml" / "cargar_perfiles.py"
#: Variable de entorno del DSN del cargador (nunca por ``argv``).
VARIABLE_DSN = "PERFIL_VUELO_DSN"
#: Contrato de columnas que exporta ``api/ml/kmeans.py`` (``COLUMNAS_EXPORTACION``).
COLUMNAS_EXPORTACION = (
    "vuelo_id",
    "perfil",
    "cluster",
    "etiqueta",
    "k",
    "silueta",
    "protocolo",
)
#: Un vuelo con formato válido que **no** existe en el catálogo de ``vuelos.csv``.
VUELO_DESCONOCIDO = "VUE-9999"


def leer_csv(*partes: str) -> tuple[list[str], list[dict[str, str]]]:
    """Columnas y filas de un CSV de ``datasets/`` (solo lectura, BOM tolerado)."""

    with DIR_DATOS.joinpath(*partes).open(encoding="utf-8-sig", newline="") as archivo:
        lector = csv.DictReader(archivo)
        return list(lector.fieldnames or []), list(lector)


#: Vuelos del escenario de alertas, ordenados: existen en el catálogo y en la base.
VUELOS_ESCENARIO = sorted({alerta["vuelo_id"] for alerta in ALERTAS})
#: Vuelo del escenario que se deja **sin** perfil para el contraste de 404.
VUELO_SIN_PERFIL = VUELOS_ESCENARIO[-1]


# -- preparación del almacén -------------------------------------------------
def _aplicar(pg: Any, base: str, migraciones: Iterable[str]) -> None:
    for nombre in migraciones:
        resultado = pg.psql(archivo=f"/migraciones/{nombre}", base=base)
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {nombre} falló en {base}: {resultado.error.strip()}"
            )


def preparar(pg: Any) -> None:
    """Base del corte (``001``–``003`` + fixtures) más ``013``."""

    rampa.preparar(pg)
    _aplicar(pg, BASE, (MIGRACION,))


def crear_base(pg: Any, prefijo: str, migraciones: Iterable[str]) -> str:
    """Base nueva dentro del contenedor desechable, con migraciones en orden."""

    nombre = f"{prefijo}_{uuid.uuid4().hex[:8]}"
    creada = pg.crear_base(nombre)
    if creada.codigo != 0:
        raise RuntimeError(f"no se creó la base {nombre}: {creada.error.strip()}")
    _aplicar(pg, nombre, migraciones)
    return nombre


def crear_base_vacia(pg: Any) -> str:
    """Base del corte con ``013`` y **ningún** perfil cargado."""

    return crear_base(pg, "latam_perfiles_vacia", (*MIGRACIONES_CORTE, MIGRACION))


def crear_base_independiente(pg: Any) -> str:
    """Base con **solo** ``001`` y ``013``: independencia del resto de unidades.

    No aplica ``002_rls.sql`` ni ninguna migración posterior: el lector acotado
    debe funcionar igual porque no depende de otra unidad.
    """

    return crear_base(pg, "latam_perfiles_minima", ("001_esquema.sql", MIGRACION))


def sembrar_vuelo(pg: Any, vuelo_id: str, base: str) -> None:
    """Inserta una fila del catálogo de ``vuelos.csv`` en ``public.vuelo``."""

    fila = next(fila for fila in VUELOS if fila["vuelo_id"] == vuelo_id)
    valores = ", ".join(_literal(fila[columna]) for columna in VUELOS_COLUMNAS)
    resultado = pg.psql(
        f"insert into public.vuelo ({', '.join(VUELOS_COLUMNAS)}) "
        f"values ({valores});",
        base=base,
    )
    if resultado.codigo != 0:
        raise RuntimeError(f"no se sembró {vuelo_id}: {resultado.error.strip()}")


def _literal(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


# -- CSV de exportación y cargador -------------------------------------------
def perfil(
    vuelo_id: str,
    *,
    perfil: int = 1,
    cluster: int = 0,
    etiqueta: str = "retraso_salida_min por encima de la media",
    k: int = 4,
    silueta: float = 0.54321,
    protocolo: str = "kmeans++/semilla42/n_init50/sklearn1.9.1",
) -> dict[str, str]:
    """Una fila del CSV que exporta ``api/ml/kmeans.py``."""

    return {
        "vuelo_id": vuelo_id,
        "perfil": str(perfil),
        "cluster": str(cluster),
        "etiqueta": etiqueta,
        "k": str(k),
        "silueta": f"{silueta:.6f}",
        "protocolo": protocolo,
    }


def escribir_csv(destino: Path, filas: Iterable[dict[str, str]]) -> Path:
    """Escribe el CSV de exportación con el contrato de columnas del lote."""

    destino.parent.mkdir(parents=True, exist_ok=True)
    with destino.open("w", encoding="utf-8", newline="") as archivo:
        escritor = csv.DictWriter(
            archivo, fieldnames=list(COLUMNAS_EXPORTACION), lineterminator="\n"
        )
        escritor.writeheader()
        for fila in filas:
            escritor.writerow({columna: fila[columna] for columna in COLUMNAS_EXPORTACION})
    return destino


def directorio_temporal(prefijo: str = "perfiles-") -> Path:
    """Directorio temporal del sistema, fuera del árbol de trabajo."""

    return Path(tempfile.mkdtemp(prefix=prefijo))


def cargar(
    ruta: Path,
    *,
    dsn: str | None = None,
    seco: bool = False,
    extra: Iterable[str] = (),
) -> subprocess.CompletedProcess:
    """Ejecuta el cargador real en un subproceso, con el DSN solo por entorno."""

    entorno = dict(os.environ)
    entorno.pop(VARIABLE_DSN, None)
    if dsn is not None:
        entorno[VARIABLE_DSN] = dsn
    argumentos = [
        sys.executable,
        str(RUTA_CARGADOR),
        "--datos",
        str(ruta),
        *extra,
    ]
    if seco:
        argumentos.append("--seco")
    return subprocess.run(
        argumentos,
        capture_output=True,
        text=True,
        env=entorno,
        cwd=str(RAIZ_REPO),
        timeout=180,
    )


def resumen(proceso: subprocess.CompletedProcess) -> dict[str, Any]:
    """JSON del resumen del cargador (falla si no es JSON válido)."""

    return json.loads(proceso.stdout)


# -- lecturas del almacén ----------------------------------------------------
def dsn_publicador(pg: Any, base: str = BASE) -> str:
    """DSN del propietario del contenedor: el cargador escribe con ese rol."""

    return pg.dsn(usuario=USUARIO_PROPIETARIO, base=base)


def contar_perfiles(pg: Any, base: str = BASE) -> int:
    """Número de filas de ``interno.perfil_vuelo`` en la base indicada."""

    return int(pg.escalar("select count(*) from interno.perfil_vuelo", base=base))


def perfil_guardado(pg: Any, vuelo_id: str, base: str = BASE) -> list[str]:
    """Fila guardada como texto (una cadena por columna), para comparar."""

    salida = pg.escalar(
        "select concat_ws('|', vuelo_id, perfil, etiqueta, silueta, "
        "version_modelo, lote) from interno.perfil_vuelo "
        f"where vuelo_id = {_literal(vuelo_id)}",
        base=base,
    )
    return salida.split("|") if salida.strip() else []


def leer_perfil(
    pg: Any, vuelo_id: str, claims: dict[str, Any], base: str = BASE
) -> Any:
    """Ejecuta el lector acotado como ``api_app`` con los claims indicados."""

    lineas = [
        "\\set VERBOSITY verbose",
        "begin;",
        "select set_config('request.jwt.claims', "
        + _literal(json.dumps(claims, ensure_ascii=False))
        + ", true);",
        "select set_config('TimeZone', 'UTC', true);",
        "set local role api_app;",
        f"select coalesce(public.perfil_vuelo_de({_literal(vuelo_id)})::text, 'NULL');",
        "rollback;",
    ]
    resultado = pg.psql("\n".join(lineas), base=base)
    if resultado.codigo != 0:
        raise RuntimeError(f"el lector falló: {resultado.error.strip()}")
    salida = [linea for linea in resultado.salida.splitlines() if linea.strip()]
    ultima = salida[-1] if salida else "NULL"
    return None if ultima == "NULL" else json.loads(ultima)


def claims(rol: str, aeropuerto: str | None = None) -> dict[str, Any]:
    """Claims mínimos de §8 con ``app_metadata`` (nunca ``user_metadata``)."""

    app_metadata: dict[str, str] = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return {
        "sub": "99999999-9999-4999-8999-999999999999",
        "app_metadata": app_metadata,
    }
