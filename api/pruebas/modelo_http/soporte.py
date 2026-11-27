#!/usr/bin/env python3
"""Soporte de las pruebas HTTP de las métricas del modelo (T25 · S7·S8).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT
commiteada y un almacén Postgres desechable. Todo lo que esta carpeta reutiliza
se importa **de solo lectura** desde las piezas ya commiteadas, sin copiarlas ni
modificarlas:

- ``api/pruebas/rampa_http/soporte.py``: el contenedor Postgres 16 efímero
  (puerto solo en loopback), las filas de solo lectura de ``datasets/`` que
  forman el escenario de alertas, el rol de acceso no privilegiado ``api_login``
  (solo disfruta de ``api_app``, §8), la app real con el verificador inyectado y
  los tokens sintéticos firmados de verdad;
- ``api/ml/publicar.py``: el publicador offline de ``T16``. Aquí se importa
  **sin** ``scikit-learn`` (su carga es perezosa), así que alcanza el intérprete
  con ``psycopg`` 3 de ``api/.venv``: la prueba ejercita el paso de auditoría que
  esta unidad agrega a esa CLI, no el ajuste del modelo.

Sobre ese escenario esta unidad agrega **solo** lo suyo: aplica la migración
``012_metricas_modelo.sql`` sobre la base del corte de alertas
(``001``–``003``) y sobre la base del puntaje opcional (``001``–``003`` +
``005``/``007``), y ofrece ayudantes para registrar la fila de auditoría con el
mismo código que usa la CLI.

Nada aquí toca la red: el JWKS se sirve con una función inyectada, el reloj del
caché es falso y la base es un contenedor local publicado solo en loopback.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_PRUEBAS = RAIZ_API / "pruebas"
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
rampa = _cargar("modelo_http_rampa", RAIZ_PRUEBAS / "rampa_http" / "soporte.py")
#: Publicador offline de ``T16``: solo su paso de auditoría de esta unidad.
publicar = _cargar("modelo_http_publicar", RAIZ_API / "ml" / "publicar.py")

#: Firmas efímeras y tokens de ``pruebas/autenticacion`` (reexportado).
autenticacion = rampa.autenticacion
PostgresLocal = rampa.PostgresLocal
crear_app = rampa.crear_app
token = rampa.token
cabecera = rampa.cabecera

#: Bases del contenedor desechable: corte de alertas y puntaje opcional (T16).
BASE = rampa.BASE
BASE_RIESGO = rampa.BASE_RIESGO
#: Rol de login del camino de petición (miembro de ``api_app``, §8).
LOGIN = rampa.LOGIN
#: Escenario sintético del puntaje publicado, compartido con ``rampa_db``.
ALERTA_RIESGO = rampa.ALERTA_RIESGO
ALERTA_OBSERVADA = rampa.ALERTA_OBSERVADA
PUNTAJE_RIESGO = rampa.PUNTAJE_RIESGO
UMBRAL_RIESGO = rampa.UMBRAL_RIESGO
MODELO_RIESGO = rampa.MODELO_RIESGO
VERSION_RIESGO = "v1.0.0"

#: Migración de esta unidad (después de ``011`` en el orden de despliegue).
MIGRACION = "012_metricas_modelo.sql"
#: Migraciones que la base desechable del corte ya aplica (``rampa_db``).
MIGRACIONES_CORTE = ("001_esquema.sql", "002_rls.sql", "003_alerta.sql")
#: Nivel de aislamiento del publicador: ``Psycopg`` sin ``autocommit``.
USUARIO_PROPIETARIO = "postgres"


def _aplicar(pg: Any, base: str) -> None:
    """Aplica ``012_metricas_modelo.sql`` sobre una base ya migrada."""

    resultado = pg.psql(archivo=f"/migraciones/{MIGRACION}", base=base)
    if resultado.codigo != 0:
        raise RuntimeError(
            f"la migración {MIGRACION} falló en {base}: {resultado.error.strip()}"
        )


def preparar(pg: Any) -> None:
    """Base del corte (``001``–``003`` + fixtures) más las métricas (``012``)."""

    rampa.preparar(pg)
    _aplicar(pg, BASE)


def preparar_riesgo(pg: Any) -> None:
    """Base del puntaje opcional (``005``/``007``) más las métricas (``012``)."""

    rampa.preparar_riesgo(pg)
    _aplicar(pg, BASE_RIESGO)


def _base_con(pg: Any, prefijo: str, migraciones: tuple[str, ...]) -> str:
    """Base nueva con las migraciones indicadas, aplicadas en orden."""

    nombre = f"{prefijo}_{uuid.uuid4().hex[:8]}"
    creada = pg.crear_base(nombre)
    if creada.codigo != 0:
        raise RuntimeError(f"no se creó la base {nombre}: {creada.error.strip()}")
    for migracion in migraciones:
        resultado = pg.psql(archivo=f"/migraciones/{migracion}", base=nombre)
        if resultado.codigo != 0:
            raise RuntimeError(
                f"la migración {migracion} falló en {nombre}: "
                f"{resultado.error.strip()}"
            )
    return nombre


def crear_base_vacia(pg: Any) -> str:
    """Base nueva con ``001``–``003`` y ``012`` y **ninguna** métrica publicada.

    Se crea por prueba para que «no hay nada publicado» no dependa del orden en
    que ``unittest`` ejecuta los métodos de una clase que comparte base. El rol
    ``api_login`` ya existe en el contenedor (lo crea ``preparar``), así que el
    camino de petición usa la misma identidad no privilegiada.
    """

    return _base_con(pg, "latam_modelo_vacia", (*MIGRACIONES_CORTE, MIGRACION))


def crear_base_minima(pg: Any) -> str:
    """Base con **solo** ``001``, ``002`` y ``012``: independencia de la unidad.

    No tiene ``alerta`` (``003``) ni las tablas del puntaje (``005``/``007``):
    la lectura de la auditoría debe funcionar igual y la bandera debe ser
    ``false``. Es la prueba de que ``012`` no depende de las demás unidades.
    """

    return _base_con(pg, "latam_modelo_minima", ("001_esquema.sql", "002_rls.sql", MIGRACION))


def metricas(
    *,
    version: str = "v-prueba-1",
    modelo: str = MODELO_RIESGO,
    umbral: float = 0.5,
    filas_entrenamiento: int = 120,
    filas_validacion: int = 40,
    filas_prueba: int = 16,
    f2_validacion: float = 0.712345,
    ap_validacion: float = 0.54321,
    puntajes_publicados: int = 16,
    evidencias_registradas: int = 16,
) -> Any:
    """Fila de auditoría sintética con la forma que produce la CLI."""

    return publicar.Metricas(
        modelo=modelo,
        version_modelo=version,
        umbral=umbral,
        particion=publicar.PARTICION,
        filas_entrenamiento=filas_entrenamiento,
        filas_validacion=filas_validacion,
        filas_prueba=filas_prueba,
        f2_validacion=f2_validacion,
        ap_validacion=ap_validacion,
        puntajes_publicados=puntajes_publicados,
        evidencias_registradas=evidencias_registradas,
    )


def conexion_de_publicacion(pg: Any, base: str = BASE):
    """Conexión del publicador confiable (rol propietario, sin ``autocommit``)."""

    import psycopg

    return psycopg.connect(
        pg.dsn(usuario=USUARIO_PROPIETARIO, base=base), autocommit=False
    )


def registrar(pg: Any, fila: Any, base: str = BASE) -> bool:
    """Registra la fila con el **mismo** código que usa ``api/ml/publicar.py``."""

    conexion = conexion_de_publicacion(pg, base)
    try:
        return publicar.registrar_metricas(conexion, fila)
    finally:
        conexion.close()


def metricas_del_lote(pg: Any, lote: Any, base: str) -> Any:
    """Deriva la fila del lote leyendo los conteos del almacén (como la CLI)."""

    conexion = conexion_de_publicacion(pg, base)
    try:
        return publicar.metricas_del_lote(conexion, lote)
    finally:
        conexion.close()


def contar_metricas(pg: Any, base: str = BASE) -> int:
    """Número de filas de auditoría en la base indicada."""

    return int(pg.escalar("select count(*) from public.metricas_modelo", base=base))


def leer_funcion(pg: Any, claims: dict[str, Any], base: str) -> Any:
    """Ejecuta el lector acotado como ``api_app`` con los claims indicados."""

    lineas = [
        "\\set VERBOSITY verbose",
        "begin;",
        "select set_config('request.jwt.claims', "
        + literal(json.dumps(claims, ensure_ascii=False))
        + ", true);",
        "select set_config('TimeZone', 'UTC', true);",
        "set local role api_app;",
        "select coalesce(public.metricas_modelo_ultimas()::text, 'NULL');",
        "rollback;",
    ]
    resultado = pg.psql("\n".join(lineas), base=base)
    if resultado.codigo != 0:
        raise RuntimeError(f"el lector falló: {resultado.error.strip()}")
    salida = [linea for linea in resultado.salida.splitlines() if linea.strip()]
    ultima = salida[-1] if salida else "NULL"
    return None if ultima == "NULL" else json.loads(ultima)


def leer_riesgo(pg: Any, alerta_id: str, claims: dict[str, Any], base: str) -> Any:
    """Variante de ``riesgo`` que resuelve el lector acotado de ``007``.

    Es el oráculo ya commiteado con el que esta suite contrasta la bandera
    ``puntajes_legibles``: solo una alerta autorizada y con evidencia
    observada al corte devuelve la variante disponible (§5.4).
    """

    lineas = [
        "\\set VERBOSITY verbose",
        "begin;",
        "select set_config('request.jwt.claims', "
        + literal(json.dumps(claims, ensure_ascii=False))
        + ", true);",
        "select set_config('TimeZone', 'UTC', true);",
        "set local role api_app;",
        "select coalesce(public.riesgo_publicado_alerta("
        + literal(alerta_id)
        + ")::text, 'NULL');",
        "rollback;",
    ]
    resultado = pg.psql("\n".join(lineas), base=base)
    if resultado.codigo != 0:
        raise RuntimeError(f"el lector de riesgo falló: {resultado.error.strip()}")
    salida = [linea for linea in resultado.salida.splitlines() if linea.strip()]
    ultima = salida[-1] if salida else "NULL"
    return None if ultima == "NULL" else json.loads(ultima)


def literal(valor: str) -> str:
    """Literal SQL de texto, con las comillas simples duplicadas."""

    return "'" + valor.replace("'", "''") + "'"


__all__ = [
    "ALERTA_OBSERVADA",
    "ALERTA_RIESGO",
    "BASE",
    "BASE_RIESGO",
    "LOGIN",
    "MIGRACION",
    "MIGRACIONES_CORTE",
    "MODELO_RIESGO",
    "PostgresLocal",
    "PUNTAJE_RIESGO",
    "UMBRAL_RIESGO",
    "VERSION_RIESGO",
    "autenticacion",
    "cabecera",
    "conexion_de_publicacion",
    "contar_metricas",
    "crear_app",
    "crear_base_minima",
    "crear_base_vacia",
    "leer_funcion",
    "leer_riesgo",
    "literal",
    "metricas",
    "metricas_del_lote",
    "preparar",
    "preparar_riesgo",
    "publicar",
    "rampa",
    "registrar",
    "token",
]
