"""Contrato HTTP único de la API v1 (``AGENT.md`` §4).

Un solo sobre de respuesta, un solo catálogo de error y un solo juego de
nombres de campo. Si un valor publicado aquí y ``AGENT.md`` divergen, se
corrigen el OpenAPI y ``AGENT.md`` en el mismo PR (§4, regla de oro).

- ``sobre``: ``Sobre[T]`` genérico con ``meta`` y ``avisos`` (§4.1, §4.2);
- ``errores``: catálogo de §4.3, manejadores HTTP comunes y sobre de error;
- ``modelos``: códigos de error, cuerpo de ``error`` y tipos de ``datos``.

La identidad del servicio (``API``, ``PREFIJO``, ``VERSION_API``) vive aquí para
que ``app/main.py`` y los routers no la dupliquen.
"""

from __future__ import annotations

#: Versión del segmento de ruta y de ``meta.api`` (§4.2, §9).
API = "v1"
#: Prefijo obligatorio de todas las rutas (§4.2, §5).
PREFIJO = f"/api/{API}"
#: Versión publicada del servicio; es la que informa ``GET /salud`` en ``datos``.
VERSION_API = "1.0.0"
