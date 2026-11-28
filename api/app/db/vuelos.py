"""Repositorio SQL de lectura del perfil retrospectivo por vuelo (T26 · S7).

Sirve ``GET /api/v1/vuelos/{vuelo_id}/perfil`` sobre ``interno.perfil_vuelo`` de
``api/migraciones/013_perfil_vuelo.sql`` a través de su **única** capacidad
publicada, ``public.perfil_vuelo_de(text)``: una función ``security definer`` que
decide con los claims de ``AGENT.md`` §8 y devuelve el perfil de un vuelo o
``NULL``. Esta capa no arma el sobre ``Sobre[T]``, no decide el estado HTTP ni
emite ``ETag``: la ruta verifica el token, traduce los errores al catálogo de
§4.3 y publica el sobre único (§4.1).

Reglas que aplica esta capa, las mismas de ``app.db.rampa`` y ``app.db.modelo``
(de ahí se reutilizan, no se copian):

- **Guarda de privilegio antes de todo.** La primera sentencia de la transacción
  valida la identidad **efectiva** de la conexión: debe disfrutar de ``api_app``
  (``USAGE``, sin membresía ``NOINHERIT``), no ser superusuario ni ``BYPASSRLS``,
  no ser miembro de roles administrativos, no haber apagado ``row_security`` y
  encontrar RLS activa en ``public.vuelo`` y en ``interno.perfil_vuelo``. Agrega
  la garantía de mínimo privilegio de esta unidad: el rol de la petición **no**
  puede leer ``interno.perfil_vuelo`` por su cuenta, así que el único camino es
  el lector acotado. Si algo falla se levanta ``ErrorConfiguracionRepositorio``
  con un mensaje fijo y saneado **antes** de cualquier lectura de dominio.
- **Una transacción por petición.** La guarda, el contexto, la llamada a la
  función y el ``commit`` ocurren en un único ``with``; un error revierte la
  transacción completa.
- **Identidad verificada, claims reconstruidos.** Recibe la identidad que ya
  verificó ``app.seguridad.jwt`` (``sub``, ``rol``, ``aeropuerto``) y fija **solo**
  esos tres datos en ``request.jwt.claims`` con ``set_config(..., true)``. Nunca
  acepta el JSON de la petición, claims crudos ni el token.
- **Roles de lectura.** ``operador`` y ``presentador`` leen el perfil;
  ``pasajero`` se rechaza con ``ErrorRolNoPermitido`` **antes** de abrir la
  conexión, así que no sondea el almacén. La función falla cerrada igual con
  ``NULL``: el privilegio no depende solo de la guarda de la ruta.
- **Migración instalada.** La ausencia de ``013_perfil_vuelo.sql`` se detecta con
  una lectura de catálogo (``to_regprocedure``) y se publica como fallo de
  despliegue, nunca como «este vuelo no tiene perfil».
- **Sin perfil.** La función devuelve ``NULL`` cuando el vuelo no existe o no
  tiene perfil cargado; esta capa lo traduce a :class:`ErrorSinPerfil` y la ruta
  responde ``404 NO_ENCONTRADO`` **sin distinguir** los dos casos.
- **Forma validada antes de publicar.** :func:`perfil_desde_jsonb` acepta
  **exactamente** las claves del contrato, comprueba el formato del vuelo y del
  instante, números finitos y acotados y catálogos. Cualquier otra forma levanta
  :class:`ErrorRespuestaInesperada` y la ruta publica un ``500`` saneado.
- **Errores saneados.** Ningún mensaje de esta capa nombra roles, DSN, tablas ni
  credenciales; el catálogo de §4.3 lo publica la ruta.

Fuera de esta unidad: el SQL (``013_perfil_vuelo.sql``), la autenticación, el
sobre, los códigos HTTP, el ``ETag``/``304`` y la carga del lote
(``api/ml/cargar_perfiles.py``).
"""

from __future__ import annotations

import math
import re
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

import psycopg
from psycopg import Connection

from app.db import rampa as _rampa

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Roles que leen el perfil retrospectivo (§8): operador y presentador.
ROLES_QUE_LEEN: tuple[str, ...] = ("operador", "presentador")
#: Claves exactas del ``datos`` publicado, en su orden (§4.4).
CLAVES: tuple[str, ...] = (
    "vuelo_id",
    "perfil",
    "etiqueta",
    "silueta",
    "version_modelo",
    "lote",
    "calculado_en",
)
#: Formato de ``vuelo_id`` en el path y en el contrato (§4.2).
PATRON_VUELO = re.compile(r"^VUE-(?:\d{4}|9\d{10})$")
#: Forma de ``calculado_en`` en el contrato (§4.2).
PATRON_INSTANTE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
#: Formato del protocolo del lote (``kmeans++/…``; el ``+`` es del algoritmo).
PATRON_PROTOCOLO = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+/-]{0,63}$")
#: Formato del identificador de carga (``013``).
PATRON_LOTE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
#: Longitud máxima de la etiqueta; ``013`` usa el mismo tope.
LARGO_MAXIMO_ETIQUETA = 160

