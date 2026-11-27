#!/usr/bin/env python3
"""Soporte de las pruebas HTTP de la decisión de alerta (T20 · S3·S5·S7).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT
commiteada y un almacén Postgres desechable. Todo lo que esta carpeta reutiliza
se importa **de solo lectura** desde las pruebas ya commiteadas, sin copiarlas
ni modificarlas:

- ``api/pruebas/rampa_http/soporte.py`` (T07/T08): escenario de las 30 alertas
  y el grafo de ``datasets/``, el rol de acceso no privilegiado ``api_login``
  (solo disfruta de ``api_app``, §8), la app real con el verificador inyectado y
  los tokens sintéticos firmados de verdad. Ese módulo carga a su vez
  ``api/pruebas/rampa_db/pg_local.py`` (contenedor Postgres 16 efímero, puerto
  solo en loopback) y ``api/pruebas/autenticacion/soporte.py`` (claves EC/RSA
  efímeras y JWKS simulado).

Sobre ese escenario esta unidad agrega **solo** lo suyo: aplica la migración
``011_decision_alerta.sql``, que no forma parte del corte de alertas de
``rampa_db`` (allí se aplican 001–003). ``preparar`` deja la base del corte con
``001``–``003`` más ``011``; ``preparar_riesgo`` deja la base opcional del puntaje
(``005``/``007``) también con ``011``, para comprobar que la decisión registra el
puntaje publicado cuando estaba disponible.

Nada aquí toca la red: el JWKS se sirve con una función inyectada, el reloj del
caché es falso y la base es un contenedor local publicado solo en loopback.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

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
rampa = _cargar(
    "decision_http_rampa", RAIZ_PRUEBAS / "rampa_http" / "soporte.py"
)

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
#: Escenario sintético del lector de riesgo, compartido con ``rampa_db``.
ALERTA_RIESGO = rampa.ALERTA_RIESGO
PUNTAJE_RIESGO = rampa.PUNTAJE_RIESGO
UMBRAL_RIESGO = rampa.UMBRAL_RIESGO
MODELO_RIESGO = rampa.MODELO_RIESGO
CORTE_PUNTAJE = rampa.CORTE_PUNTAJE

#: Migración de esta unidad: la base de alertas no la aplica por su cuenta.
MIGRACION_DECISION = "011_decision_alerta.sql"


def _aplicar_decision(pg: object, base: str) -> None:
    """Aplica ``011_decision_alerta.sql`` sobre una base ya migrada."""

    resultado = pg.psql(archivo=f"/migraciones/{MIGRACION_DECISION}", base=base)
    if resultado.codigo != 0:
        raise RuntimeError(
            f"la migración {MIGRACION_DECISION} falló en {base}: "
            f"{resultado.error.strip()}"
        )


def preparar(pg: object) -> None:
    """Base del corte: ``001``–``003``, rol de acceso, fixtures y ``011``."""

    rampa.preparar(pg)
    _aplicar_decision(pg, BASE)


def preparar_riesgo(pg: object) -> None:
    """Base con el lector opcional de riesgo (``005``/``007``) más ``011``."""

    rampa.preparar_riesgo(pg)
    _aplicar_decision(pg, BASE_RIESGO)


def json_de(pg: object, sql: str, base: str = BASE) -> object:
    """Resultado de un ``SELECT`` que devuelve **una** fila JSON, ya decodificada."""

    import json

    return json.loads(pg.escalar(sql, base=base))


__all__ = [
    "ALERTA_RIESGO",
    "BASE",
    "BASE_RIESGO",
    "CORTE_PUNTAJE",
    "LOGIN",
    "MIGRACION_DECISION",
    "MODELO_RIESGO",
    "PUNTAJE_RIESGO",
    "PostgresLocal",
    "UMBRAL_RIESGO",
    "autenticacion",
    "cabecera",
    "crear_app",
    "json_de",
    "preparar",
    "preparar_riesgo",
    "rampa",
    "token",
]
