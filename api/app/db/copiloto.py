"""Repositorio SQL de las consultas del Copiloto (T12 · S3·S5·S8 · §5.2/§8).

Adaptador local de ``POST /api/v1/copiloto/consultas``: lee el estado del
equipaje al corte, entrega ese estado a la composición **pura** ya commiteada
(``app.servicios.copiloto_estado``) y registra la consulta con la **única** vía
de escritura commiteada, ``public.registrar_consulta`` (``006_consultas.sql``),
todo dentro de **una sola** transacción y **una sola** conexión del pool del
servicio (``app.db.pool``). No arma el sobre, no autentica y no compone texto.

Reglas que aplica esta capa:

- **Identidad ya verificada.** Recibe la ``Identidad`` de ``app.seguridad.jwt``
  (``sub``, ``rol``, ``aeropuerto``), nunca claims crudos, el JSON de la
  petición ni el token. §8 solo admite ``pasajero`` y ``operador``: el
  ``presentador``, el ``operador`` sin aeropuerto y un ``sub`` que la base no
  pueda castear a ``uuid`` se rechazan **antes** de abrir la conexión
  (:class:`ErrorRol` ⇒ ``403``).
- **Guarda de privilegio antes de todo.** La primera sentencia es la misma
  guarda commiteada de ``app/db/estado.py`` (``SQL_GUARDA_PRIVILEGIO``): la
  conexión tiene que disfrutar de ``api_app`` (``USAGE``), no ser superusuario
  ni ``BYPASSRLS``, no pertenecer a roles administrativos, tener
  ``row_security`` activo, RLS activa en ``equipaje``, ``evento_escaneo`` e
  ``incidencia`` y no ser propietaria de esas relaciones. Si falla, la ruta
  publica ``503 DEPENDENCIA_NO_DISPONIBLE`` con el mensaje saneado.
- **Contexto y corte único.** Fija ``TimeZone = UTC`` y los claims mínimos
  ``{"sub", "app_metadata": {"rol", "aeropuerto"}}`` con
  ``set_config('request.jwt.claims', …, true)`` (§8). El corte efectivo es
  ``date_trunc('second', least(coalesce(corte_solicitado, now()), now()))``:
  **un solo** instante, con el reloj de la base y precisión de segundos, que se
  usa para leer el estado **y** se fija en ``request.corte_utc`` antes de
  llamar a ``registrar_consulta``. Así la proyección y la instantánea
  registrada declaran exactamente el mismo corte (§5.2, §4.2) y la función SQL
  lo acepta como su corte efectivo.
- **Alcance de fila sin sonda.** El equipaje se lee con las políticas ya
  commiteadas (``002_rls.sql``): una fila que RLS no devuelve y un código que
  no existe producen la **misma** :class:`ErrorNoVisible`, con el mismo
  mensaje y la misma secuencia de sentencias. No hay consulta privilegiada de
  existencia ni ``service_role``; la ruta traduce ese único error a ``403``.
- **Lecturas commiteadas.** Las sentencias de equipaje e incidencias son las de
  ``app/db/estado.py``; la de escaneos conserva su filtro al corte y su orden
  ``(fecha, id)`` y añade, en la **misma** sentencia, el nombre de zona de la
  lectura (:data:`_SQL_EVENTOS`). El resultado va a ``proyectar_estado``, la
  proyección pura ya commiteada: aquí no se reordena, no se recorta ni se vuelve
  a derivar.
- **La zona se dice en lenguaje corriente, sin abrir el catálogo.** La frase del
  segmento ``ESTADO`` nombra el ``nombre_zona`` de la última lectura y nunca el
  ``nodo_id`` (§5.2). ``public.nodo`` no es legible por el pasajero (§8), así que
  la resuelve ``seguridad.nombre_zona`` (``016_nombre_zona.sql``): un solo
  nombre y solo el de una lectura visible al corte. Viaja con los eventos, sin
  un viaje extra a la base, y
  :func:`app.servicios.copiloto_estado.con_zonas` la aplica al segmento ya
  compuesto antes de registrarlo.
- **Una escritura, sin doble almacén.** La huella canónica y la clave las
  calcula la ruta con ``app/contrato/idempotencia.py``; esta capa solo las
  entrega a ``registrar_consulta``, que reclama el alcance
  ``(principal verificado, copiloto.consultas, clave)``, deduplica, resuelve el
  conflicto y escribe la consulta en la misma transacción. No hay un almacén de
  idempotencia paralelo.
- **Repetición sin avanzar estado.** La respuesta publicada es la instantánea
  devuelta por la función (``datos``), no una composición nueva: una repetición
  reconocida devuelve lo guardado con ``idempotente: true``, no escribe y no
  toma número de la secuencia.
- **Ningún texto del motor.** Los estados documentados en
  ``api/datos/CONSULTAS.md`` §6 se traducen a errores de dominio con mensajes
  propios; el ``error.detalle`` de la ruta nunca lleva el mensaje de PostgreSQL,
  SQL ni nombres de tabla.

Savepoint retirado. ``public.consulta_snapshot_seguro`` exigía una fuente en
**cada** segmento hasta ``006_consultas.sql``; las respuestas que §6.2 manda
**sin cita** (guardas de canal y «Actualización pendiente») no podían
registrarse y este adaptador las publicaba con ``consulta_id: null`` dentro de
un ``SAVEPOINT`` de rescate. ``009_consulta_fuente_opcional.sql`` admite esa
forma donde §6.2 no cita, así que el rescate se eliminó: **todo** ``200`` de
esta ruta se registra con la función commiteada y publica el ``consulta_id``
que exigen §5.2 y §4.4. No queda ningún estado del motor que se traduzca a un
identificador nulo: un rechazo de forma (``22023``) es hoy una carga inválida
(``400``) y cualquier estado inesperado sube como ``ErrorAlmacen`` (``503``),
nunca como una respuesta silenciosa sin registro.

Fuera de esta capa: HTTP, sobre, ``meta``, avisos, validación del cuerpo y de
la cabecera, autenticación, composición de segmentos y el pool (se inyecta).
"""

