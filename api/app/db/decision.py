"""Repositorio de la decisión humana de una alerta de rampa (T20 · S3·S5·S7).

Implementa la escritura y la lectura de ``POST``/``GET``
``/api/v1/rampa/alertas/{alerta_id}/decision`` sobre las piezas ya commiteadas,
sin reimplementarlas:

- ``api/migraciones/011_decision_alerta.sql`` publica la tabla de auditoría
  ``public.decision_alerta`` y la **única** función de escritura
  ``public.decidir_alerta(...)``. Esta capa no arma SQL de escritura: llama a la
  función, que resuelve contexto, repetición, conflicto y segunda decisión en una
  sola transacción (§4.2, §7.4, §8);
- ``app.db.rampa`` aporta la guarda de privilegio de la conexión, la validación
  estructural de la identidad ya verificada, la reconstrucción de los claims y el
  fijado del contexto de la transacción. Se reutilizan **esas** funciones, no una
  copia: una comprobación de seguridad duplicada se desincroniza;
- ``app.contrato.idempotencia`` es el único productor del alcance de idempotencia
  (``clave_de_almacen``) y de la huella canónica del cuerpo
  (``huella_del_cuerpo``). El alcance viaja a la función, que lo contrasta con el
  ``sub`` verificado; la huella se guarda tal cual y decide el ``409`` cuando la
  misma clave vuelve con otra carga.

Reglas que aplica esta capa:

- **Identidad y rol antes de la conexión.** Un ``pasajero`` no lee ni decide; un
  ``presentador`` lee la decisión y no decide (§8). Los rechazos de rol ocurren
  **antes** de abrir la conexión, así que no sondean existencia ni consumen base.
- **Invisible es inexistente.** La lectura va por RLS: la decisión de una alerta
  de otro aeropuerto y una ``alerta_id`` inexistente producen el mismo ``404``.
  En la escritura, la función filtra el aeropuerto del operador y responde el
  mismo rechazo para ambos casos (``LTD03``), sin sonda privilegiada.
- **Una transacción por petición.** La guarda, el contexto, la lectura o la
  llamada a la función y el ``commit`` ocurren en un único ``with``; un error
  revierte la transacción completa.
- **Migración opcional en la lectura del detalle.** La ruta del detalle consulta
  esta capa para saber si la alerta ya tiene decisión. Si
  ``011_decision_alerta.sql`` no está instalada, la lectura de catálogo
  (``to_regclass``) lo detecta y devuelve «sin decisión» en vez de fallar: una
  instalación sin la migración conserva el contrato previo. La escritura, en
  cambio, exige la función y falla cerrada (``503``) si falta: sin ella no hay
  decisión posible.
- **Respuesta validada antes de publicar.** El ``jsonb`` de la función se
  comprueba campo a campo; una forma inesperada levanta
  :class:`ErrorRespuestaInesperada` y la ruta publica ``500`` saneado, nunca un
  cuerpo a medias.
- **Errores saneados.** Ningún mensaje de esta capa nombra roles, DSN, tablas ni
  credenciales; el catálogo de §4.3 lo publica la ruta.

Fuera de esta unidad: el SQL, la autenticación, el sobre ``Sobre[T]``, los
códigos HTTP, el ``ETag`` y la composición del detalle.
"""

from __future__ import annotations

import math
import re
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.contrato.idempotencia import clave_de_almacen, huella_del_cuerpo
from app.db import rampa as _rampa
from app.servicios.rampa import AEROPUERTOS

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Catálogo de decisiones de la alerta (``011``).
DECISIONES: tuple[str, ...] = ("CONFIRMADA", "RECHAZADA", "ESCALADA")
#: Roles que deciden: solo el operador de su aeropuerto (§8).
ROLES_QUE_DECIDEN: tuple[str, ...] = ("operador",)
#: Roles que leen la decisión: la matriz de §8 para ``rampa/alertas/{id}``.
ROLES_QUE_LEEN: tuple[str, ...] = ("operador", "presentador")
#: Tope del motivo libre; el contrato y la tabla aplican el mismo límite.
MOTIVO_MAXIMO = 500
#: Mensaje único y saneado cuando la migración de escritura no está instalada.
MENSAJE_SIN_FUNCION = (
    "el almacén no tiene instalada la escritura de decisiones (§8)."
)
#: Patrón del ``alerta_id`` del contrato (§4.2); el mismo de ``app.db.rampa``.
PATRON_ALERTA = _rampa.PATRON_ALERTA
_PATRON_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_PATRON_INSTANTE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

