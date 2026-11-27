#!/usr/bin/env python3
"""Soporte de las pruebas HTTP de CORS, cabeceras y tope de cuerpo (T23 · S3/S5).

Arma la app **real** de ``app.main.crear_app`` con la configuración leída del
entorno en el momento de construirla, y con el verificador JWT que ya está
commiteado en ``app.seguridad``. Nada de esto abre una base de datos: el pool es
perezoso y la suite nunca define ``DATABASE_URL``, así que un caso que toque el
almacén falla en la prueba en lugar de ejecutarse contra un Postgres vivo.

Reutiliza **en solo lectura** las claves EC/RSA efímeras de
``api/pruebas/autenticacion/soporte.py`` (sin copiarlas ni modificarlas): no hay
red, Supabase ni credenciales detrás de los tokens.

Las variables se fijan con :func:`entorno`, que las restaura al salir: ninguna
prueba deja configuración en el proceso que ejecuta la suite.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Iterator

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


#: Firmas efímeras, JWKS simulado y tokens de ``pruebas/autenticacion``.
autenticacion = _cargar(
    "cors_http_autenticacion", RAIZ_PRUEBAS / "autenticacion" / "soporte.py"
)
Claves = autenticacion.Claves

#: Origen que la prueba declara permitido en ``LATAM_ORIGENES_PERMITIDOS``.
ORIGEN_PERMITIDO = "https://web.latam.example"
#: Origen que nunca está en la lista: no debe recibir permiso.
ORIGEN_DESCONOCIDO = "https://intruso.example"

#: Tope de cuerpo que la suite usa cuando necesita un rechazo rápido.
CUERPO_MAXIMO_PRUEBA = 128

#: Cabeceras que una petición del front puede enviar (§4.2, §8).
CABECERAS_PERMITIDAS = (
    "authorization",
    "idempotency-key",
    "if-none-match",
    "content-type",
)


@contextmanager
def entorno(**variables: str | None) -> Iterator[None]:
    """Fija variables de entorno y restaura el estado previo al salir.

    ``None`` significa «no definida»: así la prueba se asegura de que
    ``DATABASE_URL`` no apunta a ninguna base real.
    """

    previo = {clave: os.environ.get(clave) for clave in variables}
    try:
        for clave, valor in variables.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor
        yield
    finally:
        for clave, valor in previo.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


def crear_app(claves: object) -> object:
    """App real con el verificador JWT de pruebas inyectado (§8)."""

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


@contextmanager
def app_con(**variables: str | None) -> Iterator[tuple[object, object]]:
    """App construida con esas variables y sus claves efímeras ya cargadas."""

    with entorno(**variables):
        claves = Claves()
        yield crear_app(claves), claves


def token(claves: object, *, rol: str = "operador", aeropuerto: str | None = "SCL") -> str:
    """JWT válido con ``app_metadata`` mínimo (§8), firmado con la clave EC."""

    app_metadata: dict[str, str] = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return autenticacion.token(claves, sub=autenticacion.SUB_OPERADOR, app_metadata=app_metadata)


def cabecera(jwt: str) -> dict[str, str]:
    """Cabecera ``Authorization`` con el token ya firmado."""

    return {"Authorization": f"Bearer {jwt}"}
