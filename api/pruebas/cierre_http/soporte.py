#!/usr/bin/env python3
"""Soporte de las pruebas HTTP del what-if de cierre de tramos (S6.1).

Reutiliza, **sin copiarlas ni modificarlas**, las piezas ya commiteadas:

- ``api/pruebas/rampa_http/soporte.py``: la app real (``app.main.crear_app``)
  con la verificación JWT inyectada, el Postgres 16 desechable de
  ``api/pruebas/rampa_db/pg_local.py`` (``001_esquema.sql``, ``002_rls.sql`` y
  ``003_alerta.sql``) y los fixtures de solo lectura de ``datasets/`` (14
  nodos y 32 conexiones del grafo, §7.3), más el rol de acceso ``api_login``
  miembro de ``api_app`` (§8);
- ``api/pruebas/autenticacion/soporte.py``: claves EC/RSA efímeras, JWKS
  simulado y tokens firmados de verdad, sin red ni credenciales.

Nada aquí lee secretos, escribe en el árbol de trabajo ni contacta la nube: la
base es un contenedor local publicado solo en loopback.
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


#: Soporte commiteado de las pruebas HTTP de rampa (app real + base desechable).
rampa = _cargar(
    "cierre_http_rampa", RAIZ_PRUEBAS / "rampa_http" / "soporte.py"
)

autenticacion = rampa.autenticacion
PostgresLocal = rampa.PostgresLocal
preparar = rampa.preparar
crear_app = rampa.crear_app
token = rampa.token
cabecera = rampa.cabecera
#: Grafo commiteado del escenario (``datasets/busqueda/nodos.csv`` y conexiones).
NODOS = rampa.NODOS
CONEXIONES = rampa.CONEXIONES
