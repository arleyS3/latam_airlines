"""Repositorio SQL del estado de un equipaje al corte (T11 · S3 · §5.1/§8).

Rebanada de **solo lectura** para ``GET /api/v1/equipajes/{codigo}/estado``: lee
en Postgres con ``psycopg`` bajo el rol ``api_app`` y las políticas ya
commiteadas de ``api/migraciones/002_rls.sql``, y entrega los registros ya
autorizados a la proyección pura de ``app/servicios/estado.py``. No arma el
sobre ``Sobre[T]``, no decide el estado HTTP, no emite ``ETag`` y no autentica:
la ruta es quien verifica el token, traduce los errores al catálogo de §4.3 y
publica el sobre único (§4.1).

Reglas que aplica esta capa:

- **Guarda de privilegio antes de todo.** La primera sentencia de la
  transacción valida la identidad **efectiva** de la conexión: debe ser
  ``api_app`` o disfrutar **efectivamente** de sus privilegios (``USAGE``:
  la membresía con ``INHERIT``; una membresía ``NOINHERIT``, que solo habilita
  ``SET ROLE``, no cuenta), no ser superusuario, no tener
  ``BYPASSRLS``, no ser miembro de roles administrativos (``service_role``,
  ``pg_read_all_data``, ``pg_write_all_data``), no haber apagado
  ``row_security``, no ser propietaria de las relaciones base que se leen
  —el dueño omite RLS salvo ``FORCE``— y encontrar RLS activa en
  ``equipaje``, ``evento_escaneo`` e ``incidencia``. Si algo falla, se levanta
  :class:`ErrorConfiguracionRepositorio` con un mensaje saneado **antes** de
  fijar el contexto de la petición y antes de cualquier lectura de dominio: una
  conexión mal configurada falla cerrada en lugar de saltarse las políticas.
- **Una transacción por petición.** Todo ocurre dentro de un único ``with`` de
  conexión: la guarda, el corte, la identidad, las lecturas y el ``commit``. No
  hay segunda conexión ni transacción implícita por sentencia.
- **Corte del servidor.** ``select least(coalesce(%s::timestamptz, now()), now())``
  decide el corte efectivo con el reloj de la base: sin ``corte`` el valor es
  ``now()``; un corte futuro se recorta a ``now()``; un corte histórico se
  respeta. El reloj del proceso no participa, así que la petición no puede
  adelantar actividad futura ni depende de la hora del contenedor web. El valor
  se fija en la misma transacción con
  ``set_config('request.corte_utc', …, true)`` (§8), que es el mismo GUC que leen
  las políticas y la vista ``incidencia_visible``.
- **Identidad verificada, claims reconstruidos.** Recibe la identidad que ya
  verificó ``app.seguridad.jwt`` (``Identidad``: ``sub``, ``rol``,
  ``aeropuerto``) y reconstruye **solo** esos tres datos en
  ``{"sub": …, "app_metadata": {"rol": …, "aeropuerto": …}}``, que fija con
  ``set_config('request.jwt.claims', …, true)``. Nunca acepta el JSON de la
  petición, claims crudos, ``user_metadata`` ni el token: un ``Mapping``, un
  texto o un sujeto que no sea un ``uuid`` se rechazan antes de abrir la
  conexión. La validación es estructural para no arrastrar PyJWT —dependencia
  exclusiva de la verificación del token— a esta capa.
- **Incidencia por la vista.** El detalle se lee de
  ``public.incidencia_visible`` (estado ya derivado al corte, sin fecha de
  resolución y sin rol ``presentador``); ``public.incidencia`` no es legible
  por el API (§8).
- **Invisible es inexistente.** Para la identidad de la petición, una fila que
  RLS no devuelve y un código que no existe producen la **misma**
  :class:`ErrorNoVisible`, con el mismo mensaje y la misma secuencia de
  sentencias: no hay sonda privilegiada de existencia ni consulta con
  ``service_role``. La ruta decide después el código del catálogo según el rol
  (``SIN_PERMISO``/``NO_ENCONTRADO``) sin poder distinguir ambos casos.
- **Lecturas parametrizadas** y solo de las columnas que el contrato publica
  (§9): ``equipaje_id``/``vuelo_id`` del equipaje, los nueve campos del evento
  (el ``resultado_lectura`` se conserva para que la proyección aplique «solo
  ``CONFIRMADO``») y los seis campos de la vista de incidencia.
- **Insumos para la proyección commiteada.** ``eventos`` e ``incidencias`` se
  entregan a ``proyectar_estado`` tal como llegan, ordenados por
  ``(fecha, id)``; el recorte a 20 y la regla de ``CONFIRMADO`` siguen siendo
  de la proyección, que es la única que decide el payload.

Fuera de esta unidad: autenticación/autorización de la ruta, ``min`` del corte
en el payload, sobre, avisos, ``ETag``/``304`` y el pool de conexiones (la
fábrica ``abrir`` permite inyectar ``psycopg_pool.ConnectionPool.connection`` o
una conexión de prueba; :meth:`RepositorioEstado.desde_dsn` cubre el caso simple).
"""

