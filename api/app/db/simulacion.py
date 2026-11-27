"""Repositorio SQL del avance de simulación (T13 · S5·S8 · §5.5, §7.4, §8).

La ruta ``POST /api/v1/simulacion/avanzar`` no escribe con SQL propio: esta capa
**llama una sola vez** a la función commiteada
``public.avanzar_simulacion_generador`` (``api/migraciones/010_generador.sql``)
con el origen constante ``MANUAL`` y le entrega los parámetros ya validados. Esa
función es la **única** entrada de generación: delega el reloj de demostración en
``public.avanzar_simulacion`` (``004_simulacion.sql``) y materializa la ventana
viva, de modo que el manual y el cron llaman a la misma entrada (§7.4). La
deduplicación, el conflicto de carga, el cerrojo y el estado terminal viven en
las funciones SQL, así que aquí no hay almacén de idempotencia paralelo ni una
segunda escritura: una transacción por avance.

Reglas que aplica esta capa:

- **Identidad ya verificada.** Recibe la ``Identidad`` de
  ``app.seguridad.jwt`` (``sub``, ``rol``, ``aeropuerto``), nunca claims crudos,
  el JSON de la petición ni el token. Solo el ``operador`` con aeropuerto
  avanza (§8) y su ``sub`` tiene que ser un UUID: es el alcance que la función
  compara con ``seguridad.uid()``. Un rol sin acceso, un operador sin
  aeropuerto y un sujeto que la base no puede castear se rechazan **antes** de
  abrir la conexión.
- **Guarda de privilegio antes de todo** (mismo diseño commiteado de
  ``app/db/estado.py`` y ``app/db/rampa.py``). La primera sentencia de la
  transacción valida la identidad **efectiva** de la conexión: debe disfrutar
  efectivamente de ``api_app`` (``USAGE``), ni la sesión ni el rol efectivo
  pueden ser superusuario ni ``BYPASSRLS``, no puede haber membresía en
  ``service_role``/``authenticator``/roles de lectura o escritura total, la
  sesión no puede ser dueña de las funciones del avance ni de las dos tablas
  nuevas (§7.4: el dueño podría reemplazar la función o saltarse RLS),
  ``row_security`` tiene que estar activo, RLS tiene que estar activa en
  ``simulacion`` y ``simulacion_ejecucion``, el rol debe poder *ejecutar* la
  entrada de generación y **no** debe poder escribir esas tablas por SQL
  directo. Si algo falla se levanta
  :class:`ErrorConfiguracionRepositorio` con un mensaje fijo y saneado **antes**
  de fijar el contexto y de llamar a la función: una conexión mal configurada
  falla cerrada y la ruta publica ``503 DEPENDENCIA_NO_DISPONIBLE``.
- **Contexto de transacción.** Fija ``TimeZone = UTC`` y los claims mínimos
  ``{"sub": …, "app_metadata": {"rol": …, "aeropuerto": …}}`` con
  ``set_config('request.jwt.claims', …, true)`` (§8). No fija
  ``request.corte_utc``: §4.2 publica ``meta.corte_utc: null`` para el avance y
  la función no lee un corte.
- **Llamada parametrizada.** ``p_pasos``, ``p_clave_idempotencia``,
  ``p_alcance`` y ``p_hasta_utc`` viajan como parámetros; ``p_origen`` es la
  constante ``'MANUAL'`` del contrato, nunca un valor de entrada. No se
  interpola nada en el SQL.
- **Estados documentados del motor.** ``api/datos/SIMULACION.md`` §9 fija el
  significado de cada estado SQL y esta capa los traduce a errores de dominio
  sin propagar texto del motor:

  ==========  ==========================================================
  ``LAT01``   conflicto de idempotencia (``409``)
  ``LAT02``   tope anterior al reloj (``400``)
  ``22023``   argumento fuera de rango (``400``)
  ``42501``   sin contexto de operador verificado (``403``)
  ``LAT03``   simulación no inicializada (``500``: fallo de operación)
  ``LAT04``   simulación ya inicializada (``500``)
  ``LAT05``   semilla ausente o vacía, ventana sin pasos (``500``)
  ``LAT06``   falta la semilla mínima del generador (``500``)
  otro``      fallo del motor o de la conexión (``503``)
  ==========  ==========================================================

Fuera de esta capa: HTTP, sobre, ``meta``, avisos, validación de la cabecera y
del cuerpo (``app.contrato.simulacion``), autenticación y el pool de conexiones.
"""