from __future__ import annotations

import json
import re
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.db.estado import (
    MENSAJE_CONFIGURACION,
    SQL_GUARDA_PRIVILEGIO,
    ErrorConfiguracionRepositorio,
    ErrorConsulta,
    ErrorNoVisible,
)
from app.db.pool import ErrorAlmacen
from app.servicios.copiloto_estado import con_zonas
from app.servicios.estado import (
    EquipajeAutorizado,
    EstadoEquipaje,
    EventoEscaneo,
    IncidenciaVisible,
    proyectar_estado,
)

if TYPE_CHECKING:  # pragma: no cover - solo para tipos; evita importar PyJWT aquí
    from app.seguridad.jwt import Identidad

#: Roles con acceso al Copiloto según la matriz de §8.
ROLES_CON_ACCESO: tuple[str, ...] = ("pasajero", "operador")
#: Roles del vocabulario controlado de §2 (se revalidan aquí).
ROLES: tuple[str, ...] = ("pasajero", "operador", "presentador")
#: Aeropuertos del vocabulario controlado de §2.
AEROPUERTOS: tuple[str, ...] = ("SCL", "LIM")
#: Forma canónica de un UUID de Supabase Auth (el principal de la función).
PATRON_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

#: Sentinela para distinguir «atributo ausente» de «atributo en ``None``».
_FALTA = object()

