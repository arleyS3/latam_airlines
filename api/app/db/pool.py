"""Pool de Postgres del proceso web, creado desde ``DATABASE_URL`` (§3, §8).

Este módulo es el lugar donde el servicio abre las conexiones **de sus
repositorios** al almacén. La única excepción es el catálogo documental:

- **La excepción, declarada: el catálogo del Copiloto.**
  ``app/servicios/documentos.py`` abre su **propia** conexión de solo lectura
  para leer ``public.documentos_conocimiento()`` cuando hay ``DATABASE_URL``,
  porque el lector es puro (TF-IDF) y no depende de ``app.state``. Es una
  conexión por proceso (el router cachea la base en ``app.state`` con cerrojo),
  usa :func:`opciones_de_conexion` y :data:`ESPERA_SEGUNDOS` de este módulo, y
  nunca escribe.

Reglas del pool:

- **Una sola configuración: ``DATABASE_URL``.**

- **Una sola configuración: ``DATABASE_URL``.** No se leen ``.env``, archivos de
  credenciales ni variables extra: el DSN llega del entorno del despliegue
  (§3) y el login debe ser uno **no privilegiado** que disfrute de los
  privilegios de ``api_app``. Nunca se conecta con ``service_role`` ni como
  propietario de las tablas (§8); si el DSN trae una credencial así, la guarda
  de ``app/db/estado.py`` falla cerrada y la ruta responde
  ``DEPENDENCIA_NO_DISPONIBLE`` en lugar de servir datos.
- **Perezoso y por app.** El pool no se crea al importar ni al arrancar: nace
  en la primera petición que lo necesita y se guarda en ``app.state``. Por eso
  ``GET /api/v1/salud`` sigue respondiendo sin base y el servicio arranca sin
  ``DATABASE_URL``.
- **Fallo cerrado y saneado.** Un DSN ausente, un pool que no logra abrir o un
  error del motor se convierten en :class:`ErrorAlmacen`, cuyo mensaje es fijo y
  no describe la conexión, el rol, el DSN ni la tabla: la ruta lo traduce a
  ``503 DEPENDENCIA_NO_DISPONIBLE`` (§4.3).
- **Sin sentencias preparadas con nombre.** El pooler en modo transacción de
  §3 no las admite, así que cada conexión se abre con
  ``prepare_threshold=None``.
- **Tope de ejecución por transacción.** Cada conexión nace con
  ``statement_timeout`` fijado por la configuración del pool (parámetro libpq
  ``options``), con un valor por defecto documentado de
  :data:`TIEMPO_MAXIMO_SENTENCIA_MS` (5 s). Una consulta lenta se cancela y la
  ruta publica el error del catálogo en lugar de dejar la petición colgada.
  ``tiempo_maximo_ms`` solo existe para que las pruebas puedan bajarlo; el
  servicio usa el valor por defecto.
- **Sin importar el driver al cargar el módulo.** ``psycopg`` y
  ``psycopg_pool`` se importan dentro de las funciones: ``import app.main`` no
  arrastra el driver y la salud puede probarse sin base instalada.

Fuera de este módulo quedan la autorización por rol, el sobre, el corte y la
proyección: ``app/db/estado.py`` conserva el SQL y ``app/routers/`` el contrato.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import Any, Callable, ContextManager, Iterator, Mapping

#: Variable de entorno que publica el DSN del almacén (§3). La única.
VARIABLE_DSN = "DATABASE_URL"
#: Atributo de ``app.state`` donde vive el pool ya abierto.
ATRIBUTO_POOL = "pool_db"
#: Tamaño del pool: una conexión lista y un techo pequeño para lecturas.
TAMANO_MINIMO = 1
TAMANO_MAXIMO = 4
#: Espera máxima, en segundos, para abrir el pool y para adquirir una conexión.
ESPERA_SEGUNDOS = 5.0
#: Tope de ejecución de **una** sentencia, en milisegundos (por transacción).
#:
#: Se aplica en la configuración del pool, así que toda transacción que use una
#: conexión del pool hereda el límite: una consulta que lo exceda se cancela en
#: el motor (``QueryCanceled``) y la ruta responde con el error del catálogo en
#: vez de quedar colgada. 5 s cubre con holgura las consultas del corte y corta
#: un bloqueo o un plan patológico mucho antes de que el cliente abandone.
TIEMPO_MAXIMO_SENTENCIA_MS = 5000

#: Mensaje único y saneado: no incluye DSN, usuario, host ni nombres de tabla.
MENSAJE_ALMACEN = (
    "no se pudo abrir una conexión al almacén configurado; "
    "revisa el despliegue de la base (§3, §8)."
)

_CANDADO = threading.Lock()


class ErrorAlmacen(RuntimeError):
    """El almacén no está disponible para esta petición (§4.3, 503).

    Cubre tres casos con el **mismo** mensaje fijo: falta ``DATABASE_URL``, el
    pool no logra abrirse o una sentencia falla con un error del motor. La ruta
    lo publica como ``DEPENDENCIA_NO_DISPONIBLE``; nunca como
    ``NO_ENCONTRADO`` ni ``SIN_PERMISO``, para no confundir un fallo de
    despliegue con la respuesta de dominio.
    """


def _drivers() -> tuple[Any, Any]:
    """Importa el driver en el primer uso (``import app.main`` no lo toca)."""

    import psycopg
    import psycopg_pool

    return psycopg, psycopg_pool


def dsn_desde_entorno(entorno: Mapping[str, str] | None = None) -> str:
    """DSN publicado en ``DATABASE_URL``; sin él, falla cerrado (§3)."""

    variables = os.environ if entorno is None else entorno
    dsn = (variables.get(VARIABLE_DSN) or "").strip()
    if not dsn:
        raise ErrorAlmacen(MENSAJE_ALMACEN)
    return dsn


def opciones_de_conexion(
    tiempo_maximo_ms: int = TIEMPO_MAXIMO_SENTENCIA_MS,
) -> dict[str, Any]:
    """Parámetros con los que nace cada conexión del pool.

    ``prepare_threshold=None`` respeta el pooler en modo transacción (§3) y
    ``options`` fija el ``statement_timeout`` de la sesión, que es el techo de
    cada sentencia de cualquier transacción sobre esa conexión. El tope nunca
    queda sin definir: un valor no positivo se rechaza en vez de desactivar la
    protección.
    """

    if tiempo_maximo_ms <= 0:
        raise ValueError("el statement_timeout debe ser positivo")
    return {
        "prepare_threshold": None,
        "options": f"-c statement_timeout={int(tiempo_maximo_ms)}",
    }


def crear_pool(
    dsn: str, *, tiempo_maximo_ms: int = TIEMPO_MAXIMO_SENTENCIA_MS
) -> Any:
    """Pool cerrado con la configuración de §3; ``open`` decide al usarlo."""

    _, psycopg_pool = _drivers()
    return psycopg_pool.ConnectionPool(
        conninfo=dsn,
        min_size=TAMANO_MINIMO,
        max_size=TAMANO_MAXIMO,
        open=False,
        timeout=ESPERA_SEGUNDOS,
        # Sin sentencias preparadas con nombre (pooler en modo transacción) y con
        # el tope de sentencia de `TIEMPO_MAXIMO_SENTENCIA_MS`.
        kwargs=opciones_de_conexion(tiempo_maximo_ms),
    )


def pool_de_la_app(app: Any) -> Any:
    """Pool abierto de la app (se crea una vez, desde ``DATABASE_URL``)."""

    pool = getattr(app.state, ATRIBUTO_POOL, None)
    if pool is not None:
        return pool
    with _CANDADO:
        pool = getattr(app.state, ATRIBUTO_POOL, None)
        if pool is not None:
            return pool
        candidato = crear_pool(dsn_desde_entorno())
        try:
            candidato.open(wait=True, timeout=ESPERA_SEGUNDOS)
        except Exception:
            candidato.close()
            raise ErrorAlmacen(MENSAJE_ALMACEN) from None
        setattr(app.state, ATRIBUTO_POOL, candidato)
        return candidato


def cerrar(app: Any) -> None:
    """Cierra el pool de la app al terminar su ciclo de vida, si existe.

    No importa el driver cuando no hay pool: la app que nunca consultó el
    almacén se apaga sin arrastrar ``psycopg``.
    """

    pool = getattr(app.state, ATRIBUTO_POOL, None)
    if pool is None:
        return
    setattr(app.state, ATRIBUTO_POOL, None)
    try:
        pool.close()
    except Exception:  # pragma: no cover - el cierre no debe romper el apagado
        pass


def abrir_conexiones(app: Any) -> Callable[[], ContextManager[Any]]:
    """Fábrica de conexiones por petición, compatible con ``RepositorioEstado``.

    El *context manager* que devuelve entrega una conexión del pool y la
    devuelve al pool al salir; la transacción la gobierna el repositorio. Los
    fallos del motor y del pool se convierten en :class:`ErrorAlmacen`, pero un
    error de dominio del cuerpo del ``with`` (por ejemplo el «no visible» de
    ``app/db/estado.py``) se propaga intacto: solo se traduce lo que es del
    almacén, nunca la decisión de dominio.
    """

    @contextmanager
    def abrir() -> Iterator[Any]:
        psycopg, _ = _drivers()
        pool = pool_de_la_app(app)
        try:
            with pool.connection() as conexion:
                yield conexion
        except psycopg.Error:
            # Los errores del pool (``PoolTimeout``, ``PoolClosed``,
            # ``TooManyRequests``) heredan de ``psycopg.Error``: no hace falta
            # enumerarlos, y cualquier otro error no se disfraza de almacén.
            raise ErrorAlmacen(MENSAJE_ALMACEN) from None

    return abrir