from __future__ import annotations

import json
import re
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Callable, Mapping

import psycopg
from psycopg import Connection

from app.servicios.rampa import AEROPUERTOS

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Roles del vocabulario controlado de ``AGENT.md`` §2.
ROLES: tuple[str, ...] = ("pasajero", "operador", "presentador")
#: Único rol con acceso a ``simulacion/avanzar`` según la matriz de §8.
ROL_CON_ACCESO = "operador"

#: Forma canónica de un UUID de Supabase Auth (el alcance de la función).
PATRON_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

#: Sentinela para distinguir «atributo ausente» de «atributo en ``None``».
_FALTA = object()

#: Mensaje único y saneado de la guarda: sin rol, DSN, claims ni tablas.
MENSAJE_CONFIGURACION = (
    "la conexión del repositorio no cumple el mínimo privilegio requerido (§8)."
)
#: Mensaje único del «no visible» de la función: no repite el estado del motor.
MENSAJE_CONTEXTO = (
    "el avance exige el contexto de un operador ya verificado por la ruta (§8)."
)
#: Mensaje único del conflicto de la clave (§5.5); la ruta publica el 409.
MENSAJE_CONFLICTO = "la clave de idempotencia ya se usó con otra carga (§5.5)."
#: Mensaje único de una simulación que no está lista para avanzar (LAT03–LAT05).
MENSAJE_OPERACION = (
    "la simulación no está lista para avanzar; revisa la inicialización del "
    "reloj (§7.4)."
)

_SQL_ZONA = "select set_config('TimeZone', 'UTC', true)"
_SQL_CLAIMS = "select set_config('request.jwt.claims', %s, true)"

#: Llamada única a la función commiteada de generación. ``p_origen`` es
#: constante del contrato; el resto viaja parametrizado (§7.4, §8).
SQL_AVANZAR = """
select public.avanzar_simulacion_generador(
    p_pasos              => %(pasos)s,
    p_clave_idempotencia => %(clave)s,
    p_origen             => 'MANUAL',
    p_alcance            => %(alcance)s,
    p_hasta_utc          => %(hasta_utc)s
) as datos
""".strip()

#: Guarda de privilegio de la conexión (mismo diseño que ``app/db/rampa.py``).
#: Es la **primera** sentencia de la transacción, no lleva parámetros y no lee
#: ninguna fila de dominio: solo catálogo del sistema. Devuelve un único
#: booleano; cualquier otra cosa (NULL, error del motor) se trata como fallo
#: cerrado.
SQL_GUARDA_PRIVILEGIO = """
select (
    -- 1. El rol efectivo es api_app o disfruta de sus privilegios (§8).
    --    `USAGE` exige la cadena con INHERIT: una membresía NOINHERIT no cuenta.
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
    -- 4. La sesión no es la identidad compartida del planificador ni el login
    --    de PostgREST: ninguna de las dos es una credencial del API (§8).
    and not exists (
        select 1
          from pg_roles r
         where r.rolname = 'authenticator'
           and pg_has_role(session_user, r.oid, 'MEMBER')
    )
    -- 5. La sesión no es dueña de las funciones del avance: podría reemplazarlas.
    and not exists (
        select 1
          from pg_proc p
         where p.oid in (
                   'public.avanzar_simulacion(integer, text, text, text, '
                   'timestamptz)'::regprocedure,
                   'public.avanzar_simulacion_generador(integer, text, text, '
                   'text, timestamptz, timestamptz)'::regprocedure
               )
           and pg_has_role(session_user, p.proowner, 'MEMBER')
    )
    -- 6. `row_security` activo: un propietario podría apagarlo en la sesión.
    and coalesce(current_setting('row_security', true), 'on') = 'on'
    -- 7. RLS activa en las dos relaciones nuevas (§8).
    and (
        select count(*) = 2 and bool_and(c.relrowsecurity)
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname in ('simulacion', 'simulacion_ejecucion')
    )
    -- 8. Sin riesgo de propiedad: el dueño omite RLS salvo FORCE.
    and not exists (
        select 1
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname in ('simulacion', 'simulacion_ejecucion')
           and pg_has_role(session_user, c.relowner, 'MEMBER')
    )
    -- 9. El rol efectivo puede ejecutar la entrada de generación.
    and has_function_privilege(
        current_user,
        'public.avanzar_simulacion_generador(integer, text, text, text, '
        'timestamptz, timestamptz)'::regprocedure,
        'EXECUTE'
    )
    -- 10. Y no puede escribir el reloj ni el registro de idempotencia por SQL
    --     directo: el único camino es la función `security definer` (§7.4).
    and not (
        has_table_privilege(current_user, 'public.simulacion', 'INSERT')
        or has_table_privilege(current_user, 'public.simulacion', 'UPDATE')
        or has_table_privilege(current_user, 'public.simulacion', 'DELETE')
        or has_table_privilege(current_user, 'public.simulacion_ejecucion', 'INSERT')
        or has_table_privilege(current_user, 'public.simulacion_ejecucion', 'UPDATE')
        or has_table_privilege(current_user, 'public.simulacion_ejecucion', 'DELETE')
    )
) as apto
""".strip()