#: Mensaje único del rechazo de rol o de alcance (§8); no repite el rol.
MENSAJE_PERMISO = (
    "el rol, el aeropuerto o el sujeto de la identidad no habilitan la consulta "
    "del Copiloto (§8)."
)
#: Mensaje único del conflicto de idempotencia (§4.2); la ruta publica el 409.
MENSAJE_CONFLICTO = "la clave de idempotencia ya se usó con otra carga (§4.2)."
#: Mensaje único de una respuesta que desapareció entre el reclamo y la relectura.
MENSAJE_REINTENTO = (
    "el registro de la consulta no se pudo confirmar en esta transacción; "
    "reintenta la petición (§4.2)."
)
#: Mensaje único de una respuesta inesperada de la función (fallo de operación).
MENSAJE_RESPUESTA = "la función de registro devolvió una respuesta inesperada."
#: Tipo de consulta del Copiloto: la ruta pública no declara alerta, así que la
#: fila es una consulta de estado y `alerta_id` queda nulo (``006`` exige esa
#: correspondencia).
TIPO_CONSULTA = "CONSULTA_ESTADO"

_SQL_ZONA = "select set_config('TimeZone', 'UTC', true)"
_SQL_CLAIMS = "select set_config('request.jwt.claims', %s, true)"
#: Un solo instante: el corte efectivo con el reloj de la base, en segundos.
_SQL_CORTE = "select date_trunc('second', least(coalesce(%s::timestamptz, now()), now()))"
_SQL_CORTE_GUC = "select set_config('request.corte_utc', %s, true)"
_SQL_EQUIPAJE = (
    "select equipaje_id, vuelo_id"
    " from public.equipaje where equipaje_id = %s"
)
_SQL_EVENTOS = (
    "select e.evento_id, e.equipaje_id, e.vuelo_id, e.nodo_id, e.aeropuerto,"
    " e.tipo_evento, e.fecha_hora_utc, e.tecnologia, e.resultado_lectura,"
    " seguridad.nombre_zona(e.equipaje_id, e.nodo_id)"
    " from public.evento_escaneo e"
    " where e.equipaje_id = %s and e.fecha_hora_utc <= %s"
    " order by e.fecha_hora_utc, e.evento_id"
)
_SQL_INCIDENCIAS = (
    "select incidencia_id, equipaje_id, vuelo_id, fecha_reporte_utc,"
    " tipo_incidencia, estado_incidencia"
    " from public.incidencia_visible"
    " where equipaje_id = %s and fecha_reporte_utc <= %s"
    " order by fecha_reporte_utc, incidencia_id"
)

#: Llamada única a la función commiteada de registro. Todo viaja parametrizado;
#: el tipo de consulta es la constante del Copiloto y ``alerta_id`` /
#: ``fecha_hora_utc`` quedan nulos (reloj del servidor, §5.2).
SQL_REGISTRAR = """
select public.registrar_consulta(
    p_clave_idempotencia => %(clave)s,
    p_huella_sha256      => %(huella)s,
    p_equipaje_id        => %(equipaje_id)s,
    p_tipo_consulta      => %(tipo_consulta)s,
    p_canal              => %(canal)s,
    p_respuesta          => %(respuesta)s,
    p_alerta_id          => null,
    p_fecha_hora_utc     => null
) as resultado
""".strip()


class ErrorRol(ValueError):
    """El rol, el aeropuerto o el sujeto de la identidad no habilitan §8.

    Se levanta **antes** de abrir la conexión; la ruta lo publica como
    ``SIN_PERMISO`` (403) con un ``detalle`` que no distingue equipajes.
    """


class ErrorPeticion(ValueError):
    """La función rechazó un argumento del contrato (``22023`` y afines, 400).

    Lleva el campo y el motivo para el ``detalle`` de §4.3, nunca el texto del
    motor.
    """

    def __init__(self, campo: str, motivo: str) -> None:
        self.campo = campo
        self.motivo = motivo
        super().__init__(f"{campo}: {motivo}")


class ErrorNoAutenticado(RuntimeError):
    """La transacción quedó sin identidad verificable (``28000``, 401)."""


class ErrorConflictoIdempotencia(RuntimeError):
    """La clave ya se usó con otra carga (``LAT01``, §4.2): ``409``."""


class ErrorRegistro(RuntimeError):
    """El registro no se pudo confirmar (``40001`` o respuesta inesperada).

    Es un fallo de operación: la ruta lo publica como ``500 ERROR_INTERNO``
    saneado, nunca como una respuesta de dominio ni como ``503``.
    """


