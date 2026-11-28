"""Repositorio SQL de solo lectura de alertas de rampa (T07/T08 · S5·S7).

Rebanada de **solo lectura** para ``GET /api/v1/rampa/alertas`` (§5.3) y
``GET /api/v1/rampa/alertas/{id}`` (§5.4): lee Postgres con ``psycopg`` bajo el
rol ``api_app`` y las políticas ya commiteadas de
``api/migraciones/002_rls.sql`` y ``api/migraciones/003_alerta.sql``, y entrega
los registros ya autorizados a las capas puras commiteadas
(``app/servicios/paginacion_rampa.py`` de ``8c1d571`` y
``app/servicios/rampa.py`` de ``ba05e77``). No arma el sobre ``Sobre[T]``, no
decide el estado HTTP, no autentica ni emite ``ETag``: la ruta es quien verifica
el token, traduce los errores al catálogo de §4.3 y publica el sobre único
(§4.1).

Reglas que aplica esta capa:

- **Guarda de privilegio antes de todo** (mismo diseño commiteado de
  ``app/db/estado.py``, ``9d150fe``). La primera sentencia de la transacción
  valida la identidad **efectiva** de la conexión: debe disfrutar
  efectivamente de ``api_app`` (``USAGE``: una membresía ``NOINHERIT`` no
  cuenta), no ser superusuario ni ``BYPASSRLS``, no ser miembro de roles
  administrativos, no haber apagado ``row_security``, no ser propietaria de las
  relaciones leídas —el dueño omite RLS salvo ``FORCE``— y encontrar RLS activa
  en **``alerta``, ``nodo``, ``conexion``, ``equipaje`` y ``evento_escaneo``**
  (las dos últimas, solo para el ``motivo`` del detalle, ``T32``). Si algo falla
  se levanta
  :class:`ErrorConfiguracionRepositorio` con un mensaje fijo y saneado **antes**
  de fijar el contexto y de cualquier lectura de dominio: una conexión mal
  configurada falla cerrada.
- **Una transacción por petición.** La guarda, el contexto, las lecturas y el
  ``commit`` ocurren dentro de un único ``with`` de conexión; un error revierte
  la transacción completa. No hay segunda conexión ni otra transacción.
- **Identidad verificada, claims reconstruidos.** Recibe la identidad que ya
  verificó ``app.seguridad.jwt`` (``sub``, ``rol``, ``aeropuerto``) y fija
  **solo** esos tres datos en ``{"sub": …, "app_metadata": {"rol": …,
  "aeropuerto": …}}`` con ``set_config('request.jwt.claims', …, true)`` (§8).
  Nunca acepta el JSON de la petición, claims crudos, ``user_metadata`` ni el
  token; la validación es estructural para no arrastrar PyJWT a esta capa.
- **Sin corte propio.** §5.3 publica ``meta.corte_utc: null`` y §5.4 usa
  ``fecha_alerta_utc`` de la alerta como corte del detalle; ninguna de las dos
  rutas recibe un ``corte``. Por eso **no** se fija ``request.corte_utc``: las
  políticas de ``003_alerta.sql`` usan ``seguridad.corte_utc()``, que sin el GUC
  vale ``now()``, así que una alerta futura nunca se adelanta y el reloj del
  proceso web no participa.
- **Listado keyset acotado** (§5.3, §4.2). Reutiliza la capa pura: valida
  ``limite`` (1–200, 50 por defecto), el aeropuerto y los filtros
  (``estado``/``prioridad``) y decodifica el cursor **antes de abrir la
  conexión**; la consulta usa ``ORDER BY (prioridad = 'ALTA') DESC,
  fecha_alerta_utc DESC, alerta_id ASC`` —la forma exacta del índice
  ``alerta_rampa_listado_idx``— con la continuación keyset
  ``(prioridad = 'ALTA') < :cursor_es_alta`` **o** igualdad de esa marca y
  ``(fecha_alerta_utc < :cursor_fecha OR (fecha_alerta_utc = :cursor_fecha AND
  alerta_id > :cursor_alerta))`` (fecha descendente, id ascendente). Se piden
  ``limite + 1`` filas como máximo, nunca la tabla completa, y solo las diez
  columnas que publica §5.3; la página final y el ``siguiente_cursor`` los
  compone ``paginar_alertas``.
- **Filtros y valores parametrizados.** Ningún valor del cliente se interpola
  en el SQL: aeropuerto, filtros, posición del cursor y límite viajan como
  parámetros ``psycopg``. El orden usa la constante de catálogo ``'ALTA'``, no
  un valor de entrada.
- **Detalle con grafo acotado.** La alerta se lee por ``alerta_id`` con las
  mismas diez columnas; el grafo se lee **solo del aeropuerto de la alerta**
  (``nodo.aeropuerto = …`` y ``conexion`` cuyo nodo de origen es de ese
  aeropuerto, ``disponible``). El :class:`~app.servicios.centinela.Grafo` se
  arma con los mismos invariantes que ``cargar_grafo`` (vecinos ordenados por
  destino y ``minutos_por_metro_min`` = mínimo de ``tiempo_min / distancia_m``
  entre arcos activos con distancia > 0), pero sobre las filas que RLS deja
  ver; la composición ``ruta``/``riesgo`` la resuelve ``componer_detalle``.
- **What-if de cierre (``S12``).** :meth:`RepositorioRampa.evaluar_ruta` lee el
  aeropuerto del **nodo de origen** (RLS: el operador solo ve el suyo; un nodo
  ajeno o inexistente es el mismo ``ErrorNodoNoVisible``), carga **solo** los
  arcos de ese aeropuerto y delega en
  ``app.servicios.cierre.evaluar_cierre``. El catálogo visible de nodos se
  incluye para que el cierre aplique sus propias validaciones (nodo
  desconocido, arco inexistente, cierre entre aeropuertos) y para informar un
  cruce como ``SIN_RUTA_INTERNA``; ninguna arista cruza de aeropuerto, así que
  A* nunca mezcla grafos y el what-if no escribe nada.
- **Motivo y antigüedad en la misma sentencia (``T32`` · S3).** El detalle lee
  la alerta, el corte efectivo de la petición (``seguridad.corte_utc()``), la
  facturación del equipaje y la última lectura confirmada **anterior o igual** a
  ``fecha_alerta_utc`` con su ``nombre_zona`` en **una sola** sentencia y una
  sola transacción: no hay consulta extra, el listado no cambia y la capa pura
  compone ``motivo`` y ``antiguedad_min``. Un escaneo posterior a la alerta no
  explica por qué se emitió y no se usa como referencia.
- **Riesgo opcional por el lector acotado (``T16``).** Después de que la alerta
  quedó autorizada y el grafo leído, y **solo** para ``operador`` (rol que
  recibe el puntaje según §8), la misma transacción llama a
  ``public.riesgo_publicado_alerta(%(alerta_id)s)`` de
  ``api/migraciones/007_publicacion_riesgo.sql``: ejecución de la función
  *security definer* que ya aplica sus guardas de canal, par exacto,
  procedencia held-out, prueba de transacción y observación previa a la marca
  de la alerta. Esta capa **no** lee ``puntaje_riesgo`` ni
  ``publicacion_puntaje_riesgo``, no filtra por su cuenta y no reimplementa la
  evidencia. ``presentador``, ``pasajero``, el listado, una alerta invisible o
  inexistente y un operador fuera de alcance **no invocan** el lector: sin fila
  autorizada no hay llamada. La migración ``007`` es **opcional**: una lectura
  de catálogo (``to_regprocedure``) detecta su ausencia sin invocar la función
  y sin caer en ninguna consulta sin acotar; en ese caso —y cuando la función
  devuelve ``NULL``— la ruta publica la variante genérica ``disponible:
  false`` con su ``motivo`` (§5.4). Cualquier otro error del motor se propaga:
  no se confunde con «no hay puntaje».
- **Forma validada antes de publicar.** :func:`riesgo_desde_lectura` acepta
  **exactamente** las seis claves públicas de §5.4, comprueba números finitos,
  ``supera_umbral`` coherente con ``puntaje >= umbral`` (inclusivo), modelo
  verificado y ``corte_utc`` en UTC con ``Z`` no posterior a la alerta;
  cualquier otra forma degrada a la variante genérica. La causa de la
  degradación es interna: ``como_dict`` publica solo ``disponible`` y
  ``motivo``.
- **Alcance territorial del operador.** El operador solicita su aeropuerto o
  ninguno; un ``airport`` del catálogo que no sea el suyo es
  :class:`ErrorFueraDeAlcance` (``SIN_PERMISO`` en la ruta) **antes** de abrir
  la conexión, sin consultar filas. ``presentador`` lee ambos y puede filtrar.
  RLS sigue siendo la defensa en profundidad de fila.
- **``pasajero`` sin acceso.** §8 le niega ``rampa/alertas`` y el detalle: se
  rechaza con :class:`ErrorRolNoPermitido` (``SIN_PERMISO`` en la ruta) **antes**
  de conectar, así que no hay sonda de existencia ni lectura de dominio.
- **Invisible es inexistente (tensión de contrato anotada).** Bajo RLS una
  alerta de otro aeropuerto y una ``alerta_id`` inexistente producen la **misma**
  :class:`ErrorNoVisible`, con la misma secuencia de sentencias: no hay sonda
  privilegiada ni consulta con ``service_role``. §5.4 distingue
  ``NO_ENCONTRADO`` de ``SIN_PERMISO`` para aeropuerto ajeno, pero la ruta no
  puede obtener esa distinción sin violar esa garantía; se conserva el 404
  indistinguible y la diferencia queda como tensión de contrato para el
  contrato/tarea de la ruta, no para esta capa.
- **Errores saneados.** El error de configuración es fijo (sin rol, DSN, tabla
  ni credencial) y ``ErrorNoVisible`` no nombra rol ni aeropuerto.

Fuera de esta unidad: HTTP/``main``, autenticación/autorización de la ruta,
sobre, avisos de la ruta, ``ETag``/``304``, el pool de conexiones (la fábrica
``abrir`` permite inyectar ``psycopg_pool.ConnectionPool.connection`` o una
conexión de prueba; :meth:`RepositorioRampa.desde_dsn` cubre el caso simple) y
la materialización del puntaje (lote offline de ``T16``).
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

import psycopg
from psycopg import Connection

from app.servicios.centinela import Arco, Grafo, Nodo
from app.servicios.cierre import EvaluacionCierre, evaluar_cierre
from app.servicios.paginacion_rampa import (
    PaginaAlertas,
    alcance_efectivo,
    decodificar_cursor,
    normalizar_limite,
    paginar_alertas,
)
from app.servicios.rampa import (
    AEROPUERTOS,
    PRIORIDADES,
    RIESGO_NO_DISPONIBLE_MOTIVO,
    AlertaAutorizada,
)
from app.servicios.riesgo import (
    CAUSA_SIN_REGISTRO,
    CLAVES_RIESGO_DISPONIBLE,
    MODELO_ESPERADO,
    RiesgoDisponible,
    RiesgoNoDisponiblePorCausa,
    puede_ver_puntaje,
)

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Roles del vocabulario controlado de ``AGENT.md`` §2. Se revalidan aquí
#: porque la identidad llega por estructura y el repositorio no debe confiar en
#: un objeto ajeno a la verificación.
ROLES: tuple[str, ...] = ("pasajero", "operador", "presentador")
#: Roles con acceso a ``rampa/alertas`` según la matriz de §8.
ROLES_CON_ACCESO: tuple[str, ...] = ("operador", "presentador")

#: Relaciones de ``public`` que esta capa lee: la guarda exige RLS activa en
#: todas y ninguna puede tener al rol de la petición como dueño (salvo FORCE).
RELACIONES_LEIDAS: tuple[str, ...] = (
    "alerta",
    "nodo",
    "conexion",
    "equipaje",
    "evento_escaneo",
)

#: Formato del path de §5.4.
PATRON_ALERTA = re.compile(r"^ALT-(?:\d{5}|9\d{12})$")

#: Formato del identificador de nodo del grafo (``SCL01``…``LIM07``, §6.1).
PATRON_NODO = re.compile(r"^[A-Z]{3}\d{2}$")

#: Sentinela para distinguir «atributo ausente» de «atributo en ``None``».
_FALTA = object()

_SQL_ZONA = "select set_config('TimeZone', 'UTC', true)"
_SQL_CLAIMS = "select set_config('request.jwt.claims', %s, true)"

#: Columnas explícitas del **listado** de §5.3, en el orden del contrato. Son
#: exactamente las que ``003_alerta.sql`` concede a ``api_app`` (sin ``caso_id``
#: ni ``origen_alerta``), así que nunca se usa ``SELECT *`` ni una columna no
#: publicada. El listado **no** gana consultas ni columnas por ``T32``: su forma
#: y su coste no cambian.
_COLUMNAS_ALERTA = (
    "alerta_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto, "
    "tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo, prioridad, estado_alerta"
)

SQL_LISTAR_ALERTAS = f"""
select {_COLUMNAS_ALERTA}
  from public.alerta
 where (%(airport)s::text is null or aeropuerto = %(airport)s::text)
   and (%(estado)s::text is null or estado_alerta = %(estado)s::text)
   and (%(prioridad)s::text is null or prioridad = %(prioridad)s::text)
   and (
       %(cursor_es_alta)s::boolean is null
       or (prioridad = 'ALTA') < %(cursor_es_alta)s::boolean
       or (
           (prioridad = 'ALTA') = %(cursor_es_alta)s::boolean
           and (
               fecha_alerta_utc < %(cursor_fecha)s::timestamptz
               or (
                   fecha_alerta_utc = %(cursor_fecha)s::timestamptz
                   and alerta_id > %(cursor_alerta)s::text
               )
           )
       )
   )
 order by (prioridad = 'ALTA') desc, fecha_alerta_utc desc, alerta_id asc
 limit %(limite)s