#: ¿Está instalada la única lectura del perfil? Lectura de catálogo: no lanza si
#: el nombre no existe y no lee ninguna fila de dominio.
SQL_EXISTE_LECTOR = (
    "select pg_catalog.to_regprocedure('public.perfil_vuelo_de(text)') is not null"
)

#: Única lectura: la función acotada de ``013``. No hay tabla en esta capa.
SQL_LEER_PERFIL = "select public.perfil_vuelo_de(%(vuelo_id)s)"

#: Guarda de privilegio de la conexión (mismo diseño que ``app.db.rampa``, con
#: las relaciones de esta unidad). Es la **primera** sentencia de la transacción,
#: no lleva parámetros y no lee ninguna fila de dominio: solo catálogo del
#: sistema. Devuelve un único booleano; cualquier otra cosa (NULL, error del
#: motor) se trata como fallo cerrado.
SQL_GUARDA_PRIVILEGIO = """
select (
    -- 1. El rol efectivo es api_app o disfruta de sus privilegios (§8).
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
    -- 5. RLS activa en la tabla de vuelos que respalda la FK del perfil.
    and (
        select count(*) = 1 and bool_and(c.relrowsecurity)
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname = 'vuelo'
    )
    -- 6. Sin riesgo de propiedad: el dueño omite RLS salvo FORCE.
    and not exists (
        select 1
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relkind = 'r'
           and c.relname = 'vuelo'
           and not c.relforcerowsecurity
           and pg_has_role(current_user, c.relowner, 'USAGE')
    )
    -- 7. La tabla del perfil está en `interno`, con RLS activa (fallo cerrado
    --    sin políticas) y sin riesgo de propiedad, y el rol de la petición no
    --    tiene privilegios de lectura: el único camino es la función acotada.
    and exists (
        select 1
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'interno'
           and c.relkind = 'r'
           and c.relname = 'perfil_vuelo'
           and c.relrowsecurity
           and not pg_has_role(current_user, c.relowner, 'USAGE')
    )
    and not exists (
        select 1
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'interno'
           and c.relname = 'perfil_vuelo'
           and pg_catalog.has_table_privilege(current_user, c.oid, 'SELECT')
    )
) as apto
""".strip()

#: Mensaje único y saneado cuando la migración del perfil no está instalada.
MENSAJE_SIN_LECTOR = (
    "el almacén no tiene instalada la lectura de perfiles de vuelo (§8)."
)

#: Errores reutilizados de la capa commiteada: una comprobación de seguridad
#: duplicada se desincroniza.
ErrorConsulta = _rampa.ErrorConsulta
ErrorRolNoPermitido = _rampa.ErrorRolNoPermitido
ErrorConfiguracionRepositorio = _rampa.ErrorConfiguracionRepositorio
MENSAJE_CONFIGURACION = _rampa.MENSAJE_CONFIGURACION


class ErrorSinPerfil(LookupError):
    """El vuelo no existe **o** no tiene perfil cargado.

    Un único error para ambos casos: el repositorio no distingue y no revela
    existencia. No es un fallo del almacén: la ruta lo publica como
    ``404 NO_ENCONTRADO``.
    """


class ErrorRespuestaInesperada(RuntimeError):
    """La función devolvió una forma que no es la del contrato (§4.4).

    Es un fallo interno: la ruta publica ``500 ERROR_INTERNO`` saneado y nunca
    un cuerpo a medias.
    """


@dataclass(frozen=True)
class PerfilVueloLeido:
    """Perfil retrospectivo de un vuelo, ya validado.

    ``como_dict`` devuelve **solo** las claves del contrato: ni el ``cluster``
    interno, ni el centroide, ni marcas del almacén viajan al cliente.
    """

    vuelo_id: str
    perfil: int
    etiqueta: str
    silueta: float
    version_modelo: str
    lote: str
    calculado_en: str

    def como_dict(self) -> dict[str, Any]:
        return {clave: getattr(self, clave) for clave in CLAVES}


def _numero_finito(valor: object) -> float | None:
    """Número finito, o ``None`` si no lo es (ni booleanos ni ``NaN``)."""

    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    numero = float(valor)
    return numero if math.isfinite(numero) else None


def _entero_positivo(valor: object) -> int | None:
    """Entero positivo; un booleano no es un número de perfil."""

    if isinstance(valor, bool) or not isinstance(valor, int):
        return None
    return valor if valor >= 1 else None