#: ¿Está instalada la tabla de auditoría? Lectura de catálogo, no de dominio.
SQL_EXISTE_TABLA = "select pg_catalog.to_regclass('public.decision_alerta') is not null"

#: ¿Está instalada la función de escritura? ``to_regprocedure`` no lanza.
SQL_EXISTE_FUNCION = (
    "select pg_catalog.to_regprocedure("
    "'public.decidir_alerta(text, text, text, text, text, text, "
    "double precision, jsonb, boolean, double precision)') is not null"
)

#: RLS activa en la tabla de auditoría y sin riesgo de propiedad (el dueño omite
#: RLS salvo ``FORCE``). Mismo criterio que la guarda de ``app.db.rampa``.
SQL_RLS_DECISION = """
select case
    when pg_catalog.to_regclass('public.decision_alerta') is null then null
    else (
        select c.relrowsecurity
               and (
                   c.relforcerowsecurity
                   or not pg_catalog.pg_has_role(
                       current_user, c.relowner, 'USAGE'
                   )
               )
          from pg_catalog.pg_class c
          join pg_catalog.pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public'
           and c.relname = 'decision_alerta'
           and c.relkind = 'r'
    )
end
""".strip()

#: Columnas publicadas de la decisión: exactamente las que concede ``011`` al rol
#: del API (sin ``actor_sub``, alcance, clave ni huella).
_COLUMNAS_DECISION = (
    "decision_id, alerta_id, decision, aeropuerto, decidido_en, motivo, "
    "ruta_minutos, ruta_pasos, riesgo_mostrado, riesgo_puntaje"
)

SQL_LEER_DECISION = f"""
select {_COLUMNAS_DECISION}
  from public.decision_alerta
 where alerta_id = %(alerta_id)s
""".strip()

#: Única escritura: la función ``security definer`` de ``011``. Todos los valores
#: viajan parametrizados; la función decide repetición, conflicto, autorización y
#: estado.
SQL_DECIDIR = """
select public.decidir_alerta(
    %(alerta_id)s,
    %(decision)s,
    %(motivo)s,
    %(clave)s,
    %(alcance)s,
    %(huella)s,
    %(ruta_minutos)s,
    %(ruta_pasos)s,
    %(riesgo_mostrado)s,
    %(riesgo_puntaje)s
)
""".strip()

#: Forma de ``decidido_en`` (§4.2).
FORMATO_INSTANTE = "%Y-%m-%dT%H:%M:%SZ"


class ErrorRolNoPermitido(ValueError):
    """El rol de la identidad no puede leer o no puede decidir (§8).

    Se levanta antes de abrir la conexión: no sondea existencia ni consume base.
    """


class ErrorNoVisible(LookupError):
    """La alerta o su decisión no existen **o** no son visibles (§5.4, §8)."""


class ErrorPeticion(ValueError):
    """Un argumento del contrato llegó fuera de forma a la capa de datos (400)."""

    def __init__(self, campo: str, motivo: str) -> None:
        super().__init__(f"{campo}: {motivo}")
        self.campo = campo
        self.motivo = motivo

    def como_detalle(self) -> dict[str, str]:
        return {"campo": self.campo, "motivo": self.motivo}


class ErrorConflictoIdempotencia(RuntimeError):
    """La clave ya se usó con otra carga (``LTD01``, §4.2): ``409``."""


class ErrorYaDecidida(RuntimeError):
    """La alerta ya tiene una decisión registrada (``LTD02``): ``409``.

    El historial no se sobrescribe: la segunda decisión no reemplaza la primera.
    """


class ErrorRespuestaInesperada(RuntimeError):
    """La función devolvió una forma que el contrato no publica (``500``)."""