@dataclass(frozen=True)
class ResultadoConsulta:
    """Lo que la ruta publica: ``datos`` ya listos y siempre registrados.

    ``datos`` es la instantánea guardada por ``registrar_consulta`` (con
    ``consulta_id`` e ``idempotente``): la primera vez la compone esta petición
    y una repetición devuelve exactamente lo persistido. No hay una variante
    sin registro: §5.2 y §4.4 exigen el identificador en todo ``200``.
    """

    datos: dict[str, Any]


#: Fábrica de conexiones por petición, como en ``app/db/estado.py``.
AbrirConexion = Callable[[], AbstractContextManager[Connection[Any]]]

#: Firma de la composición pura: recibe el estado ya autorizado y proyectado y
#: devuelve el ``datos`` de §5.2 **sin** ``consulta_id`` ni ``idempotente``.
Componer = Callable[[EstadoEquipaje], dict[str, Any]]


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
        raise ErrorConsulta(f"aeropuerto: {aeropuerto!r} no está en {AEROPUERTOS!r} (§2).")
    return sub, str(rol), aeropuerto


def _verificar_contexto(rol: str, aeropuerto: str | None, sub: str) -> str:
    """§8: ``pasajero`` o ``operador`` con aeropuerto y ``sub`` utilizable.

    El principal de la función es ``sub`` y la base lo castea a ``uuid``: un
    sujeto sin esa forma no puede tener identidad verificable, así que se
    rechaza como ``SIN_PERMISO`` antes de abrir la conexión.
    """

    if rol not in ROLES_CON_ACCESO:
        raise ErrorRol(MENSAJE_PERMISO)
    if rol == "operador" and aeropuerto is None:
        raise ErrorRol(MENSAJE_PERMISO)
    if PATRON_UUID.fullmatch(sub) is None:
        raise ErrorRol(MENSAJE_PERMISO)
    return sub.lower()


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
    """Corte solicitado en UTC, o ``None`` para que decida el reloj de la base."""

    if corte is None:
        return None
    if not isinstance(corte, datetime):
        raise ErrorConsulta(
            f"corte_utc: se esperaba datetime o None, llegó {type(corte).__name__}."
        )
    if corte.tzinfo is None or corte.utcoffset() is None:
        raise ErrorConsulta("corte_utc: falta la zona horaria; toda fecha viaja en UTC (§2).")
    return corte.astimezone(timezone.utc)


def _verificar_privilegio(cur: psycopg.Cursor[Any]) -> None:
    """Falla cerrado si la identidad efectiva de la conexión no es la del API.

    Usa la guarda commiteada de ``app/db/estado.py``: es la primera sentencia de
    la transacción y solo lee catálogo del sistema.
    """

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
    """Fija zona, claims y el **único** corte efectivo; lo devuelve en UTC.

    El corte se recorta con el reloj de la base y se trunca a segundos: es el
    mismo valor que se publica en ``datos.corte_utc`` (§4.2) y el que la
    función de registro exige en ``request.corte_utc`` (§5.2). La proyección del
    estado y la autorización de fila leen ese mismo GUC.
    """

    cur.execute(_SQL_ZONA)
    cur.execute(_SQL_CLAIMS, (claims,))
    cur.execute(_SQL_CORTE, (corte,))
    fila = cur.fetchone()
    if fila is None:  # pragma: no cover - ``select`` siempre devuelve una fila
        raise ErrorAlmacen(MENSAJE_REINTENTO)
    efectivo: datetime = fila[0]
    if not isinstance(efectivo, datetime):  # pragma: no cover - defensa
        raise ErrorAlmacen(MENSAJE_REINTENTO)
    utc = efectivo.astimezone(timezone.utc)
    cur.execute(_SQL_CORTE_GUC, (utc.isoformat(),))
    return utc


