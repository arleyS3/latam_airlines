"""Aplicación del servicio LATAM Equipaje (``/api/v1``).

Reúne el esqueleto de ``T01``/``S2`` y el contrato único de ``T10``/``S3``: la
app, su ciclo de vida, los routers y los manejadores de error comunes de
``AGENT.md`` §4. El sobre, el catálogo de error y los tipos de ``datos`` viven
en ``app/contrato/`` y no se redefinen aquí: ``main`` solo los enchufa.

Las rutas protegidas del corte (estado de equipaje, listado, detalle y
decisión de rampa, Copiloto, avance de simulación, métricas publicadas del
modelo y perfil retrospectivo por vuelo) se publican desde sus routers. Cada una
declara como dependencia el alias limitado de ``app/seguridad/limites_http.py``
(``IdentidadConLectura``/``IdentidadConCopiloto``), que autentica y **después**
cobra el cubo de §8; la salud es pública y no cobra.

El limitador se instala **una sola vez por app** al construirla
(``instalar_limites``), antes de servir: fija el estado en ``app.state`` y
registra el manejador del ``429 LIMITE_EXCEDIDO``. Sin esa instalación el
rechazo del límite no tendría sobre de error, y un manejador agregado después
del arranque no se aplicaría. Dos apps nunca comparten cupos.

La superficie HTTP del navegador (T23 · S3/S5) también se instala aquí, desde
``app/http_config.py`` y solo con lo que publica el entorno: CORS restringido a
``LATAM_ORIGENES_PERMITIDOS``, cabeceras de endurecimiento (con HSTS solo en
``produccion``) y el tope de cuerpo ``LATAM_CUERPO_MAXIMO_BYTES`` que rechaza
antes de la ruta. Ninguna de esas piezas cambia una ruta, un modelo ni la forma
de una respuesta.

La documentación del contrato se sirve también aquí: ``/api/v1/openapi.json``
sin excepción y ``/api/v1/docs`` (Swagger UI) en **todos** los entornos, pública
y sin token, porque el contrato se publica para consultarlo. En ``produccion``
la UI se sirve en modo de **solo consulta** (``SWAGGER_SOLO_LECTURA``): se lee el
contrato, pero la página no dispara peticiones, no manda el documento a un
validador remoto y no guarda credenciales en el navegador. ReDoc sigue
reservada a ``local``/``demo`` (``/api/v1/redoc``). Ni la documentación ni su
modo tocan el contrato publicado, los permisos de las rutas o los límites.

El almacén es **perezoso** (``app/db/pool.py``): el pool nace en la primera
petición que lo necesita a partir de ``DATABASE_URL`` (la única configuración,
§3) y se cierra al apagar la app. Por eso el servicio arranca sin
``DATABASE_URL`` y ``GET /api/v1/salud`` responde sin base; ``import app.main``
tampoco arrastra el driver de Postgres.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.contrato import PREFIJO, VERSION_API
from app.contrato.errores import registrar_manejadores
from app.db import pool
from app.http_config import instalar_http
from app.routers import (
    copiloto,
    equipajes,
    modelo,
    panel,
    rampa,
    salud,
    simulacion,
    vuelos,
)
from app.seguridad.limites_http import instalar_limites

PUBLICO = "LATAM Equipaje · API"

#: ``path_format`` de cada ruta publicada → ``meta.recurso`` (§4.2).
#:
#: Los manejadores de error lo usan para informar el recurso real de la
#: petición. Un router nuevo agrega su entrada aquí al incluirse.
RECURSOS: dict[str, str] = {
    f"{PREFIJO}{salud.RUTA}": salud.RECURSO,
    f"{PREFIJO}{equipajes.RUTA}": equipajes.RECURSO,
    f"{PREFIJO}{rampa.RUTA_LISTA}": rampa.RECURSO_LISTA,
    f"{PREFIJO}{rampa.RUTA_DETALLE}": rampa.RECURSO_DETALLE,
    f"{PREFIJO}{rampa.RUTA_DECISION}": rampa.RECURSO_DECISION,
    f"{PREFIJO}{rampa.RUTA_RUTA}": rampa.RECURSO_RUTA,
    f"{PREFIJO}{copiloto.RUTA}": copiloto.RECURSO,
    f"{PREFIJO}{simulacion.RUTA}": simulacion.RECURSO,
    f"{PREFIJO}{modelo.RUTA}": modelo.RECURSO,
    f"{PREFIJO}{panel.RUTA}": panel.RECURSO,
    f"{PREFIJO}{vuelos.RUTA}": vuelos.RECURSO,
}

#: Parámetros de Swagger UI cuando ``/api/v1/docs`` se publica en ``produccion``.
#:
#: La página es pública y de **solo consulta**: ``supportedSubmitMethods`` vacío
#: deja la UI sin ningún método ejecutable (no hay «Try it out» que dispare una
#: llamada), ``validatorUrl: null`` impide que el documento y la URL del servicio
#: viajen al validador remoto de swagger.io, y ``persistAuthorization: false``
#: evita que una credencial quede guardada en el navegador. Fuera de
#: ``produccion`` no se aplica: ``local``/``demo`` conservan la UI interactiva
#: para probar el servicio. Nada de esto cambia el OpenAPI publicado, los
#: permisos de las rutas ni el sobre de §4.1.
SWAGGER_SOLO_LECTURA: dict[str, object] = {
    "supportedSubmitMethods": [],
    "validatorUrl": None,
    "persistAuthorization": False,
}


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI) -> AsyncIterator[None]:
    """Ciclo de vida del servicio: no abre nada al arrancar.

    El pool de Postgres es perezoso (§3): la salud no lo necesita y la app debe
    arrancar sin ``DATABASE_URL``. Al apagar, si alguna petición lo abrió, se
    cierra aquí para no dejar conexiones vivas.
    """

    try:
        yield
    finally:
        pool.cerrar(app)


def crear_app() -> FastAPI:
    """Construye la aplicación leyendo ``ENTORNO`` (§3).

    ``/api/v1/docs`` se publica en todos los entornos; en ``produccion`` lo hace
    con ``SWAGGER_SOLO_LECTURA`` y sin ReDoc, fuera de ``produccion`` de forma
    interactiva y con ReDoc.
    """

    produccion = os.environ.get("ENTORNO", "local").strip().lower() == "produccion"
    app = FastAPI(
        title=PUBLICO,
        version=VERSION_API,
        openapi_url=f"{PREFIJO}/openapi.json",
        docs_url=f"{PREFIJO}/docs",
        redoc_url=None if produccion else f"{PREFIJO}/redoc",
        swagger_ui_parameters=dict(SWAGGER_SOLO_LECTURA) if produccion else None,
        lifespan=ciclo_de_vida,
    )
    registrar_manejadores(app, RECURSOS)
    app.include_router(salud.router, prefix=PREFIJO)
    app.include_router(equipajes.router, prefix=PREFIJO)
    app.include_router(rampa.router, prefix=PREFIJO)
    app.include_router(copiloto.router, prefix=PREFIJO)
    app.include_router(simulacion.router, prefix=PREFIJO)
    app.include_router(modelo.router, prefix=PREFIJO)
    app.include_router(panel.router, prefix=PREFIJO)
    app.include_router(vuelos.router, prefix=PREFIJO)
    # §8: el límite por principal se instala una vez por app, antes de servir.
    instalar_limites(app)
    # T23 · S3/S5: CORS, cabeceras de seguridad y tope de cuerpo del entorno.
    instalar_http(app)
    return app


app = crear_app()