from __future__ import annotations

import json
import re
import uuid
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping

import psycopg
from psycopg import Connection

from app.servicios.estado import (
    EquipajeAutorizado,
    EstadoEquipaje,
    EventoEscaneo,
    IncidenciaVisible,
    proyectar_estado,
)

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Roles y aeropuertos del vocabulario controlado de ``AGENT.md`` §2. Se
#: revalidan aquí porque la identidad llega por estructura y el repositorio no
#: debe confiar en un objeto ajeno a la verificación.
ROLES: tuple[str, ...] = ("pasajero", "operador", "presentador")
AEROPUERTOS: tuple[str, ...] = ("SCL", "LIM")

#: Formato del path (§5.1).
PATRON_CODIGO = re.compile(r"^BAG-(?:\d{6}|9\d{12})$")

_SQL_ZONA = "select set_config('TimeZone', 'UTC', true)"
_SQL_CLAIMS = "select set_config('request.jwt.claims', %s, true)"
_SQL_CORTE = "select least(coalesce(%s::timestamptz, now()), now())"
_SQL_CORTE_GUC = "select set_config('request.corte_utc', %s, true)"
_SQL_EQUIPAJE = (
    "select equipaje_id, vuelo_id"
    " from public.equipaje where equipaje_id = %s"
)
_SQL_EVENTOS = (
    "select evento_id, equipaje_id, vuelo_id, nodo_id, aeropuerto, tipo_evento,"
    " fecha_hora_utc, tecnologia, resultado_lectura"
    " from public.evento_escaneo"
    " where equipaje_id = %s and fecha_hora_utc <= %s"
    " order by fecha_hora_utc, evento_id"
)
_SQL_INCIDENCIAS = (
    "select incidencia_id, equipaje_id, vuelo_id, fecha_reporte_utc,"
    " tipo_incidencia, estado_incidencia"
    " from public.incidencia_visible"
    " where equipaje_id = %s and fecha_reporte_utc <= %s"
    " order by fecha_reporte_utc, incidencia_id"
)

#: Sentinela para distinguir «atributo ausente» de «atributo en ``None``».
_FALTA = object()

#: Mensaje único y saneado de la guarda de privilegio: no incluye rol, DSN,
#: claims, nombres de tabla ni credenciales, y no cambia según qué comprobación
#: falló.
MENSAJE_CONFIGURACION = (
    "la conexión del repositorio no cumple el mínimo privilegio requerido (§8)."
)