@dataclass(frozen=True)
class DecisionRegistrada:
    """Registro de auditoría ya validado, con la forma del contrato.

    Los nombres son los de la tabla (``011``) porque §4.2 los hace coincidir con
    el cuerpo publicado. ``ruta_pasos`` es el snapshot de la ruta A* y no se
    recalcula: es lo que el operador vio al decidir.
    """

    decision_id: str
    alerta_id: str
    decision: str
    aeropuerto: str
    decidido_en: str
    motivo: str | None
    ruta_minutos: float | None
    ruta_pasos: tuple[dict[str, str], ...]
    riesgo_mostrado: bool
    riesgo_puntaje: float | None

    def como_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "alerta_id": self.alerta_id,
            "decision": self.decision,
            "aeropuerto": self.aeropuerto,
            "decidido_en": self.decidido_en,
            "motivo": self.motivo,
            "ruta_minutos": self.ruta_minutos,
            "ruta_pasos": [dict(paso) for paso in self.ruta_pasos],
            "riesgo_mostrado": self.riesgo_mostrado,
            "riesgo_puntaje": self.riesgo_puntaje,
        }


#: Fábrica de conexiones; el repositorio nunca cierra la conexión por su cuenta.
AbrirConexion = Callable[[], AbstractContextManager[Connection[Any]]]


def _alerta_valida(alerta_id: object) -> str:
    if not isinstance(alerta_id, str) or PATRON_ALERTA.match(alerta_id) is None:
        raise ErrorPeticion("alerta_id", "formato_fuera_del_contrato")
    return alerta_id


def _decision_valida(decision: object) -> str:
    if decision not in DECISIONES:
        raise ErrorPeticion("decision", "fuera_del_catalogo")
    return str(decision)


def _motivo_valido(motivo: object) -> str | None:
    if motivo is None:
        return None
    if not isinstance(motivo, str):
        raise ErrorPeticion("motivo", "se_esperaba_texto")
    limpio = motivo.strip()
    if not limpio:
        raise ErrorPeticion("motivo", "vacio")
    if len(limpio) > MOTIVO_MAXIMO:
        raise ErrorPeticion("motivo", "supera_el_maximo")
    return limpio


def _clave_valida(clave: object) -> str:
    if not isinstance(clave, str) or _PATRON_UUID.match(clave.strip().lower()) is None:
        raise ErrorPeticion("idempotency_key", "forma_no_canonica")
    return clave.strip().lower()


def _pasos_validos(pasos: object) -> list[dict[str, str]]:
    """Snapshot de los pasos: lista de ``{nodo_id, nombre_zona}``, sin extras."""

    if not isinstance(pasos, Sequence) or isinstance(pasos, (str, bytes)):
        raise ErrorPeticion("ruta_pasos", "se_esperaba_una_lista")
    validos: list[dict[str, str]] = []
    for paso in pasos:
        if not isinstance(paso, Mapping):
            raise ErrorPeticion("ruta_pasos", "paso_no_es_objeto")
        if set(paso) != {"nodo_id", "nombre_zona"}:
            raise ErrorPeticion("ruta_pasos", "paso_con_claves_fuera_del_contrato")
        nodo_id = paso["nodo_id"]
        nombre_zona = paso["nombre_zona"]
        if (
            not isinstance(nodo_id, str)
            or not nodo_id.strip()
            or not isinstance(nombre_zona, str)
            or not nombre_zona.strip()
        ):
            raise ErrorPeticion("ruta_pasos", "paso_incompleto")
        validos.append({"nodo_id": nodo_id, "nombre_zona": nombre_zona})
    return validos


def _numero_finito(valor: object, campo: str) -> float | None:
    if valor is None:
        return None
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ErrorPeticion(campo, "se_esperaba_un_numero_finito")
    numero = float(valor)
    if not math.isfinite(numero):
        raise ErrorPeticion(campo, "se_esperaba_un_numero_finito")
    return numero


def _snapshot_valido(
    *,
    ruta_minutos: object,
    ruta_pasos: object,
    riesgo_mostrado: object,
    riesgo_puntaje: object,
) -> tuple[float | None, list[dict[str, str]], bool, float | None]:
    """Forma del snapshot: minutos, pasos y la coherencia de ``riesgo`` (§5.4)."""

    minutos = _numero_finito(ruta_minutos, "ruta_minutos")
    pasos = _pasos_validos(ruta_pasos)
    if not isinstance(riesgo_mostrado, bool):
        raise ErrorPeticion("riesgo_mostrado", "se_esperaba_booleano")
    puntaje = _numero_finito(riesgo_puntaje, "riesgo_puntaje")
    if riesgo_mostrado and puntaje is None:
        raise ErrorPeticion("riesgo_puntaje", "falta_el_puntaje_mostrado")
    if not riesgo_mostrado and puntaje is not None:
        raise ErrorPeticion("riesgo_puntaje", "puntaje_sin_mostrar")
    return minutos, pasos, riesgo_mostrado, puntaje


