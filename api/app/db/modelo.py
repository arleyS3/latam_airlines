"""Repositorio SQL de lectura de las métricas publicadas del modelo (T25 · S7·S8).

Sirve ``GET /api/v1/modelo/metricas`` sobre la auditoría
``public.metricas_modelo`` de ``api/migraciones/012_metricas_modelo.sql`` a
través de su **única** capacidad publicada,
``public.metricas_modelo_ultimas()``: una función ``security definer`` que
decide con los claims de ``AGENT.md`` §8 y devuelve el último lote publicado o
``NULL``. Esta capa no arma el sobre ``Sobre[T]``, no decide el estado HTTP ni
emite ``ETag``: la ruta es quien verifica el token, traduce los errores al
catálogo de §4.3 y publica el sobre único (§4.1).

Reglas que aplica esta capa, las mismas de ``app.db.rampa`` y ``app.db.decision``
(de ahí se reutilizan, no se copian):

- **Guarda de privilegio antes de todo.** La primera sentencia de la transacción
  valida la identidad **efectiva** de la conexión: debe disfrutar de ``api_app``
  (``USAGE``, sin membresía ``NOINHERIT``), no ser superusuario ni ``BYPASSRLS``,
  no ser miembro de roles administrativos, no haber apagado ``row_security`` y
  encontrar RLS activa en las relaciones que lee. Esta capa agrega la
  comprobación de ``metricas_modelo``: RLS activa y sin riesgo de propiedad.
  Si algo falla se levanta ``ErrorConfiguracionRepositorio`` con un mensaje fijo
  y saneado **antes** de fijar el contexto y de cualquier lectura de dominio.
- **Una transacción por petición.** La guarda, el contexto, la llamada a la
  función y el ``commit`` ocurren en un único ``with``; un error revierte la
  transacción completa.
- **Identidad verificada, claims reconstruidos.** Recibe la identidad que ya
  verificó ``app.seguridad.jwt`` (``sub``, ``rol``, ``aeropuerto``) y fija **solo**
  esos tres datos en ``request.jwt.claims`` con
  ``set_config(..., true)``. Nunca acepta el JSON de la petición, claims crudos
  ni el token.
- **Roles de lectura.** ``operador`` y ``presentador`` leen la auditoría;
  ``pasajero`` se rechaza con ``ErrorRolNoPermitido`` **antes** de abrir la
  conexión, así que no sondea el almacén. La función falla cerrada igual con
  ``NULL``: el privilegio no depende solo de la guarda de la ruta.
- **Migración instalada.** La ausencia de ``012_metricas_modelo.sql`` se detecta
  con una lectura de catálogo (``to_regprocedure``) y se publica como fallo de
  despliegue, nunca como «no hay métricas»: sin la migración el servicio no
  puede afirmar nada de la auditoría.
- **Sin publicaciones.** La función devuelve ``NULL`` cuando el almacén no tiene
  ningún lote publicado; esta capa lo traduce a :class:`ErrorSinMetricas` y la
  ruta responde ``404 NO_ENCONTRADO``. «Todavía no hay nada publicado» no es un
  error del almacén.
- **Forma validada antes de publicar.** :func:`metricas_desde_jsonb` acepta
  **exactamente** las claves del contrato, comprueba números finitos y acotados,
  conteos no negativos, catálogos, ``calculado_en`` en UTC con ``Z`` y la
  bandera booleana. Cualquier otra forma levanta
  :class:`ErrorRespuestaInesperada` y la ruta publica un ``500`` saneado.
- **Errores saneados.** Ningún mensaje de esta capa nombra roles, DSN, tablas ni
  credenciales; el catálogo de §4.3 lo publica la ruta.

Fuera de esta unidad: el SQL (vive en ``012_metricas_modelo.sql``), la
autenticación, el sobre, los códigos HTTP, el ``ETag``/``304``, el cálculo del
lote y la publicación (``api/ml/publicar.py``).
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

#: Roles que leen la auditoría del modelo (§8): operador y presentador.
ROLES_QUE_LEEN: tuple[str, ...] = ("operador", "presentador")
#: Catálogos cerrados de la migración y del contrato (§6.1).
MODELO = "SVM-RBF-C0.1"
PARTICION = "prueba"
#: Claves exactas del ``datos`` publicado, en su orden (§4.4).
CLAVES: tuple[str, ...] = (
    "modelo",
    "version_modelo",
    "umbral",
    "particion",
    "filas_entrenamiento",
    "filas_validacion",
    "filas_prueba",
    "f2_validacion",
    "ap_validacion",
    "puntajes_publicados",
    "evidencias_registradas",
    "calculado_en",
    "puntajes_legibles",
)
#: Forma de ``calculado_en`` en el contrato (§4.2).
PATRON_INSTANTE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
#: Formato de la versión del artefacto (el mismo de ``005``/``012``).
PATRON_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$")

#: ¿Está instalada la única lectura de la auditoría? Lectura de catálogo: no
#: lanza si el nombre no existe y no lee ninguna fila de dominio.
SQL_EXISTE_LECTOR = (
    "select pg_catalog.to_regprocedure("
    "'public.metricas_modelo_ultimas()'"
    ") is not null"
)

#: Única lectura: la función acotada de ``012``. No hay tabla de métricas en
#: esta capa y no se consulta ningún dato por fila.
SQL_LEER_METRICAS = "select public.metricas_modelo_ultimas()"

#: RLS activa en ``metricas_modelo`` y sin riesgo de propiedad (el dueño omite
#: RLS salvo ``FORCE``). Mismo criterio que la guarda de ``app.db.rampa``.
SQL_RLS_METRICAS = """
select case
    when pg_catalog.to_regclass('public.metricas_modelo') is null then null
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
           and c.relname = 'metricas_modelo'
           and c.relkind = 'r'
    )
