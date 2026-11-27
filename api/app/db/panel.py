"""Repositorio SQL del agregado de decisiones del panel (T3 · S1).

Sirve ``GET /api/v1/panel/decisiones`` sobre la auditoría
``public.decision_alerta`` de ``api/migraciones/011_decision_alerta.sql``, que
es la fuente única de las decisiones humanas de alerta (§5.6). Esta capa
**solo lee filas ya autorizadas**; el agregado lo calcula
``app.servicios.panel`` (el módulo puro que ya existía sin consumidor) y el
sobre ``Sobre[T]``, el estado HTTP y el ``ETag`` son de la ruta.

Reglas que aplica esta capa, las mismas de ``app.db.rampa`` y
``app.db.decision`` (de ahí se reutilizan, no se copian):

- **Guarda de privilegio antes de todo.** La primera sentencia de la transacción
  valida la identidad **efectiva** de la conexión y RLS en las relaciones que se
  leen: se reutiliza la guarda commiteada de ``app.db.decision``, que es la de
  ``app.db.rampa`` más ``decision_alerta``. Una comprobación de seguridad
  duplicada se desincroniza.
- **Alcance por rol, no por reimplementación.** La ruta entrega la identidad ya
  verificada; los claims se reconstruyen con
  ``app.db.rampa._claims_json`` (solo ``sub`` y ``app_metadata`` de §8) y se
  fijan con ``_fijar_contexto``. Las políticas de ``011`` y de ``003`` hacen el
  resto: el ``operador`` ve su aeropuerto y el ``presentador`` los dos, sin que
  esta capa escriba un ``where`` de alcance que pueda discrepar. El
  ``pasajero`` se rechaza **antes** de abrir la conexión, así que no sondea el
  almacén.
- **Una transacción por petición.** La guarda, el contexto, la lectura y el
  ``commit`` ocurren en un único ``with``; un error revierte la transacción
  completa.
- **Migración opcional, estado vacío explícito.** ``011_decision_alerta.sql`` es
  opcional en una instalación previa: la lectura de catálogo (``to_regclass``)
  lo detecta y esta capa devuelve **cero filas**. La ruta publica entonces el
  agregado en cero (``200``), nunca un ``404`` ni un cuerpo a medias: una tabla
  vacía no es un recurso inexistente.
- **Filas, no identificadores.** Cada fila se reduce a los cuatro campos que el
  agregado necesita (``decision``, ``tipo_alerta``, ``aeropuerto`` y la espera
  hasta la decisión). ``alerta_id``, ``equipaje_id``, ``vuelo_id``, ``motivo``,
  ``actor_sub`` y el puntaje **no salen de esta capa**: no viajan al agregado y
  no pueden viajar al cliente.
- **Forma validada antes de agregar.** :class:`~app.servicios.panel.RegistroDecision`
  comprueba catálogo, UTC y minutos finitos; una fila incoherente (una decisión
  anterior a su alerta, por ejemplo) levanta
  :class:`~app.servicios.panel.ErrorDecisiones`, que la ruta publica como
  ``500 ERROR_INTERNO`` saneado en vez de promediar un tiempo imposible.
- **Errores saneados.** Ningún mensaje de esta capa nombra roles, DSN, tablas ni
  credenciales; el catálogo de §4.3 lo publica la ruta.

Fuera de esta unidad: el SQL de la migración, la agregación, la autenticación,
el sobre y el alcance por aeropuerto como filtro explícito.
"""

from __future__ import annotations

import math
from contextlib import AbstractContextManager
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Callable

import psycopg
from psycopg import Connection

from app.db import decision as _decision
from app.db import rampa as _rampa
from app.servicios.panel import RegistroDecision

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Roles que leen la auditoría de decisiones: los mismos de ``011`` y de §8.
ROLES_QUE_LEEN: tuple[str, ...] = _decision.ROLES_QUE_LEEN

#: ¿Está instalada la auditoría de decisiones? Lectura de catálogo, no de dominio.
SQL_EXISTE_TABLA = _decision.SQL_EXISTE_TABLA

#: Única lectura: las cuatro columnas que el agregado necesita, en un orden
#: estable. No hay una tabla de agregados y no se lee ningún campo libre.
SQL_LEER_DECISIONES = """
select d.decision,
       a.tipo_alerta,
       d.aeropuerto,
       d.decidido_en - a.fecha_alerta_utc as espera
  from public.decision_alerta d
  join public.alerta a on a.alerta_id = d.alerta_id
 order by d.decidido_en, d.alerta_id
""".strip()

#: Errores reutilizados de las capas commiteadas.
ErrorConfiguracionRepositorio = _rampa.ErrorConfiguracionRepositorio
ErrorConsulta = _rampa.ErrorConsulta
ErrorRolNoPermitido = _decision.ErrorRolNoPermitido