def perfil_desde_jsonb(valor: object) -> PerfilVueloLeido:
    """Valida la forma exacta del contrato y devuelve el registro tipado.

    No completa valores ni acepta claves de más: el contrato se cierra por los
    dos lados (``extra="forbid"`` en el modelo y esta comprobación aquí).
    """

    if not isinstance(valor, dict):
        raise ErrorRespuestaInesperada("la lectura no es un objeto JSON.")
    if set(valor) != set(CLAVES):
        raise ErrorRespuestaInesperada("la lectura no tiene las claves del contrato.")

    vuelo_id = valor["vuelo_id"]
    if not isinstance(vuelo_id, str) or not PATRON_VUELO.match(vuelo_id):
        raise ErrorRespuestaInesperada("el vuelo de la lectura no cumple el formato.")

    perfil = _entero_positivo(valor["perfil"])
    silueta = _numero_finito(valor["silueta"])
    if perfil is None or silueta is None:
        raise ErrorRespuestaInesperada("el perfil o la silueta no son válidos.")
    if silueta < -1 or silueta > 1:
        raise ErrorRespuestaInesperada("la silueta de la lectura está fuera de rango.")

    etiqueta = valor["etiqueta"]
    if (
        not isinstance(etiqueta, str)
        or not etiqueta
        or etiqueta != etiqueta.strip()
        or len(etiqueta) > LARGO_MAXIMO_ETIQUETA
    ):
        raise ErrorRespuestaInesperada("la etiqueta del perfil no es válida.")

    for clave, patron in (
        ("version_modelo", PATRON_PROTOCOLO),
        ("lote", PATRON_LOTE),
    ):
        texto = valor[clave]
        if not isinstance(texto, str) or not patron.match(texto):
            raise ErrorRespuestaInesperada(
                f"{clave} de la lectura no cumple el formato."
            )

    instante = valor["calculado_en"]
    if not isinstance(instante, str) or not PATRON_INSTANTE.match(instante):
        raise ErrorRespuestaInesperada("el instante del perfil no es UTC con Z.")

    return PerfilVueloLeido(
        vuelo_id=vuelo_id,
        perfil=perfil,
        etiqueta=etiqueta,
        silueta=silueta,
        version_modelo=str(valor["version_modelo"]),
        lote=str(valor["lote"]),
        calculado_en=instante,
    )


def _vuelo_valido(vuelo_id: object) -> str:
    if not isinstance(vuelo_id, str) or not PATRON_VUELO.match(vuelo_id):
        raise ErrorConsulta(
            f"vuelo_id: {vuelo_id!r} no cumple {PATRON_VUELO.pattern} (§4.2)."
        )
    return vuelo_id


def _verificar_lectura_permitida(rol: str) -> None:
    """§8: solo ``operador`` y ``presentador`` leen el perfil retrospectivo."""

    if rol not in ROLES_QUE_LEEN:
        raise ErrorRolNoPermitido(
            "el rol de la identidad no tiene acceso al perfil de vuelo (§8)."
        )


def _existe_lector(cur: psycopg.Cursor[Any]) -> bool:
    cur.execute(SQL_EXISTE_LECTOR)
    fila = cur.fetchone()
    return fila is not None and fila[0] is True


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


class RepositorioVuelos:
    """Lectura del perfil retrospectivo bajo la función acotada de ``013``."""

    def __init__(self, abrir: Callable[[], AbstractContextManager[Connection[Any]]]):
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable.")
        self._abrir = abrir

    @classmethod
    def desde_dsn(cls, dsn: str) -> "RepositorioVuelos":
        """Repositorio que abre una conexión por petición desde un DSN."""

        def abrir() -> AbstractContextManager[Connection[Any]]:
            return psycopg.connect(dsn, autocommit=False, prepare_threshold=None)

        return cls(abrir)

    def perfil(self, vuelo_id: str, identidad: "Identidad") -> PerfilVueloLeido:
        """Perfil del vuelo o :class:`ErrorSinPerfil`.

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``. El rechazo
        de rol y de formato ocurre **antes** de abrir la conexión, así que no
        sondea el almacén; el resto de las guardas las aplica la función
        acotada.
        """

        sub, rol, aeropuerto = _rampa._identidad_verificada(identidad)
        _verificar_lectura_permitida(rol)
        vuelo = _vuelo_valido(vuelo_id)
        claims = _rampa._claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _rampa._fijar_contexto(cur, claims)
                    if not _existe_lector(cur):
                        raise ErrorConfiguracionRepositorio(MENSAJE_SIN_LECTOR)
                    cur.execute(SQL_LEER_PERFIL, {"vuelo_id": vuelo})
                    fila = cur.fetchone()
                con.commit()
            except BaseException:
                con.rollback()
                raise

        if fila is None or fila[0] is None:
            raise ErrorSinPerfil(f"{vuelo}: no existe o no tiene perfil cargado.")
        return perfil_desde_jsonb(fila[0])


__all__ = [
    "CLAVES",
    "ErrorConfiguracionRepositorio",
    "ErrorConsulta",
    "ErrorRespuestaInesperada",
    "ErrorRolNoPermitido",
    "ErrorSinPerfil",
    "LARGO_MAXIMO_ETIQUETA",
    "MENSAJE_CONFIGURACION",
    "MENSAJE_SIN_LECTOR",
    "PATRON_INSTANTE",
    "PATRON_LOTE",
    "PATRON_PROTOCOLO",
    "PATRON_VUELO",
    "PerfilVueloLeido",
    "ROLES_QUE_LEEN",
    "RepositorioVuelos",
    "SQL_EXISTE_LECTOR",
    "SQL_GUARDA_PRIVILEGIO",
    "SQL_LEER_PERFIL",
    "perfil_desde_jsonb",
]