class ErrorConsulta(ValueError):
    """Uso indebido del repositorio: entrada no verificada o no normalizable."""


class ErrorRolNoPermitido(ValueError):
    """El rol (o el contexto) de la identidad no puede avanzar la simulación (§8).

    Cubre al ``pasajero``, al ``presentador``, al ``operador`` sin aeropuerto y
    al sujeto que no es un UUID utilizable como alcance. Se levanta **antes** de
    abrir la conexión; la ruta lo traduce a ``SIN_PERMISO`` (403).
    """


class ErrorPeticion(ValueError):
    """La función rechazó un argumento del contrato (``LAT02``/``22023``).

    Lleva el campo y el motivo para el ``detalle`` de §4.3, nunca el texto del
    motor. La ruta lo publica como ``PETICION_INVALIDA`` (400).
    """

    def __init__(self, campo: str, motivo: str) -> None:
        self.campo = campo
        self.motivo = motivo
        super().__init__(f"{campo}: {motivo}")


class ErrorConflictoIdempotencia(RuntimeError):
    """La clave ya se usó con otra carga (``LAT01``, §5.5): ``409``."""


class ErrorOperacionSimulacion(RuntimeError):
    """La simulación no está lista (``LAT03``–``LAT06``): ``500``.

    Es un fallo de operación —falta inicializar el reloj, cargar la semilla de
    la demostración o la semilla mínima del generador—, no de la petición: se
    publica como error interno saneado y nunca como «no encontrado» ni como
    respuesta de dominio.
    """


class ErrorConfiguracionRepositorio(RuntimeError):
    """La conexión del repositorio no cumple el mínimo privilegio de §8.

    Fallo de despliegue: la ruta lo traduce al error de dependencia (503) y
    **nunca** a ``NO_ENCONTRADO``, ``SIN_PERMISO`` ni ``PETICION_INVALIDA``. Su
    mensaje es fijo (:data:`MENSAJE_CONFIGURACION`).
    """


#: Fábrica de conexiones por petición: entrega una conexión y la cierra o
#: devuelve al pool al salir. El repositorio nunca la cierra por su cuenta.
AbrirConexion = Callable[[], AbstractContextManager[Connection[Any]]]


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
    if rol not in ROLES:
        raise ErrorConsulta(f"rol: {rol!r} no está en {ROLES!r} (§2).")
    if aeropuerto is not None and aeropuerto not in AEROPUERTOS:
        raise ErrorConsulta(
            f"aeropuerto: {aeropuerto!r} no está en {AEROPUERTOS!r} (§2)."
        )
    return sub, str(rol), aeropuerto


def _verificar_contexto(rol: str, aeropuerto: str | None, sub: str) -> str:
    """§8: solo el operador con aeropuerto y un ``sub`` utilizable avanza.

    El alcance de la función es ``sub`` y la base lo castea a ``uuid``: un
    sujeto sin esa forma no puede tener contexto de operador, así que se
    rechaza como ``SIN_PERMISO`` antes de abrir la conexión (nunca como error
    del motor ni como 500).
    """

    if rol != ROL_CON_ACCESO or aeropuerto is None:
        raise ErrorRolNoPermitido(
            "el rol o el aeropuerto de la identidad no habilitan el avance de "
            "simulación (§8)."
        )
    if PATRON_UUID.fullmatch(sub) is None:
        raise ErrorRolNoPermitido(MENSAJE_CONTEXTO)
    return sub.lower()