def _verificar_decision_permitida(rol: str) -> None:
    if rol not in ROLES_QUE_DECIDEN:
        raise ErrorRolNoPermitido(
            "el rol de la identidad no puede decidir una alerta de rampa (§8)."
        )


def _verificar_lectura_permitida(rol: str) -> None:
    if rol not in ROLES_QUE_LEEN:
        raise ErrorRolNoPermitido(
            "el rol de la identidad no puede leer la decisión de una alerta (§8)."
        )


def _verificar_privilegio(cur: psycopg.Cursor[Any]) -> None:
    """Guarda commiteada de ``app.db.rampa`` más la tabla de auditoría.

    La primera parte es la **misma** comprobación de privilegio que las rutas de
    lectura (rol efectivo ``api_app``, sin superusuario ni ``BYPASSRLS``,
    ``row_security`` activo y RLS en las tres relaciones base). La segunda agrega
    la relación nueva de esta unidad: si ``011`` está instalada, ``decision_alerta``
    también tiene RLS activa y su dueño no es la sesión de la petición.
    """

    _rampa._verificar_privilegio(cur)
    try:
        cur.execute(SQL_RLS_DECISION)
        fila = cur.fetchone()
    except psycopg.Error:
        raise _rampa.ErrorConfiguracionRepositorio(
            _rampa.MENSAJE_CONFIGURACION
        ) from None
    if fila is None:
        raise _rampa.ErrorConfiguracionRepositorio(_rampa.MENSAJE_CONFIGURACION)
    if fila[0] is not None and fila[0] is not True:
        raise _rampa.ErrorConfiguracionRepositorio(_rampa.MENSAJE_CONFIGURACION)


def _existe_tabla(cur: psycopg.Cursor[Any]) -> bool:
    cur.execute(SQL_EXISTE_TABLA)
    fila = cur.fetchone()
    return fila is not None and fila[0] is True


def _existe_funcion(cur: psycopg.Cursor[Any]) -> bool:
    cur.execute(SQL_EXISTE_FUNCION)
    fila = cur.fetchone()
    return fila is not None and fila[0] is True


def _traducir(error: psycopg.Error) -> Exception:
    """Traduce los estados documentados de ``011`` al error de esta capa."""

    estado = getattr(error, "sqlstate", None)
    if estado == "LTD01":
        return ErrorConflictoIdempotencia(
            "la clave de idempotencia ya se usó con otra carga (§4.2)."
        )
    if estado == "LTD02":
        return ErrorYaDecidida(
            "la alerta ya tiene una decisión registrada; el historial no se "
            "sobrescribe."
        )
    if estado == "LTD03":
        return ErrorNoVisible(
            "la alerta no existe o no es visible para esta identidad (§8)."
        )
    if estado == "42501":
        return ErrorRolNoPermitido(
            "la decisión exige el contexto de un operador ya verificado (§8)."
        )
    if estado == "22023":
        return ErrorPeticion("cuerpo", "fuera_del_contrato")
    # Cualquier otro fallo del motor es de despliegue, no de la petición.
    return _rampa.ErrorConfiguracionRepositorio(_rampa.MENSAJE_CONFIGURACION)


def _instante_utc(valor: object) -> str:
    """``decidido_en`` en la forma de §4.2 (UTC, ``Z`` y segundos)."""

    if not isinstance(valor, datetime) or valor.tzinfo is None:
        raise ErrorRespuestaInesperada("instante de la decisión inválido")
    return valor.astimezone(timezone.utc).strftime(FORMATO_INSTANTE)


def _pasos_publicados(pasos: object) -> tuple[dict[str, str], ...]:
    """Valida el ``jsonb`` de pasos que devolvió el almacén."""

    return tuple(_pasos_validos(pasos))