#: Fábrica de conexiones; el repositorio nunca cierra la conexión por su cuenta.
AbrirConexion = Callable[[], AbstractContextManager[Connection[Any]]]


class ErrorRespuestaInesperada(RuntimeError):
    """La lectura devolvió una forma que el agregado no puede consumir.

    Es un fallo interno: la ruta publica ``500 ERROR_INTERNO`` saneado y nunca
    un agregado a medias.
    """


def _verificar_lectura_permitida(rol: str) -> None:
    """§8: solo ``operador`` y ``presentador`` leen la auditoría de decisiones."""

    if rol not in ROLES_QUE_LEEN:
        raise ErrorRolNoPermitido(
            "el rol de la identidad no tiene acceso al panel de decisiones (§8)."
        )


def _verificar_privilegio(cur: psycopg.Cursor[Any]) -> None:
    """Guarda commiteada de ``app.db.decision``: privilegio del API y RLS.

    Comprueba, como primera sentencia de la transacción, el rol efectivo
    (``api_app``), la ausencia de superusuario, ``BYPASSRLS`` y roles
    administrativos, ``row_security`` activo, RLS en las relaciones base y —lo
    que agrega esa capa— RLS activa en ``decision_alerta``. Esta unidad la
    reutiliza en lugar de repetirla.
    """

    _decision._verificar_privilegio(cur)


def _existe_tabla(cur: psycopg.Cursor[Any]) -> bool:
    cur.execute(SQL_EXISTE_TABLA)
    fila = cur.fetchone()
    return fila is not None and fila[0] is True


def _minutos(espera: object) -> float:
    """Espera hasta la decisión en minutos, desde el intervalo del motor."""

    if not isinstance(espera, timedelta):
        raise ErrorRespuestaInesperada("la espera de la decisión no es un intervalo.")
    minutos = espera.total_seconds() / 60.0
    if not math.isfinite(minutos):
        raise ErrorRespuestaInesperada("la espera de la decisión no es finita.")
    return minutos


def _registro_desde_fila(fila: tuple[Any, ...]) -> RegistroDecision:
    """Fila leída → registro del agregado; los identificadores se descartan."""

    if len(fila) != 4:
        raise ErrorRespuestaInesperada("la lectura no tiene las cuatro columnas.")
    decision, tipo_alerta, aeropuerto, espera = fila
    if not isinstance(aeropuerto, str):
        raise ErrorRespuestaInesperada("el aeropuerto de la decisión no es texto.")
    # ``RegistroDecision`` valida catálogo, aeropuerto y minutos; una espera
    # negativa (decisión anterior a la alerta) la rechaza el servicio.
    return RegistroDecision(
        decision=decision,
        tipo_alerta=tipo_alerta,
        aeropuerto=aeropuerto,
        minutos_hasta_decision=_minutos(espera),
    )


class RepositorioPanel:
    """Lectura de las decisiones autorizadas para el agregado del panel."""

    def __init__(self, abrir: AbrirConexion):
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable.")
        self._abrir = abrir

    @classmethod
    def desde_dsn(cls, dsn: str) -> "RepositorioPanel":
        """Repositorio que abre una conexión por petición desde un DSN."""

        def abrir() -> AbstractContextManager[Connection[Any]]:
            return psycopg.connect(dsn, autocommit=False, prepare_threshold=None)

        return cls(abrir)

    def registros(self, identidad: "Identidad") -> list[RegistroDecision]:
        """Decisiones visibles para la identidad, listas para agregar.

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``. El rechazo
        de rol ocurre **antes** de abrir la conexión; el alcance territorial lo
        aplican las políticas de RLS con los claims de ``app_metadata``.
        """

        sub, rol, aeropuerto = _rampa._identidad_verificada(identidad)
        _verificar_lectura_permitida(rol)
        claims = _rampa._claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _rampa._fijar_contexto(cur, claims)
                    if _existe_tabla(cur):
                        cur.execute(SQL_LEER_DECISIONES)
                        filas = cur.fetchall()
                    else:
                        # Sin la migración opcional no hay decisiones que leer:
                        # cero filas es el estado vacío, no un fallo.
                        filas = []
                con.commit()
            except BaseException:
                con.rollback()
                raise

        return [_registro_desde_fila(fila) for fila in filas]


__all__ = [
    "AbrirConexion",
    "ErrorConfiguracionRepositorio",
    "ErrorConsulta",
    "ErrorRespuestaInesperada",
    "ErrorRolNoPermitido",
    "ROLES_QUE_LEEN",
    "RepositorioPanel",
    "SQL_EXISTE_TABLA",
    "SQL_LEER_DECISIONES",
]