end
"""

#: Mensaje único y saneado cuando la migración de la auditoría no está instalada.
MENSAJE_SIN_LECTOR = (
    "el almacén no tiene instalada la lectura de métricas del modelo (§8)."
)

#: Errores reutilizados de la capa commiteada: una comprobación de seguridad
#: duplicada se desincroniza.
ErrorRolNoPermitido = _rampa.ErrorRolNoPermitido
ErrorConsulta = _rampa.ErrorConsulta
ErrorConfiguracionRepositorio = _rampa.ErrorConfiguracionRepositorio


class ErrorSinMetricas(LookupError):
    """Todavía no se publicó ningún lote: no hay auditoría que leer.

    No es un fallo del almacén: la ruta lo publica como ``404 NO_ENCONTRADO``.
    """


class ErrorRespuestaInesperada(RuntimeError):
    """La función devolvió una forma que no es la del contrato (§4.4).

    Es un fallo interno: la ruta publica ``500 ERROR_INTERNO`` saneado y nunca
    un cuerpo a medias.
    """


@dataclass(frozen=True)
class MetricasPublicadas:
    """Auditoría del último lote publicado, ya validada.

    ``como_dict`` devuelve **solo** las claves del contrato: ni la causa de una
    degradación ni marcas internas del almacén viajan al cliente.
    """

    modelo: str
    version_modelo: str
    umbral: float
    particion: str
    filas_entrenamiento: int
    filas_validacion: int
    filas_prueba: int
    f2_validacion: float
    ap_validacion: float
    puntajes_publicados: int
    evidencias_registradas: int
    calculado_en: str
    puntajes_legibles: bool

    def como_dict(self) -> dict[str, Any]:
        return {clave: getattr(self, clave) for clave in CLAVES}


def _numero_finito(valor: object) -> float | None:
    """Número finito, o ``None`` si no lo es (ni booleanos ni ``NaN``)."""

    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    numero = float(valor)
    return numero if math.isfinite(numero) else None


def _entero_no_negativo(valor: object) -> int | None:
    """Entero no negativo; un booleano no es un conteo."""

    if isinstance(valor, bool) or not isinstance(valor, int):
        return None
    return valor if valor >= 0 else None


def _acotado(valor: object) -> float | None:
    """Métrica en ``[0, 1]`` y finita."""

    numero = _numero_finito(valor)
    if numero is None or numero < 0 or numero > 1:
        return None
    return numero


def metricas_desde_jsonb(valor: object) -> MetricasPublicadas:
    """Valida la forma exacta del contrato y devuelve el registro tipado.

    No completa valores ni acepta claves de más: el contrato se cierra por los
    dos lados (``extra="forbid"`` en el modelo y esta comprobación aquí).
    """

    if not isinstance(valor, dict):
        raise ErrorRespuestaInesperada("la lectura no es un objeto JSON.")
    if set(valor) != set(CLAVES):
        raise ErrorRespuestaInesperada("la lectura no tiene las claves del contrato.")

    modelo = valor["modelo"]
    particion = valor["particion"]
    if modelo != MODELO or particion != PARTICION:
        raise ErrorRespuestaInesperada("la lectura no declara el lote del catálogo.")

    version = valor["version_modelo"]
    if not isinstance(version, str) or not PATRON_VERSION.match(version):
        raise ErrorRespuestaInesperada("la versión del artefacto no cumple el formato.")

    umbral = _numero_finito(valor["umbral"])
    f2 = _acotado(valor["f2_validacion"])
    ap = _acotado(valor["ap_validacion"])
    if umbral is None or f2 is None or ap is None:
        raise ErrorRespuestaInesperada("las métricas del lote no son válidas.")

    filas = [
        _entero_no_negativo(valor[clave])
        for clave in (
            "filas_entrenamiento",
            "filas_validacion",
            "filas_prueba",
            "puntajes_publicados",
            "evidencias_registradas",
        )
    ]
    if any(cantidad is None for cantidad in filas):
        raise ErrorRespuestaInesperada("los conteos del lote no son válidos.")
    entrenamiento, validacion, prueba, publicados, evidencias = (
        int(cantidad) for cantidad in filas if cantidad is not None
    )
    if min(entrenamiento, validacion, prueba) < 1:
        raise ErrorRespuestaInesperada("el lote no declara filas en las particiones.")
    if evidencias > publicados:
        raise ErrorRespuestaInesperada("las evidencias superan los puntajes del lote.")

    instante = valor["calculado_en"]
    if not isinstance(instante, str) or not PATRON_INSTANTE.match(instante):
        raise ErrorRespuestaInesperada("el instante del lote no es UTC con Z.")

    legibles = valor["puntajes_legibles"]
    if not isinstance(legibles, bool):
        raise ErrorRespuestaInesperada("la bandera de puntajes legibles no es booleana.")

    return MetricasPublicadas(
        modelo=str(modelo),
        version_modelo=version,
        umbral=umbral,
        particion=str(particion),
        filas_entrenamiento=entrenamiento,
        filas_validacion=validacion,
        filas_prueba=prueba,
        f2_validacion=f2,
        ap_validacion=ap,
        puntajes_publicados=publicados,
        evidencias_registradas=evidencias,
        calculado_en=instante,
        puntajes_legibles=legibles,
    )


def _existe_lector(cur: psycopg.Cursor[Any]) -> bool:
    cur.execute(SQL_EXISTE_LECTOR)
    fila = cur.fetchone()
    return fila is not None and fila[0] is True


def _verificar_privilegio(cur: psycopg.Cursor[Any]) -> None:
    """Guarda commiteada de ``app.db.rampa`` más la tabla de la auditoría.

    La primera parte es la **misma** comprobación de privilegio que las rutas de
    lectura (rol efectivo ``api_app``, sin superusuario ni ``BYPASSRLS``,
    ``row_security`` activo y RLS en las tres relaciones base). La segunda
    agrega la relación nueva: si ``012`` está instalada, ``metricas_modelo``
    también tiene RLS activa y su dueño no es la sesión de la petición.
    """

    _rampa._verificar_privilegio(cur)
    try:
        cur.execute(SQL_RLS_METRICAS)
        fila = cur.fetchone()
    except psycopg.Error:
        raise ErrorConfiguracionRepositorio(
            _rampa.MENSAJE_CONFIGURACION
        ) from None
    if fila is None or (fila[0] is not None and fila[0] is not True):
        raise ErrorConfiguracionRepositorio(_rampa.MENSAJE_CONFIGURACION)


def _verificar_lectura_permitida(rol: str) -> None:
    """§8: solo ``operador`` y ``presentador`` leen la auditoría del modelo."""

    if rol not in ROLES_QUE_LEEN:
        raise ErrorRolNoPermitido(
            "el rol de la identidad no tiene acceso a las métricas del modelo (§8)."
        )


class RepositorioModelo:
    """Lectura de la auditoría del modelo bajo la función acotada de ``012``."""

    def __init__(self, abrir: Callable[[], AbstractContextManager[Connection[Any]]]):
        if not callable(abrir):
            raise ErrorConsulta("abrir: se esperaba un callable.")
        self._abrir = abrir

    @classmethod
    def desde_dsn(cls, dsn: str) -> "RepositorioModelo":
        """Repositorio que abre una conexión por petición desde un DSN."""

        def abrir() -> AbstractContextManager[Connection[Any]]:
            return psycopg.connect(dsn, autocommit=False, prepare_threshold=None)

        return cls(abrir)

    def metricas(self, identidad: "Identidad") -> MetricasPublicadas:
        """Métricas del último lote publicado o :class:`ErrorSinMetricas`.

        ``identidad`` es la ya verificada por ``app.seguridad.jwt``. El rechazo
        de rol ocurre **antes** de abrir la conexión, así que no sondea el
        almacén; el resto de las guardas las aplica la función acotada.
        """

        sub, rol, aeropuerto = _rampa._identidad_verificada(identidad)
        _verificar_lectura_permitida(rol)
        claims = _rampa._claims_json(sub, rol, aeropuerto)

        with self._abrir() as con:
            try:
                with con.cursor() as cur:
                    _verificar_privilegio(cur)
                    _rampa._fijar_contexto(cur, claims)
                    if not _existe_lector(cur):
                        raise ErrorConfiguracionRepositorio(MENSAJE_SIN_LECTOR)
                    cur.execute(SQL_LEER_METRICAS)
                    fila = cur.fetchone()
                con.commit()
            except BaseException:
                con.rollback()
                raise

        if fila is None or fila[0] is None:
            raise ErrorSinMetricas(
                "todavía no se publicó ningún lote del modelo."
            )
        return metricas_desde_jsonb(fila[0])


__all__ = [
    "CLAVES",
    "ErrorConfiguracionRepositorio",
    "ErrorConsulta",
    "ErrorRespuestaInesperada",
    "ErrorRolNoPermitido",
    "ErrorSinMetricas",
    "MENSAJE_SIN_LECTOR",
    "MODELO",
    "MetricasPublicadas",
    "PARTICION",
    "PATRON_INSTANTE",
    "PATRON_VERSION",
    "ROLES_QUE_LEEN",
    "RepositorioModelo",
    "SQL_EXISTE_LECTOR",
    "SQL_LEER_METRICAS",
    "SQL_RLS_METRICAS",
    "metricas_desde_jsonb",
]