#: Guarda de privilegio de la conexión. Es la **primera** sentencia de la
#: transacción, no lleva parámetros y no lee ninguna relación de dominio: solo
#: catálogo del sistema. Devuelve un único booleano; cualquier otra cosa (NULL,
#: error del motor) se trata como fallo cerrado.
SQL_GUARDA_PRIVILEGIO = """
select (
    -- 1. El rol efectivo es api_app o disfruta de sus privilegios (§8).
    --    `USAGE` exige la cadena con INHERIT: `MEMBER` aceptaría una membresía
    --    NOINHERIT que no habilita nada sin SET ROLE, y esa conexión no puede
    --    leer con las políticas del API.
    pg_has_role(current_user, 'api_app', 'USAGE')
    -- 2. Ni el rol de la sesión ni el efectivo son superusuario ni BYPASSRLS.
    and not exists (
        select 1
          from pg_roles r
         where r.rolname in (current_user, session_user)
           and (r.rolsuper or r.rolbypassrls)
    )
    -- 3. Sin membresía en roles administrativos que se saltan los controles.
    and not exists (
        select 1
          from pg_roles r
         where (r.rolsuper or r.rolbypassrls
                or r.rolname in ('service_role', 'pg_read_all_data',
                                 'pg_write_all_data'))
           and pg_has_role(current_user, r.oid, 'MEMBER')
    )
    -- 4. `row_security` activo: un propietario podría apagarlo en la sesión.
    and coalesce(current_setting('row_security', true), 'on') = 'on'
    -- 5. RLS activa en las tres relaciones base que este repositorio lee.
    and (
        select count(*) = 3 and bool_and(c.relrowsecurity)
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname in ('equipaje', 'evento_escaneo', 'incidencia')
    )
    -- 6. Sin riesgo de propiedad: el dueño omite RLS salvo FORCE.
    and not exists (
        select 1
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname in ('equipaje', 'evento_escaneo', 'incidencia')
           and not c.relforcerowsecurity
           and pg_has_role(current_user, c.relowner, 'USAGE')
    )
) as apto
""".strip()


class ErrorConsulta(ValueError):
    """Uso indebido del repositorio: entrada no verificada o no normalizable.

    Es un error de contrato del llamador, no un estado del equipaje: la ruta
    valida antes ``codigo`` y ``corte`` (§5.1, ``PETICION_INVALIDA``) y solo
    entrega la identidad que ya verificó el JWT. Nunca se traduce en «no
    encontrado», para no mezclar un código inexistente con una llamada mal
    formada.
    """


class ErrorConfiguracionRepositorio(RuntimeError):
    """La conexión del repositorio no cumple el mínimo privilegio de §8.

    Es un fallo de despliegue, no de la petición: la ruta lo traduce al error de
    dependencia del catálogo y **nunca** a ``NO_ENCONTRADO``, ``SIN_PERMISO`` ni
    ``PETICION_INVALIDA``. Su mensaje es fijo (:data:`MENSAJE_CONFIGURACION`) y
    no describe el rol, la conexión ni qué comprobación falló.
    """


class ErrorNoVisible(LookupError):
    """El equipaje no existe **o** no es visible para la identidad.

    Un único error para ambos casos: el repositorio no distingue y no revela
    existencia (§5.1, «mismo 403, sin revelar existencia»).
    """


def _identidad_verificada(identidad: object) -> tuple[str, str, str | None]:
    """Extrae ``sub``/``rol``/``aeropuerto`` de la identidad ya verificada (§8)."""

    if isinstance(identidad, (Mapping, str, bytes)) or identidad is None:
        raise ErrorConsulta(
            "se esperaba la identidad ya verificada de seguridad (§8), no claims "
            "crudos, JSON de la petición ni el token."
        )
    sub = getattr(identidad, "sub", _FALTA)
    rol = getattr(identidad, "rol", _FALTA)
    aeropuerto = getattr(identidad, "aeropuerto", _FALTA)
    if sub is _FALTA or rol is _FALTA or aeropuerto is _FALTA:
        raise ErrorConsulta(
            "la identidad debe exponer sub, rol y aeropuerto; falta alguno (§8)."
        )
    if not isinstance(sub, str) or not sub:
        raise ErrorConsulta("sub: se esperaba el sujeto verificado de Supabase Auth (§8).")
    try:
        uuid.UUID(sub)
    except (ValueError, TypeError, AttributeError):
        raise ErrorConsulta(
            "sub: se esperaba un uuid de Supabase Auth (§8); un sujeto que la base "
            "no puede castear dejaría la sesión sin identidad."
        ) from None
    if rol not in ROLES:
        raise ErrorConsulta(f"rol: {rol!r} no está en {ROLES!r} (§2).")
    if aeropuerto is not None and aeropuerto not in AEROPUERTOS:
        raise ErrorConsulta(f"aeropuerto: {aeropuerto!r} no está en {AEROPUERTOS!r} (§2).")
    return sub, str(rol), aeropuerto