def _claims_json(sub: str, rol: str, aeropuerto: str) -> str:
    """Claims mínimos de la transacción: solo ``sub`` y ``app_metadata`` de §8."""

    return json.dumps(
        {"sub": sub, "app_metadata": {"rol": rol, "aeropuerto": aeropuerto}},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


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
    """Fija zona y claims de la transacción (sin corte: §4.2 no lo publica)."""

    cur.execute(_SQL_ZONA)
    cur.execute(_SQL_CLAIMS, (claims,))


def _traducir(error: psycopg.Error) -> Exception:
    """Traduce el estado documentado del motor al error de dominio (§4.3).

    Nunca propaga el texto del motor: ``api/datos/SIMULACION.md`` §9 fija la
    tabla y aquí solo se elige el error, con mensajes propios y saneados.
    """

    estado = getattr(error, "sqlstate", None)
    if estado == "LAT01":
        return ErrorConflictoIdempotencia(MENSAJE_CONFLICTO)
    if estado == "LAT02":
        return ErrorPeticion("hasta_utc", "anterior_al_reloj")
    if estado == "22023":
        return ErrorPeticion("cuerpo", "argumento_fuera_de_rango")
    if estado == "42501":
        return ErrorRolNoPermitido(MENSAJE_CONTEXTO)
    if estado in ("LAT03", "LAT04", "LAT05", "LAT06"):
        return ErrorOperacionSimulacion(MENSAJE_OPERACION)
    # Cualquier otro estado es del motor o de la conexión: la ruta publica 503.
    from app.db.pool import ErrorAlmacen

    return ErrorAlmacen("no se pudo avanzar la simulación; revisa el almacén (§3).")


class RepositorioSimulacion:
    """Única llamada al avance de simulación bajo RLS (§5.5, §7.4, §8)."""

    def __init__(self, abrir: AbrirConexion) -> None:
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable que entregue una conexión.")
        self._abrir = abrir

    def avanzar(
        self,
        identidad: "Identidad",
        *,
        pasos: object,
        clave: object,
        hasta_utc: object = None,
    ) -> dict[str, Any]:
        """``datos`` de ``POST /api/v1/simulacion/avanzar`` (§5.5).

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``; ``pasos``,
        ``clave`` y ``hasta_utc`` ya vienen validados por el contrato
        (``app.contrato.simulacion``). Levanta :class:`ErrorRolNoPermitido`
        (``403``) **antes** de abrir la conexión, :class:`ErrorPeticion`
        (``400``), :class:`ErrorConflictoIdempotencia` (``409``),
        :class:`ErrorOperacionSimulacion` (``500``),
        :class:`ErrorConfiguracionRepositorio` y ``ErrorAlmacen`` (``503``).
        """

        sub, rol, aeropuerto = _identidad_verificada(identidad)
        alcance = _verificar_contexto(rol, aeropuerto, sub)
        if not isinstance(pasos, int) or isinstance(pasos, bool):
            raise ErrorConsulta("pasos: se esperaba el entero validado por el contrato.")
        if not isinstance(clave, str) or not clave:
            raise ErrorConsulta(
                "clave: se esperaba la clave de idempotencia ya normalizada (§5.5)."
            )
        claims = _claims_json(alcance, rol, str(aeropuerto))
        parametros = {
            "pasos": pasos,
            "clave": clave,
            "alcance": alcance,
            "hasta_utc": hasta_utc,
        }

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _fijar_contexto(cur, claims)
                    try:
                        cur.execute(SQL_AVANZAR, parametros)
                        fila = cur.fetchone()
                    except psycopg.Error as error:
                        raise _traducir(error) from None
                con.commit()
            except BaseException:
                con.rollback()
                raise

        if fila is None or not isinstance(fila[0], Mapping):
            raise ErrorConsulta(
                "la función del avance debía devolver un objeto jsonb con los "
                "ocho campos de §5.5."
            )
        return dict(fila[0])


__all__ = [
    "AbrirConexion",
    "ErrorConflictoIdempotencia",
    "ErrorConfiguracionRepositorio",
    "ErrorConsulta",
    "ErrorOperacionSimulacion",
    "ErrorPeticion",
    "ErrorRolNoPermitido",
    "MENSAJE_CONFIGURACION",
    "PATRON_UUID",
    "ROL_CON_ACCESO",
    "ROLES",
    "RepositorioSimulacion",
    "SQL_AVANZAR",
    "SQL_GUARDA_PRIVILEGIO",
]