""".strip()

#: Detalle de §5.4 en **una sola** sentencia (``T32`` · S3): las diez columnas
#: publicadas, el corte efectivo de la petición (``seguridad.corte_utc()``, el
#: mismo que aplican las políticas) y los dos insumos del ``motivo``: la
#: facturación del equipaje y la última lectura confirmada con su
#: ``nombre_zona``. La lectura se acota a las lecturas **anteriores o iguales**
#: a ``fecha_alerta_utc`` (la marca del detalle): un escaneo posterior a la
#: alerta no explica por qué se emitió y nunca se usa como referencia. La
#: transacción es una sola, así que corte, alerta y motivo son coherentes.
SQL_LEER_ALERTA = """
select alerta.alerta_id,
       alerta.equipaje_id,
       alerta.vuelo_id,
       alerta.fecha_alerta_utc,
       alerta.aeropuerto,
       alerta.tipo_alerta,
       alerta.ultimo_nodo_confirmado,
       alerta.nodo_objetivo,
       alerta.prioridad,
       alerta.estado_alerta,
       seguridad.corte_utc() as corte_utc,
       equipaje.fecha_checkin_utc,
       ultima.fecha_hora_utc as ultima_lectura_utc,
       zona.nombre_zona as ultima_lectura_zona
  from public.alerta
  left join public.equipaje
    on equipaje.equipaje_id = alerta.equipaje_id
  left join lateral (
      select evento.fecha_hora_utc, evento.nodo_id
        from public.evento_escaneo evento
       where evento.equipaje_id = alerta.equipaje_id
         and evento.fecha_hora_utc <= alerta.fecha_alerta_utc
       order by evento.fecha_hora_utc desc, evento.evento_id desc
       limit 1
  ) ultima on true
  left join public.nodo zona on zona.nodo_id = ultima.nodo_id
 where alerta.alerta_id = %(alerta_id)s