def _registro_desde_fila(fila: tuple[Any, ...]) -> DecisionRegistrada:
    """Decisión leída de la tabla: valida la forma pública antes de publicar."""

    return DecisionRegistrada(
        decision_id=str(fila[0]),
        alerta_id=fila[1],
        decision=fila[2],
        aeropuerto=fila[3],
        decidido_en=_instante_utc(fila[4]),
        motivo=fila[5],
        ruta_minutos=None if fila[6] is None else float(fila[6]),
        ruta_pasos=_pasos_publicados(fila[7]),
        riesgo_mostrado=fila[8],
        riesgo_puntaje=None if fila[9] is None else float(fila[9]),
    )


def registro_desde_jsonb(valor: object) -> tuple[DecisionRegistrada, bool]:
    """Valida el ``jsonb`` de ``public.decidir_alerta`` y separa el indicador.

    Acepta **exactamente** las once claves publicadas (las diez del registro más
    ``idempotente``); cualquier otra forma es un defecto del almacén y se publica
    como error interno saneado, nunca como un cuerpo a medias.
    """

    if not isinstance(valor, Mapping):
        raise ErrorRespuestaInesperada("la función no devolvió un objeto")
    esperadas = {
        "decision_id",
        "alerta_id",
        "decision",
        "aeropuerto",
        "decidido_en",
        "motivo",
        "ruta_minutos",
        "ruta_pasos",
        "riesgo_mostrado",
        "riesgo_puntaje",
        "idempotente",
    }
    if set(valor) != esperadas:
        raise ErrorRespuestaInesperada("la decisión devolvió claves inesperadas")

    decision = valor["decision"]
    aeropuerto = valor["aeropuerto"]
    decidido_en = valor["decidido_en"]
    idempotente = valor["idempotente"]
    riesgo_mostrado = valor["riesgo_mostrado"]
    if decision not in DECISIONES:
        raise ErrorRespuestaInesperada("decisión fuera del catálogo")
    if aeropuerto not in AEROPUERTOS:
        raise ErrorRespuestaInesperada("aeropuerto fuera del catálogo")
    if not isinstance(riesgo_mostrado, bool) or not isinstance(idempotente, bool):
        raise ErrorRespuestaInesperada("indicadores no booleanos")
    if not isinstance(decidido_en, str) or _PATRON_INSTANTE.match(decidido_en) is None:
        raise ErrorRespuestaInesperada("instante de la decisión fuera de forma")

    minutos, pasos, _, puntaje = _snapshot_valido(
        ruta_minutos=valor["ruta_minutos"],
        ruta_pasos=valor["ruta_pasos"],
        riesgo_mostrado=riesgo_mostrado,
        riesgo_puntaje=valor["riesgo_puntaje"],
    )
    motivo = valor["motivo"]
    if motivo is not None and not isinstance(motivo, str):
        raise ErrorRespuestaInesperada("motivo no textual")

    registro = DecisionRegistrada(
        decision_id=str(valor["decision_id"]),
        alerta_id=str(valor["alerta_id"]),
        decision=str(decision),
        aeropuerto=str(aeropuerto),
        decidido_en=decidido_en,
        motivo=motivo,
        ruta_minutos=minutos,
        ruta_pasos=tuple(pasos),
        riesgo_mostrado=riesgo_mostrado,
        riesgo_puntaje=puntaje,
    )
    return registro, idempotente