def _leer_equipaje(cur: psycopg.Cursor[Any], codigo: str) -> EquipajeAutorizado | None:
    cur.execute(_SQL_EQUIPAJE, (codigo,))
    fila = cur.fetchone()
    if fila is None:
        return None
    return EquipajeAutorizado(equipaje_id=fila[0], vuelo_id=fila[1])


def _leer_eventos(
    cur: psycopg.Cursor[Any], codigo: str, corte: datetime
) -> tuple[list[EventoEscaneo], dict[str, str]]:
    """Eventos al corte y catálogo ``nodo_id`` → ``nombre_zona`` de la lectura.

    Las dos cosas vienen de la **misma** sentencia: la zona la resuelve
    ``seguridad.nombre_zona`` para el equipaje ya autorizado, así que no hay un
    viaje extra a la base ni una lectura del catálogo de nodos. Un nodo cuyo
    nombre no es visible al corte simplemente no entra al catálogo y la frase
    degrada sin publicar el identificador.
    """

    cur.execute(_SQL_EVENTOS, (codigo, corte))
    eventos: list[EventoEscaneo] = []
    zonas: dict[str, str] = {}
    for fila in cur.fetchall():
        eventos.append(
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
        )
        nombre = fila[9]
        if isinstance(nombre, str) and nombre.strip():
            zonas[fila[3]] = nombre.strip()
    return eventos, zonas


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


def _traducir(error: psycopg.Error) -> Exception:
    """Traduce el estado documentado del motor al error de dominio (§4.3).

    Nunca propaga el texto del motor: ``api/datos/CONSULTAS.md`` §6 fija la
    tabla y aquí solo se elige el error, con mensajes propios y saneados.
    """

    estado = getattr(error, "sqlstate", None) or ""
    if estado == "LAT01":
        return ErrorConflictoIdempotencia(MENSAJE_CONFLICTO)
    if estado in ("22007", "22008"):
        # Corte imposible de interpretar o fuera del rango de la base (§4.3).
        return ErrorPeticion("corte_utc", "fuera_de_rango")
    if estado == "22023":
        return ErrorPeticion("cuerpo", "fuera_de_rango")
    if estado in ("23503", "23514"):
        return ErrorPeticion("cuerpo", "referencia_invalida")
    if estado == "42501":
        return ErrorRol(MENSAJE_PERMISO)
    if estado == "28000":
        return ErrorNoAutenticado(MENSAJE_PERMISO)
    if estado == "40001":
        return ErrorRegistro(MENSAJE_REINTENTO)
    if estado == "2200H":
        # Agotamiento del generador de identificadores: capacidad del almacén,
        # no de la petición (fallo de dependencia saneado).
        return ErrorAlmacen(MENSAJE_REINTENTO)
    return ErrorAlmacen(MENSAJE_REINTENTO)