""".strip()

SQL_LEER_NODOS = """
select nodo_id, aeropuerto, nombre_zona, x_m, y_m
  from public.nodo
 where aeropuerto = %(aeropuerto)s
 order by nodo_id
""".strip()

#: Un nodo del grafo del what-if: su aeropuerto decide qué arcos se cargan.
#: RLS sigue siendo la defensa en profundidad: al operador solo le devuelve los
#: nodos de su aeropuerto, y un nodo ajeno o inexistente produce el mismo
#: ``ErrorNodoNoVisible`` (§5.4: invisible es inexistente).
SQL_LEER_NODO = """
select nodo_id, aeropuerto
  from public.nodo
 where nodo_id = %(nodo_id)s
""".strip()

#: Catálogo visible completo de nodos. El what-if lo usa para validar el cierre
#: con las reglas de ``app.servicios.cierre`` (nodo desconocido, cierre entre
#: aeropuertos) y para informar el cruce como ``SIN_RUTA_INTERNA`` (§6.1). Los
#: arcos cargados siguen siendo **solo** los del aeropuerto del nodo de origen,
#: así que A* nunca abandona ese aeropuerto.
SQL_LEER_NODOS_VISIBLES = """
select nodo_id, aeropuerto, nombre_zona, x_m, y_m
  from public.nodo
 order by nodo_id