class RepositorioDecision:
    """Decisión de una alerta bajo la función ``security definer`` de ``011``."""

    def __init__(self, abrir: AbrirConexion) -> None:
        if not callable(abrir):
            raise ErrorPeticion("abrir", "se_esperaba_un_callable")
        self._abrir = abrir

    @classmethod
    def desde_dsn(cls, dsn: str) -> "RepositorioDecision":
        """Repositorio que abre una conexión por petición desde un DSN."""

        def abrir() -> AbstractContextManager[Connection[Any]]:
            return psycopg.connect(dsn, autocommit=False, prepare_threshold=None)

        return cls(abrir)

    def decidir(
        self,
        alerta_id: object,
        identidad: "Identidad",
        *,
        decision: object,
        motivo: object,
        clave: object,
        recurso: str,
        ruta_minutos: object,
        ruta_pasos: object,
        riesgo_mostrado: object,
        riesgo_puntaje: object,
    ) -> tuple[DecisionRegistrada, bool]:
        """Registra la decisión y devuelve ``(registro, idempotente)``.

        ``identidad`` es la ya verificada por ``app.seguridad.jwt`` y ``clave``
        la ``Idempotency-Key`` ya validada por la ruta. Levanta
        :class:`ErrorRolNoPermitido`, :class:`ErrorPeticion`,
        :class:`ErrorNoVisible`, :class:`ErrorYaDecidida`,
        :class:`ErrorConflictoIdempotencia` o
        :class:`~app.db.rampa.ErrorConfiguracionRepositorio`.
        """

        alerta = _alerta_valida(alerta_id)
        sub, rol, aeropuerto = _rampa._identidad_verificada(identidad)
        _verificar_decision_permitida(rol)
        decision_valida = _decision_valida(decision)
        motivo_valido = _motivo_valido(motivo)
        clave_valida = _clave_valida(clave)
        if not isinstance(recurso, str) or not recurso.strip():
            raise ErrorPeticion("recurso", "ausente")
        minutos, pasos, mostrado, puntaje = _snapshot_valido(
            ruta_minutos=ruta_minutos,
            ruta_pasos=ruta_pasos,
            riesgo_mostrado=riesgo_mostrado,
            riesgo_puntaje=riesgo_puntaje,
        )
        # Alcance y huella: los produce el módulo commiteado de idempotencia.
        alcance = clave_de_almacen(
            principal=sub, recurso=recurso, clave=clave_valida
        )
        huella = huella_del_cuerpo(
            {
                "alerta_id": alerta,
                "decision": decision_valida,
                "motivo": motivo_valido,
            }
        )
        claims = _rampa._claims_json(sub, rol, aeropuerto)
        parametros = {
            "alerta_id": alerta,
            "decision": decision_valida,
            "motivo": motivo_valido,
            "clave": clave_valida,
            "alcance": alcance,
            "huella": huella,
            "ruta_minutos": minutos,
            "ruta_pasos": Jsonb(pasos),
            "riesgo_mostrado": mostrado,
            "riesgo_puntaje": puntaje,
        }

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _rampa._fijar_contexto(cur, claims)
                    if not _existe_funcion(cur):
                        # Sin la migración no hay escritura posible: fallo de
                        # despliegue, nunca «no encontrado» (§4.3).
                        raise _rampa.ErrorConfiguracionRepositorio(
                            MENSAJE_SIN_FUNCION
                        )
                    try:
                        cur.execute(SQL_DECIDIR, parametros)
                        fila = cur.fetchone()
                    except psycopg.Error as error:
                        raise _traducir(error) from None
                con.commit()
            except BaseException:
                con.rollback()
                raise

        return registro_desde_jsonb(None if fila is None else fila[0])

    def leer(
        self, alerta_id: object, identidad: "Identidad"
    ) -> DecisionRegistrada | None:
        """Decisión registrada de una alerta visible, o ``None`` (§5.4, §8).

        Sin ``011_decision_alerta.sql`` instalada devuelve ``None``: una
        instalación sin la migración conserva el contrato previo del detalle.
        """

        alerta = _alerta_valida(alerta_id)
        sub, rol, aeropuerto = _rampa._identidad_verificada(identidad)
        _verificar_lectura_permitida(rol)
        claims = _rampa._claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _rampa._fijar_contexto(cur, claims)
                    if not _existe_tabla(cur):
                        fila = None
                    else:
                        cur.execute(SQL_LEER_DECISION, {"alerta_id": alerta})
                        fila = cur.fetchone()
                con.commit()
            except BaseException:
                con.rollback()
                raise

        return None if fila is None else _registro_desde_fila(fila)


__all__ = [
    "AbrirConexion",
    "DECISIONES",
    "DecisionRegistrada",
    "ErrorConflictoIdempotencia",
    "ErrorNoVisible",
    "ErrorPeticion",
    "ErrorRespuestaInesperada",
    "ErrorRolNoPermitido",
    "ErrorYaDecidida",
    "MENSAJE_SIN_FUNCION",
    "MOTIVO_MAXIMO",
    "PATRON_ALERTA",
    "ROLES_QUE_DECIDEN",
    "ROLES_QUE_LEEN",
    "RepositorioDecision",
    "SQL_DECIDIR",
    "SQL_EXISTE_FUNCION",
    "SQL_EXISTE_TABLA",
    "SQL_LEER_DECISION",
    "SQL_RLS_DECISION",
    "registro_desde_jsonb",
]
