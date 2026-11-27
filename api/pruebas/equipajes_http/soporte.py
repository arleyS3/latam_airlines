#!/usr/bin/env python3
"""Soporte de las pruebas HTTP del estado de equipaje (T11 · S3 · §5.1/§8).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT que ya
está commiteada y con el almacén apuntando a un Postgres desechable. Todo lo que
esta carpeta reutiliza se importa **de solo lectura** desde las pruebas ya
commiteadas, sin copiarlas ni modificarlas:

- ``api/pruebas/estado_db/pg_local.py`` (T11): el contenedor Postgres 16
  efímero, sus migraciones, el rol de acceso ``api_login`` y ``psql`` como
  propietario para cargar fixtures;
- ``api/pruebas/autenticacion/soporte.py`` (T11 · §8): claves EC/RSA efímeras,
  JWKS simulado y tokens firmados de verdad, sin red ni credenciales.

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


#: Arnés de Postgres desechable ya commiteado en ``pruebas/estado_db``.
pg_local = _cargar(
    "equipajes_http_pg_local", RAIZ_PRUEBAS / "estado_db" / "pg_local.py"
)
#: Firmas efímeras, JWKS simulado y tokens de ``pruebas/autenticacion``.
autenticacion = _cargar(
    "equipajes_http_autenticacion",
    RAIZ_PRUEBAS / "autenticacion" / "soporte.py",
)

PostgresLocal = pg_local.PostgresLocal
LOGIN = pg_local.LOGIN
BASE = pg_local.BASE


def crear_app(claves: object) -> object:
    """App real del servicio con el verificador de pruebas inyectado (§8).

    El verificador se construye sobre las claves efímeras de la suite, igual
    que hace ``pruebas/autenticacion``: no hay Supabase ni red detrás. El pool
    de Postgres **no** se crea aquí: es perezoso y sale de ``DATABASE_URL`` en
    la primera petición que lo necesita, así que la app arranca sin base.
    """

    from app.main import crear_app as crear
    from app.seguridad.configuracion import ConfiguracionJwt
    from app.seguridad.jwks import CacheJwks
    from app.seguridad.jwt import VerificadorJwt

    aplicacion = crear()
    configuracion = ConfiguracionJwt(
        jwks_url=autenticacion.JWKS_URL, emisor=autenticacion.EMISOR
    )
    cache = CacheJwks(
        configuracion,
        obtener=autenticacion.JwksSimulado(claves.jwks()),
        reloj=autenticacion.RelojFalso(),
    )
    aplicacion.state.verificador_jwt = VerificadorJwt(configuracion, cache)
    return aplicacion


def token(claves: object, *, sub: str, rol: str, aeropuerto: str | None = None) -> str:
    """JWT válido con ``app_metadata`` mínimo (§8), firmado con la clave EC."""

    app_metadata: dict[str, str] = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return autenticacion.token(claves, sub=sub, app_metadata=app_metadata)


def cabecera(tokens: str) -> dict[str, str]:
    """Cabecera ``Authorization`` con el token ya firmado."""

    return {"Authorization": f"Bearer {tokens}"}