""".strip()

SQL_LEER_CONEXIONES = """
select c.conexion_id, c.nodo_origen, c.nodo_destino, c.distancia_m, c.tiempo_min
  from public.conexion c
  join public.nodo n on n.nodo_id = c.nodo_origen
 where c.disponible
   and n.aeropuerto = %(aeropuerto)s
 order by c.conexion_id
""".strip()

#: ¿Está instalado el lector opcional de ``T16``? Es una lectura de catálogo
#: (``to_regprocedure`` devuelve ``NULL`` en vez de lanzar si el nombre no
#: existe), no una consulta de dominio: no lee puntajes ni su evidencia y no
#: cae en ninguna búsqueda sin acotar. Se ejecuta antes de invocar la función
#: para que la ausencia de ``007_publicacion_riesgo.sql`` degrada a la variante
#: no disponible en vez de abortar la transacción con ``undefined_function``.
SQL_EXISTE_LECTOR_RIESGO = (
    "select pg_catalog.to_regprocedure("
    "'public.riesgo_publicado_alerta(text)'"
    ") is not null"
)

#: Única lectura del puntaje: la función acotada de ``007``, siempre por
#: parámetro y solo con el identificador de la alerta **ya autorizada**. No hay
#: tabla de puntaje ni de evidencia en esta capa: la función aplica las guardas
#: de canal, par exacto, procedencia, prueba de transacción y observación.
SQL_LEER_RIESGO = "select public.riesgo_publicado_alerta(%(alerta_id)s)"

#: Forma exacta de ``riesgo.corte_utc`` en la variante disponible (§4.2).
PATRON_CORTE_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

#: Mensaje único y saneado de la guarda de privilegio: no incluye rol, DSN,
#: claims, nombres de tabla ni credenciales, y no cambia según qué comprobación
#: falló.
MENSAJE_CONFIGURACION = (
    "la conexión del repositorio no cumple el mínimo privilegio requerido (§8)."
)

#: Guarda de privilegio de la conexión (mismo diseño que ``app/db/estado.py``).
#: Es la **primera** sentencia de la transacción, no lleva parámetros y no lee
#: ninguna fila de dominio: solo catálogo del sistema. Devuelve un único
#: booleano; cualquier otra cosa (NULL, error del motor) se trata como fallo
#: cerrado. Las cinco relaciones que enumera son las que este repositorio lee:
#: las tres del listado y del grafo más ``equipaje`` y ``evento_escaneo``, que
#: solo el detalle consulta para el ``motivo`` (``T32``).
SQL_GUARDA_PRIVILEGIO = """
select (
    -- 1. El rol efectivo es api_app o disfruta de sus privilegios (§8).
    --    `USAGE` exige la cadena con INHERIT: `MEMBER` aceptaría una membresía
    --    NOINHERIT que no habilita nada sin SET ROLE.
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
    -- 5. RLS activa en las cinco relaciones base que este repositorio lee.
    and (
        select count(*) = 5 and bool_and(c.relrowsecurity)
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname in ('alerta', 'nodo', 'conexion', 'equipaje',
                             'evento_escaneo')
    )
    -- 6. Sin riesgo de propiedad: el dueño omite RLS salvo FORCE.
    and not exists (
        select 1
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname in ('alerta', 'nodo', 'conexion', 'equipaje',
                             'evento_escaneo')
           and not c.relforcerowsecurity
           and pg_has_role(current_user, c.relowner, 'USAGE')
    )
) as apto
""".strip()


class ErrorConsulta(ValueError):
    """Uso indebido del repositorio: entrada no verificada o no normalizable.

    La ruta valida antes el path y los filtros (§4.3, ``PETICION_INVALIDA``) y
    solo entrega la identidad que ya verificó el JWT. Nunca se traduce en «no
    encontrado».
    """


class ErrorRolNoPermitido(ValueError):
    """El rol de la identidad no tiene acceso a ``rampa/alertas`` (§8).

    Se levanta antes de abrir la conexión, así que no sondea existencia ni
    revela si la alerta existe. La ruta lo traduce a ``SIN_PERMISO`` (403).
    """


class ErrorFueraDeAlcance(ValueError):
    """El ``airport`` pedido está fuera del alcance del operador (§8)."""


class ErrorConfiguracionRepositorio(RuntimeError):
    """La conexión del repositorio no cumple el mínimo privilegio de §8.

    Es un fallo de despliegue, no de la petición: la ruta lo traduce al error de
    dependencia del catálogo y **nunca** a ``NO_ENCONTRADO``, ``SIN_PERMISO`` ni
    ``PETICION_INVALIDA``. Su mensaje es fijo (:data:`MENSAJE_CONFIGURACION`).
    """


class ErrorNoVisible(LookupError):
    """La alerta no existe **o** no es visible para la identidad.

    Un único error para ambos casos: el repositorio no distingue y no revela
    existencia (§5.4, garantía de mínimo privilegio).
    """


class ErrorNodoNoVisible(LookupError):
    """El nodo de origen no existe **o** no es visible para la identidad.

    Es el mismo criterio de §5.4 aplicado al grafo: un nodo de otro aeropuerto
    y un ``nodo_id`` inexistente producen el mismo error, sin sonda
    privilegiada de existencia.
    """


@dataclass(frozen=True)
class DetalleAutorizado:
    """Insumos del detalle de §5.4: alerta autorizada, grafo y variante de riesgo.

    ``app.servicios.rampa.componer_detalle(alerta, grafo)`` compone el ``datos``
    final (incluida la variante genérica de ``riesgo``). ``riesgo`` trae la
    variante que resolvió el lector acotado de ``T16`` **solo** para
    ``operador``; es ``None`` para el resto de los roles, que no reciben la
    clave (§8), y en ese caso la composición conserva su variante genérica.
    """

    alerta: AlertaAutorizada
    grafo: Grafo
    riesgo: RiesgoDisponible | RiesgoNoDisponiblePorCausa | None = None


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
        raise ErrorConsulta(
            f"aeropuerto: {aeropuerto!r} no está en {AEROPUERTOS!r} (§2)."
        )
    return sub, str(rol), aeropuerto


def _verificar_acceso(rol: str) -> None:
    """§8: ``pasajero`` no accede a ``rampa/alertas`` ni a su detalle."""

    if rol not in ROLES_CON_ACCESO:
        raise ErrorRolNoPermitido(
            "el rol de la identidad no tiene acceso a las alertas de rampa (§8)."
        )


def _aeropuerto_efectivo(
    rol: str, solicitado: str | None, propio: str | None
) -> str | None:
    """Alcance territorial: el operador no puede pedir un aeropuerto ajeno."""

    if rol != "operador":
        return solicitado
    if propio is None:
        raise ErrorConsulta(
            "aeropuerto: el operador necesita el claim app_metadata.aeropuerto (§8)."
        )
    if solicitado is not None and solicitado != propio:
        raise ErrorFueraDeAlcance(
            "el aeropuerto solicitado está fuera del alcance del operador (§8)."
        )
    return propio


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


def _alerta_valida(alerta_id: object) -> str:
    if not isinstance(alerta_id, str) or not PATRON_ALERTA.match(alerta_id):
        raise ErrorConsulta(
            f"alerta_id: {alerta_id!r} no cumple {PATRON_ALERTA.pattern} (§5.4)."
        )
    return alerta_id


def _nodo_valido(nodo_id: object) -> str:
    """Revalida el identificador de nodo antes de abrir la conexión (§6.1)."""

    if not isinstance(nodo_id, str) or not PATRON_NODO.match(nodo_id):
        raise ErrorConsulta(
            f"nodo_id: {nodo_id!r} no cumple {PATRON_NODO.pattern} (§6.1)."
        )
    return nodo_id


def _mensaje_nodo_no_visible(nodo_id: str) -> str:
    """Mensaje único para inexistente e invisible, sin rol ni aeropuerto."""

    return f"{nodo_id}: no existe o no es visible para esta identidad."


def _mensaje_no_visible(alerta_id: str) -> str:
    """Mensaje único para inexistente e invisible, sin rol ni aeropuerto."""

    return f"{alerta_id}: no existe o no es visible para esta identidad."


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


def _fijar_contexto(cur: psycopg.Cursor[Any], claims: str) -> None:
    """Fija zona y claims de la transacción (sin corte: §5.3/§5.4 no lo reciben)."""

    cur.execute(_SQL_ZONA)
    cur.execute(_SQL_CLAIMS, (claims,))


def _alerta_desde_fila(fila: tuple[Any, ...]) -> AlertaAutorizada:
    return AlertaAutorizada(
        alerta_id=fila[0],
        equipaje_id=fila[1],
        vuelo_id=fila[2],
        fecha_alerta_utc=fila[3],
        aeropuerto=fila[4],
        tipo_alerta=fila[5],
        ultimo_nodo_confirmado=fila[6],
        nodo_objetivo=fila[7],
        prioridad=fila[8],
        estado_alerta=fila[9],
    )


def _alerta_detalle_desde_fila(fila: tuple[Any, ...]) -> AlertaAutorizada:
    """Registro del detalle: las diez columnas públicas más los insumos del motivo.

    ``SQL_LEER_ALERTA`` añade, después de las diez columnas del contrato, el
    corte efectivo de la petición y los tres insumos del ``motivo`` (``T32`` ·
    S3). Son internos: ``AlertaAutorizada.como_dict`` sigue publicando solo los
    diez campos de §5.3/§5.4 y la composición los usa para ``motivo`` y
    ``antiguedad_min``.
    """

    return dataclasses.replace(
        _alerta_desde_fila(fila[:10]),
        corte_utc=fila[10],
        fecha_checkin_utc=fila[11],
        ultima_lectura_utc=fila[12],
        ultima_lectura_zona=fila[13],
    )


def _leer_alerta(
    cur: psycopg.Cursor[Any], alerta_id: str
) -> AlertaAutorizada | None:
    cur.execute(SQL_LEER_ALERTA, {"alerta_id": alerta_id})
    fila = cur.fetchone()
    return None if fila is None else _alerta_detalle_desde_fila(fila)


def _grafo_desde_filas(
    filas_nodos: list[tuple[Any, ...]], filas_arcos: list[tuple[Any, ...]]
) -> Grafo:
    """Arma el ``Grafo`` con los invariantes de ``centinela.cargar_grafo``.

    La diferencia es la fuente: aquí solo llegan las filas del aeropuerto que
    RLS autorizó, así que ``minutos_por_metro_min`` es el mínimo de ese
    subgrafo. Sigue siendo la cota consistente de §6.1 para los arcos que la
    búsqueda puede recorrer y no cambia la optimalidad ni el redondeo de la ruta.
    """

    nodos = MappingProxyType(
        {
            fila[0]: Nodo(
                nodo_id=fila[0],
                aeropuerto=fila[1],
                nombre_zona=fila[2],
                x_m=float(fila[3]),
                y_m=float(fila[4]),
            )
            for fila in filas_nodos
        }
    )
    agrupados: dict[str, list[Arco]] = {nodo_id: [] for nodo_id in nodos}
    for fila in filas_arcos:
        agrupados[fila[1]].append(
            Arco(
                nodo_destino=fila[2],
                tiempo_min=float(fila[4]),
                distancia_m=float(fila[3]),
            )
        )
    vecinos = MappingProxyType(
        {
            nodo_id: tuple(sorted(arcos, key=lambda arco: arco.nodo_destino))
            for nodo_id, arcos in agrupados.items()
        }
    )
    minutos_por_metro = min(
        (
            arco.tiempo_min / arco.distancia_m
            for arcos in vecinos.values()
            for arco in arcos
            if arco.distancia_m > 0
        ),
        default=0.0,
    )
    return Grafo(
        nodos=nodos,
        vecinos_por_nodo=vecinos,
        minutos_por_metro_min=minutos_por_metro,
    )


def _leer_grafo(cur: psycopg.Cursor[Any], aeropuerto: str) -> Grafo:
    cur.execute(SQL_LEER_NODOS, {"aeropuerto": aeropuerto})
    filas_nodos = cur.fetchall()
    cur.execute(SQL_LEER_CONEXIONES, {"aeropuerto": aeropuerto})
    filas_arcos = cur.fetchall()
    return _grafo_desde_filas(filas_nodos, filas_arcos)


def _riesgo_no_disponible() -> RiesgoNoDisponiblePorCausa:
    """Variante genérica de §5.4: solo ``disponible: false`` y el ``motivo``."""

    return RiesgoNoDisponiblePorCausa(
        motivo=RIESGO_NO_DISPONIBLE_MOTIVO, causa=CAUSA_SIN_REGISTRO
    )


def _es_numero_finito(valor: object) -> bool:
    """Un margen es un número finito: ``bool`` es subclase de ``int``, no cuenta.

    Es la misma regla que aplica ``app.servicios.riesgo`` sobre el registro
    persistido; aquí se replica como predicado puro local porque la variante
    disponible ya viene validada por el SQL y no necesita un
    :class:`~app.servicios.riesgo.PuntajePersistido` intermedio (cuyo
    ``disponible_desde`` no debe inventarse).
    """

    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False
    return math.isfinite(float(valor))


def _instante_utc(valor: object) -> datetime | None:
    """Parsea ``corte_utc`` en la única forma del contrato (§4.2) o ``None``."""

    if not isinstance(valor, str) or PATRON_CORTE_UTC.match(valor) is None:
        return None
    try:
        return datetime.strptime(valor, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def riesgo_desde_lectura(
    valor: object, alerta: AlertaAutorizada
) -> RiesgoDisponible | RiesgoNoDisponiblePorCausa:
    """Valida la variante disponible que devolvió el lector acotado (§5.4, §6.1).

    La función SQL de ``007`` ya exigió canal ``operador``, aeropuerto propio,
    par exacto, procedencia held-out, prueba de transacción y observación previa
    a la marca de la alerta. Aquí **no** se repite esa evidencia: se valida la
    forma publicada y se conserva el modelo de riesgo ya commiteado.

    Acepta **exactamente** las seis claves de :data:`CLAVES_RIESGO_DISPONIBLE` y
    devuelve :class:`~app.servicios.riesgo.RiesgoDisponible`. Cualquier otra
    cosa —claves internas o faltantes, ``disponible`` falso o no booleano,
    números no finitos o booleanos, ``supera_umbral`` incoherente con
    ``puntaje >= umbral`` (inclusivo), un modelo no verificado, un ``corte_utc``
    sin ``Z``/segundos o posterior a la alerta, o un valor que no es objeto—
    degrada a la variante genérica, sin lanzar excepción y sin filtrar la causa.
    """

    if not isinstance(valor, Mapping):
        return _riesgo_no_disponible()
    if set(valor) != set(CLAVES_RIESGO_DISPONIBLE):
        return _riesgo_no_disponible()
    if valor["disponible"] is not True:
        return _riesgo_no_disponible()
    puntaje = valor["puntaje"]
    umbral = valor["umbral"]
    if not _es_numero_finito(puntaje) or not _es_numero_finito(umbral):
        return _riesgo_no_disponible()
    if valor["modelo"] != MODELO_ESPERADO:
        return _riesgo_no_disponible()
    supera_umbral = valor["supera_umbral"]
    if not isinstance(supera_umbral, bool):
        return _riesgo_no_disponible()
    if supera_umbral != (float(puntaje) >= float(umbral)):
        return _riesgo_no_disponible()
    corte_utc = _instante_utc(valor["corte_utc"])
    if corte_utc is None or corte_utc > alerta.fecha_alerta_utc:
        return _riesgo_no_disponible()
    return RiesgoDisponible(
        puntaje=float(puntaje),
        umbral=float(umbral),
        modelo=MODELO_ESPERADO,
        corte_utc=corte_utc,
    )


def _leer_riesgo(
    cur: psycopg.Cursor[Any], alerta: AlertaAutorizada, rol: str
) -> RiesgoDisponible | RiesgoNoDisponiblePorCausa | None:
    """Resuelve ``riesgo`` con el lector acotado, solo donde corresponde.

    Se invoca **después** de que RLS autorizó la alerta y **solo** para el rol
    que recibe el puntaje según §8. Un rol sin puntaje no ejecuta la función ni
    la lectura de catálogo: devuelve ``None`` para que la ruta omita la clave.
    """

    if not puede_ver_puntaje(rol):
        return None
    cur.execute(SQL_EXISTE_LECTOR_RIESGO)
    fila = cur.fetchone()
    if fila is None or fila[0] is not True:
        # La migración opcional no está instalada: variante genérica, sin
        # invocar la función y sin ninguna consulta sin acotar.
        return _riesgo_no_disponible()
    cur.execute(SQL_LEER_RIESGO, {"alerta_id": alerta.alerta_id})
    fila = cur.fetchone()
    return riesgo_desde_lectura(None if fila is None else fila[0], alerta)


#: Fábrica de conexiones: un *context manager* que entrega una conexión y la
#: cierra o devuelve al pool al salir. El repositorio nunca la cierra por su
#: cuenta: ``psycopg_pool.ConnectionPool.connection`` y ``psycopg.connect``
#: cumplen el contrato.
AbrirConexion = Callable[[], AbstractContextManager[Connection[Any]]]


class RepositorioRampa:
    """Lecturas de alertas de rampa bajo RLS (§5.3, §5.4, §8)."""

    def __init__(self, abrir: AbrirConexion) -> None:
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable que entregue una conexión.")
        self._abrir = abrir

    @classmethod
    def desde_dsn(cls, dsn: str) -> "RepositorioRampa":
        """Repositorio que abre una conexión por petición desde un DSN.

        ``prepare_threshold=None`` porque el pooler en modo transacción (§3) no
        admite sentencias preparadas con nombre.
        """

        def abrir() -> AbstractContextManager[Connection[Any]]:
            return psycopg.connect(dsn, autocommit=False, prepare_threshold=None)

        return cls(abrir)

    def listar(
        self,
        identidad: "Identidad",
        *,
        aeropuerto: object = None,
        estado: object = None,
        prioridad: object = None,
        limite: object = None,
        cursor: object = None,
    ) -> PaginaAlertas:
        """``datos`` de ``GET /api/v1/rampa/alertas`` (§5.3, §4.2).

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``;
        ``aeropuerto``/``estado``/``prioridad``/``limite``/``cursor`` son los del
        query string. Levanta :class:`ErrorRolNoPermitido` (pasajero),
        :class:`ErrorFueraDeAlcance` (aeropuerto ajeno al operador),
        :class:`~app.servicios.paginacion_rampa.ErrorPaginacion`
        (``PETICION_INVALIDA``) o :class:`ErrorConsulta` **antes** de abrir la
        conexión, y :class:`ErrorConfiguracionRepositorio` si la conexión no
        cumple §8. La fila la decide RLS; esta capa no la vuelve a filtrar.
        """

        sub, rol, aeropuerto_identidad = _identidad_verificada(identidad)
        _verificar_acceso(rol)
        # Entrada de paginación validada antes de tocar la base: un cursor o un
        # filtro inválido no consume una conexión ni una transacción.
        limite_normalizado = normalizar_limite(limite)
        alcance = alcance_efectivo(
            aeropuerto=aeropuerto, estado=estado, prioridad=prioridad
        )
        posicion = (
            None
            if cursor is None
            else decodificar_cursor(
                cursor,
                aeropuerto=aeropuerto,
                estado=estado,
                prioridad=prioridad,
            )
        )
        aeropuerto_efectivo = _aeropuerto_efectivo(
            rol, alcance[0], aeropuerto_identidad
        )
        claims = _claims_json(sub, rol, aeropuerto_identidad)
        parametros = {
            "airport": aeropuerto_efectivo,
            "estado": alcance[1],
            "prioridad": alcance[2],
            "cursor_es_alta": (
                None if posicion is None else posicion.prioridad == PRIORIDADES[0]
            ),
            "cursor_fecha": None if posicion is None else posicion.fecha_alerta_utc,
            "cursor_alerta": None if posicion is None else posicion.alerta_id,
            # limit + 1: alcanza para saber si hay página siguiente sin traer
            # la tabla completa (§5.3, §4.2).
            "limite": limite_normalizado + 1,
        }

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _fijar_contexto(cur, claims)
                    cur.execute(SQL_LISTAR_ALERTAS, parametros)
                    filas = cur.fetchall()
                con.commit()
            except BaseException:
                con.rollback()
                raise

        alertas = [_alerta_desde_fila(fila) for fila in filas]
        # La capa pura commiteada decide orden, recorte, cursor y formato; la
        # consulta ya aplicó el mismo orden y el mismo keyset.
        return paginar_alertas(
            alertas,
            limite=limite,
            cursor=cursor,
            aeropuerto=aeropuerto,
            estado=estado,
            prioridad=prioridad,
        )

    def detalle(self, alerta_id: object, identidad: "Identidad") -> DetalleAutorizado:
        """Insumos de ``GET /api/v1/rampa/alertas/{id}`` (§5.4).

        Devuelve la alerta autorizada, el grafo acotado al aeropuerto de la
        alerta y —solo para ``operador``— la variante de ``riesgo`` que resolvió
        el lector acotado de ``T16``. ``app.servicios.rampa.componer_detalle``
        compone ``ruta``, ``riesgo`` y avisos. Levanta :class:`ErrorNoVisible`
        —sin distinguir inexistente de otro aeropuerto— si RLS no devuelve la
        fila; en ese caso el lector de riesgo **no** se invoca.
        """

        alerta_valida = _alerta_valida(alerta_id)
        sub, rol, aeropuerto = _identidad_verificada(identidad)
        _verificar_acceso(rol)
        claims = _claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _fijar_contexto(cur, claims)
                    alerta = _leer_alerta(cur, alerta_valida)
                    if alerta is None:
                        # Misma respuesta para inexistente e invisible: no hay
                        # sonda privilegiada de existencia (§5.4, §8).
                        raise ErrorNoVisible(_mensaje_no_visible(alerta_valida))
                    grafo = _leer_grafo(cur, alerta.aeropuerto)
                    # T16: solo con la alerta ya autorizada y solo para el rol
                    # que recibe el puntaje (§8); misma transacción y mismos
                    # claims reconstruidos.
                    riesgo = _leer_riesgo(cur, alerta, rol)
                con.commit()
            except BaseException:
                con.rollback()
                raise

        return DetalleAutorizado(alerta=alerta, grafo=grafo, riesgo=riesgo)

    def evaluar_ruta(
        self,
        identidad: "Identidad",
        origen: object,
        destino: object,
        *,
        aristas_cerradas: Sequence[object] = (),
        nodos_cerrados: Sequence[object] = (),
    ) -> EvaluacionCierre:
        """What-if de ``GET /api/v1/rampa/ruta`` (§6.1, S12).

        Carga el grafo del aeropuerto del **nodo de origen** desde las tablas
        ya commiteadas: los arcos son solo los de ese aeropuerto, así que A*
        nunca abandona el aeropuerto; el catálogo visible de nodos se incluye
        para que ``evaluar_cierre`` aplique sus propias reglas (nodo
        desconocido, arco inexistente, cierre entre aeropuertos) y para
        informar un cruce como ``SIN_RUTA_INTERNA``. Después delega el cálculo
        en ``app.servicios.cierre.evaluar_cierre``: aquí no se reimplementa ni
        la heurística ni la búsqueda.

        ``pasajero`` se rechaza con :class:`ErrorRolNoPermitido` y un operador
        sin aeropuerto con :class:`ErrorConsulta` **antes** de abrir la
        conexión; RLS confina al operador a su aeropuerto y un nodo invisible o
        inexistente produce el mismo :class:`ErrorNodoNoVisible`.
        """

        origen_valido = _nodo_valido(origen)
        destino_valido = _nodo_valido(destino)
        sub, rol, aeropuerto = _identidad_verificada(identidad)
        _verificar_acceso(rol)
        if rol == "operador" and aeropuerto is None:
            raise ErrorConsulta(
                "aeropuerto: el operador necesita el claim app_metadata.aeropuerto (§8)."
            )
        claims = _claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _fijar_contexto(cur, claims)
                    cur.execute(SQL_LEER_NODO, {"nodo_id": origen_valido})
                    fila = cur.fetchone()
                    if fila is None:
                        # Inexistente y ajeno son el mismo «no visible» (§5.4).
                        raise ErrorNodoNoVisible(
                            _mensaje_nodo_no_visible(origen_valido)
                        )
                    aeropuerto_origen = fila[1]
                    if rol == "operador" and aeropuerto_origen != aeropuerto:
                        raise ErrorFueraDeAlcance(
                            "el grafo pedido está fuera del alcance del operador (§8)."
                        )
                    cur.execute(SQL_LEER_NODOS_VISIBLES)
                    filas_nodos = cur.fetchall()
                    cur.execute(
                        SQL_LEER_CONEXIONES, {"aeropuerto": aeropuerto_origen}
                    )
                    filas_arcos = cur.fetchall()
                con.commit()
            except BaseException:
                con.rollback()
                raise

        # La búsqueda es pura y ocurre con la transacción ya cerrada.
        grafo = _grafo_desde_filas(filas_nodos, filas_arcos)
        return evaluar_cierre(
            grafo,
            origen_valido,
            destino_valido,
            aristas_cerradas=aristas_cerradas,
            nodos_cerrados=nodos_cerrados,
        )


__all__ = [
    "AbrirConexion",
    "DetalleAutorizado",
    "ErrorConfiguracionRepositorio",
    "ErrorConsulta",
    "ErrorFueraDeAlcance",
    "ErrorNodoNoVisible",
    "ErrorNoVisible",
    "ErrorRolNoPermitido",
    "MENSAJE_CONFIGURACION",
    "PATRON_ALERTA",
    "PATRON_NODO",
    "RELACIONES_LEIDAS",
    "ROLES",
    "ROLES_CON_ACCESO",
    "RepositorioRampa",
    "SQL_EXISTE_LECTOR_RIESGO",
    "SQL_GUARDA_PRIVILEGIO",
    "SQL_LEER_NODO",
    "SQL_LEER_NODOS_VISIBLES",
    "SQL_LEER_RIESGO",
    "riesgo_desde_lectura",
]