class RepositorioCopiloto:
    """Lecturas al corte y registro atómico de la consulta (§5.2, §8)."""

    def __init__(self, abrir: AbrirConexion) -> None:
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable que entregue una conexión.")
        self._abrir = abrir

    def registrar(
        self,
        identidad: "Identidad",
        *,
        clave: object,
        huella: object,
        equipaje_id: object,
        canal: object,
        componer: Componer,
        corte_solicitado: object = None,
    ) -> ResultadoConsulta:
        """Lee el estado al corte y registra la consulta en una transacción.

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``; ``clave`` y
        ``huella`` vienen de ``app/contrato/idempotencia.py``; ``equipaje_id``,
        ``canal`` y ``corte_solicitado`` ya los validó la ruta; ``componer`` es
        la composición **pura** que recibe el estado autorizado y devuelve el
        ``datos`` de §5.2 sin ``consulta_id`` ni ``idempotente``.

        Levanta :class:`ErrorRol` (403) antes de abrir la conexión,
        :class:`ErrorNoVisible` (403, mismo cuerpo para ajeno e inexistente),
        :class:`ErrorPeticion` (400), :class:`ErrorConflictoIdempotencia` (409),
        :class:`ErrorNoAutenticado` (401), :class:`ErrorRegistro` (500) y
        ``ErrorAlmacen`` (503). Todo camino de éxito deja **una** consulta
        registrada: no hay salida sin ``consulta_id``.
        """

        sub, rol, aeropuerto = _identidad_verificada(identidad)
        principal = _verificar_contexto(rol, aeropuerto, sub)
        if not isinstance(equipaje_id, str) or not equipaje_id:
            raise ErrorConsulta(
                "equipaje_id: se esperaba el código ya validado por la ruta (§5.2)."
            )
        if canal not in ("APP", "WEB"):
            raise ErrorConsulta("canal: se esperaba el catálogo ya validado (§2).")
        if not isinstance(clave, str) or not clave:
            raise ErrorConsulta("clave: se esperaba la clave normalizada (§4.2).")
        if not isinstance(huella, str) or not huella:
            raise ErrorConsulta("huella: se esperaba el SHA-256 del cuerpo (§4.2).")
        if not callable(componer):
            raise ErrorConsulta("componer: se esperaba la composición pura (§6.2).")
        corte_pedido = _corte_normalizado(corte_solicitado)
        claims = _claims_json(principal, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    corte = _fijar_contexto(cur, claims, corte_pedido)
                    equipaje = _leer_equipaje(cur, equipaje_id)
                    if equipaje is None:
                        raise ErrorNoVisible(
                            f"{equipaje_id}: no existe o no es visible para esta identidad."
                        )
                    eventos, zonas = _leer_eventos(cur, equipaje_id, corte)
                    estado = proyectar_estado(
                        equipaje,
                        corte,
                        eventos,
                        _leer_incidencias(cur, equipaje_id, corte),
                    )
                    instantanea = con_zonas(componer(estado), estado, zonas)
                    resultado = self._escribir(
                        cur, instantanea, clave, huella, equipaje_id, canal
                    )
                con.commit()
            except BaseException:
                con.rollback()
                raise
        return resultado

    def _escribir(
        self,
        cur: psycopg.Cursor[Any],
        instantanea: dict[str, Any],
        clave: str,
        huella: str,
        equipaje_id: str,
        canal: str,
    ) -> ResultadoConsulta:
        """Registro atómico en la transacción del llamador, sin rescate.

        La función devuelve la instantánea guardada (o la reconocida) en una
        sola sentencia: un rechazo del almacén sube traducido al catálogo de
        §4.3 y nunca se convierte en un ``200`` con ``consulta_id`` nulo.
        """

        parametros = {
            "clave": clave,
            "huella": huella,
            "equipaje_id": equipaje_id,
            "tipo_consulta": TIPO_CONSULTA,
            "canal": canal,
            "respuesta": Jsonb(instantanea),
        }
        try:
            cur.execute(SQL_REGISTRAR, parametros)
            fila = cur.fetchone()
        except psycopg.Error as error:
            raise _traducir(error) from None

        if fila is None or not isinstance(fila[0], Mapping):  # pragma: no cover - defensa
            raise ErrorRegistro(MENSAJE_RESPUESTA)
        devuelto = dict(fila[0])
        datos = devuelto.get("datos")
        if not isinstance(datos, Mapping):  # pragma: no cover - defensa
            raise ErrorRegistro(MENSAJE_RESPUESTA)
        return ResultadoConsulta(datos={**datos})


__all__ = [
    "AbrirConexion",
    "Componer",
    "ErrorConflictoIdempotencia",
    "ErrorConfiguracionRepositorio",
    "ErrorNoAutenticado",
    "ErrorNoVisible",
    "ErrorPeticion",
    "ErrorRegistro",
    "ErrorRol",
    "MENSAJE_CONFLICTO",
    "MENSAJE_PERMISO",
    "PATRON_UUID",
    "ROLES_CON_ACCESO",
    "RepositorioCopiloto",
    "ResultadoConsulta",
    "SQL_REGISTRAR",
    "TIPO_CONSULTA",
]