def _claims_json(sub: str, rol: str, aeropuerto: str | None) -> str:
    """Claims mínimos de la transacción: solo ``sub`` y ``app_metadata`` de §8."""

    app_metadata: dict[str, str] = {"rol": rol}
    if aeropuerto is not None:
        app_metadata["aeropuerto"] = aeropuerto
    return json.dumps(
        {"sub": sub, "app_metadata": app_metadata},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _corte_normalizado(corte: object) -> datetime | None:
    """Corte solicitado en UTC, o ``None`` para que decida el servidor."""

    if corte is None:
        return None
    if not isinstance(corte, datetime):
        raise ErrorConsulta(
            f"corte: se esperaba datetime o None, llegó {type(corte).__name__}."
        )
    if corte.tzinfo is None or corte.utcoffset() is None:
        raise ErrorConsulta("corte: falta la zona horaria; toda fecha viaja en UTC (§2).")
    return corte.astimezone(timezone.utc)


def _codigo_valido(codigo: object) -> str:
    if not isinstance(codigo, str) or not PATRON_CODIGO.match(codigo):
        raise ErrorConsulta(
            f"codigo: {codigo!r} no cumple {PATRON_CODIGO.pattern} (§5.1)."
        )
    return codigo


def _mensaje_no_visible(codigo: str) -> str:
    """Mensaje único para inexistente e invisible, sin rol ni aeropuerto."""

    return f"{codigo}: no existe o no es visible para esta identidad."


def _verificar_privilegio(cur: psycopg.Cursor[Any]) -> None:
    """Falla cerrado si la identidad efectiva de la conexión no es la del API."""

    try:
        cur.execute(SQL_GUARDA_PRIVILEGIO)
        fila = cur.fetchone()
    except psycopg.Error:
        # El mensaje del motor puede nombrar roles o la conexión: no se propaga.
        raise ErrorConfiguracionRepositorio(MENSAJE_CONFIGURACION) from None
    if fila is None or fila[0] is not True:
        raise ErrorConfiguracionRepositorio(MENSAJE_CONFIGURACION)


def _fijar_contexto(
    cur: psycopg.Cursor[Any], claims: str, corte: datetime | None
) -> datetime:
    """Fija zona, claims y corte de la transacción y devuelve el corte efectivo."""

    cur.execute(_SQL_ZONA)
    cur.execute(_SQL_CLAIMS, (claims,))
    cur.execute(_SQL_CORTE, (corte,))
    fila = cur.fetchone()
    if fila is None:  # pragma: no cover - ``select`` siempre devuelve una fila
        raise psycopg.OperationalError("el servidor no devolvió el corte efectivo")
    efectivo: datetime = fila[0]
    # El GUC que leen las políticas y la vista se fija con el valor ya recortado
    # por el servidor, en la misma transacción (§8).
    cur.execute(_SQL_CORTE_GUC, (efectivo.isoformat(),))
    return efectivo.astimezone(timezone.utc)


def _leer_equipaje(cur: psycopg.Cursor[Any], codigo: str) -> EquipajeAutorizado | None:
    cur.execute(_SQL_EQUIPAJE, (codigo,))
    fila = cur.fetchone()
    if fila is None:
        return None
    return EquipajeAutorizado(equipaje_id=fila[0], vuelo_id=fila[1])


def _leer_eventos(
    cur: psycopg.Cursor[Any], codigo: str, corte: datetime
) -> list[EventoEscaneo]:
    cur.execute(_SQL_EVENTOS, (codigo, corte))
    return [
        EventoEscaneo(
            evento_id=fila[0],
            equipaje_id=fila[1],
            vuelo_id=fila[2],
            nodo_id=fila[3],
            aeropuerto=fila[4],
            tipo_evento=fila[5],
            fecha_hora_utc=fila[6],
            tecnologia=fila[7],
            resultado_lectura=fila[8],
        )
        for fila in cur.fetchall()
    ]


def _leer_incidencias(
    cur: psycopg.Cursor[Any], codigo: str, corte: datetime
) -> list[IncidenciaVisible]:
    cur.execute(_SQL_INCIDENCIAS, (codigo, corte))
    return [
        IncidenciaVisible(
            incidencia_id=fila[0],
            equipaje_id=fila[1],
            vuelo_id=fila[2],
            fecha_reporte_utc=fila[3],
            tipo_incidencia=fila[4],
            estado_incidencia=fila[5],
        )
        for fila in cur.fetchall()
    ]


#: Fábrica de conexiones: un *context manager* que entrega una conexión y la
#: cierra o devuelve al pool al salir. El repositorio nunca la cierra por su
#: cuenta: ``psycopg_pool.ConnectionPool.connection`` y ``psycopg.connect``
#: cumplen el contrato.
AbrirConexion = Callable[[], AbstractContextManager[Connection[Any]]]


class RepositorioEstado:
    """Lecturas del estado de un equipaje al corte efectivo (§5.1, §8)."""

    def __init__(self, abrir: AbrirConexion) -> None:
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable que entregue una conexión.")
        self._abrir = abrir

    @classmethod
    def desde_dsn(cls, dsn: str) -> "RepositorioEstado":
        """Repositorio que abre una conexión por petición desde un DSN.

        ``prepare_threshold=None`` porque el pooler en modo transacción (§3) no
        admite sentencias preparadas con nombre.
        """

        def abrir() -> AbstractContextManager[Connection[Any]]:
            return psycopg.connect(dsn, autocommit=False, prepare_threshold=None)

        return cls(abrir)

    def estado(
        self,
        codigo: str,
        identidad: "Identidad",
        corte_solicitado: datetime | None = None,
    ) -> EstadoEquipaje:
        """``datos`` de ``GET /api/v1/equipajes/{codigo}/estado`` al corte.

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``;
        ``corte_solicitado`` es el ``corte`` del query string (§5.1) y el
        servidor lo recorta con su propio reloj. Levanta :class:`ErrorNoVisible`
        si el equipaje no existe o no es visible para la identidad y
        :class:`ErrorConsulta` si la entrada no es la verificada.
        """

        codigo_valido = _codigo_valido(codigo)
        sub, rol, aeropuerto = _identidad_verificada(identidad)
        corte_pedido = _corte_normalizado(corte_solicitado)
        claims = _claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    # Antes de fijar claims/corte y de cualquier lectura (§8).
                    _verificar_privilegio(cur)
                    corte = _fijar_contexto(cur, claims, corte_pedido)
                    equipaje = _leer_equipaje(cur, codigo_valido)
                    if equipaje is None:
                        raise ErrorNoVisible(_mensaje_no_visible(codigo_valido))
                    eventos = _leer_eventos(cur, codigo_valido, corte)
                    incidencias = _leer_incidencias(cur, codigo_valido, corte)
                con.commit()
            except BaseException:
                con.rollback()
                raise

        # La proyección commiteada decide el payload: el repositorio no recorta,
        # no reordena ni vuelve a derivar el estado de la incidencia.
        return proyectar_estado(equipaje, corte, eventos, incidencias)
