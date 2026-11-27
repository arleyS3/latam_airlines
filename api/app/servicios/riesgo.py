"""Puntaje de riesgo opcional del Centinela: selección y serialización (T16 · S7-S8).

Implementa la variante ``riesgo`` de ``AGENT.md`` §5.4/§6.1 como **capa pura**:
no consulta la base, no usa HTTP, no autentica, no lee el reloj, no entrena ni
infiere y no lee los archivos semilla del repositorio. El llamador entrega (a)
el instante y el par de
identificadores de una alerta cuyo acceso **ya resolvió** la capa de permisos,
(b) un registro de puntaje **persistido** de la partición de prueba (o ``None``)
y (c) el rol verificado del solicitante; esta capa solo decide y serializa.

Regla de disponibilidad (§6.1, textual): ``disponible: true`` solo si existe
puntaje persistido para ``(equipaje_id, vuelo_id)`` **y** ``disponible_desde <=
fecha_alerta_utc`` **y** ``corte_utc <= fecha_alerta_utc``. Se añaden los
controles que hacen defendible esa evidencia, todos exigidos por la norma y no
inventados aquí:

- **Par exacto**: el registro debe coincidir en ``equipaje_id`` **y**
  ``vuelo_id``; una maleta o un vuelo distintos son «fuera de la partición de
  prueba» (§6.1) y degradan a la variante no disponible, jamás a un puntaje de
  otro equipaje.
- **Procedencia del modelo**: ``modelo`` debe ser exactamente
  :data:`MODELO_ESPERADO` (``SVM-RBF-C0.1``, §6.1 y §5.4). Un modelo distinto no
  es comparable con el umbral publicado.
- **Margen y umbral finitos**: el puntaje es el margen del SVM, no una
  probabilidad; ``NaN``/``±inf``, booleanos y textos no son evidencia.
- **Instantes evidenciados en UTC**: ``corte_utc`` y ``disponible_desde`` deben
  existir y traer zona horaria (§2: toda fecha viaja en UTC). Esta capa **no**
  inventa un ``disponible_desde``: sin evidencia, no hay disponibilidad.
- **Coherencia temporal**: además de ``<= fecha_alerta_utc`` (comparación
  inclusiva), el puntaje no pudo estar disponible **antes** del corte de las
  variables que lo generaron: ``disponible_desde >= corte_utc``.

Degradación segura: cualquier ausencia o incoherencia devuelve la variante
``disponible: false`` con el ``motivo`` del contrato y **ningún** detalle de
puntaje; nunca lanza excepción por datos del registro ni fabrica un corte.

Canal (§8, matriz de permisos): la forma disponible —``puntaje``, ``umbral``,
``supera_umbral``, ``modelo``, ``corte_utc``— se publica **solo** al rol
``operador``. ``pasajero`` y ``presentador`` no reciben la clave ``riesgo``
(esta capa devuelve ``None`` para que el llamador la omita) y un rol
desconocido se cierra igual que ellos. La comprobación de que el operador puede
ver *esa* alerta (aeropuerto propio) es del llamador: aquí solo se decide si el
detalle de puntaje se publica.

Serialización: los seis nombres y el orden de §5.4, ``corte_utc`` en ISO-8601
UTC con ``Z`` y precisión de segundos (§4.2) con la función ya existente de
:mod:`app.servicios.estado`, y el ``motivo`` no disponible reutilizado de
:mod:`app.servicios.rampa` (un solo catálogo, sin copias). ``supera_umbral``
informa, no decide: la revisión la ordena el operador (§6.1).

Quedan fuera de esta unidad: la consulta SQL a ``public.puntaje_riesgo``, el
entrenamiento y la materialización del puntaje (lote de ``api/ml/riesgo.py``),
la autorización por aeropuerto, el sobre ``Sobre[T]`` y el cableado de la
variante disponible dentro de ``DetalleAlerta`` (§5.4), que hoy publica solo la
variante no disponible.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from app.servicios.estado import formatear_utc
from app.servicios.rampa import (
    # El ``motivo`` del contrato y la variante no disponible se reutilizan desde
    # la composición del detalle: un solo texto, una sola forma de sobre (§5.4).
    RIESGO_NO_DISPONIBLE_MOTIVO,
    RiesgoNoDisponible,
)

#: Único modelo de procedencia admitido (§6.1: SVM RBF ``C=0.1``; §5.4 lo publica).
MODELO_ESPERADO = "SVM-RBF-C0.1"

#: Único rol que recibe el detalle de puntaje (§8, matriz de permisos).
ROL_OPERADOR = "operador"

#: Roles con acceso al detalle de alerta pero **sin** detalle de puntaje (§8).
ROLES_SIN_PUNTAJE = ("pasajero", "presentador")

#: Nombres y orden de ``riesgo`` en la variante ``disponible: true`` (§5.4).
CLAVES_RIESGO_DISPONIBLE: tuple[str, ...] = (
    "disponible",
    "puntaje",
    "umbral",
    "supera_umbral",
    "modelo",
    "corte_utc",
)

#: Causas internas de la variante no disponible. **No** se serializan: el sobre
#: publica un único ``motivo`` (§5.4) y estas claves quedan para el registro de
#: la ruta y para las pruebas.
CAUSA_SIN_REGISTRO = "SIN_REGISTRO"
CAUSA_EQUIPAJE_DISTINTO = "EQUIPAJE_DISTINTO"
CAUSA_VUELO_DISTINTO = "VUELO_DISTINTO"
CAUSA_MODELO_NO_VERIFICADO = "MODELO_NO_VERIFICADO"
CAUSA_PUNTAJE_NO_FINITO = "PUNTAJE_NO_FINITO"
CAUSA_UMBRAL_NO_FINITO = "UMBRAL_NO_FINITO"
CAUSA_ALERTA_NO_EVIDENCIADA = "ALERTA_NO_EVIDENCIADA"
CAUSA_CORTE_NO_EVIDENCIADO = "CORTE_NO_EVIDENCIADO"
CAUSA_DISPONIBLE_DESDE_NO_EVIDENCIADO = "DISPONIBLE_DESDE_NO_EVIDENCIADO"
CAUSA_CORTE_POSTERIOR_ALERTA = "CORTE_POSTERIOR_ALERTA"
CAUSA_DISPONIBLE_DESPUES_ALERTA = "DISPONIBLE_DESPUES_ALERTA"
CAUSA_DISPONIBLE_ANTES_DEL_CORTE = "DISPONIBLE_ANTES_DEL_CORTE"

#: Catálogo cerrado de causas de no disponibilidad (para pruebas y registro).
CAUSAS: tuple[str, ...] = (
    CAUSA_SIN_REGISTRO,
    CAUSA_EQUIPAJE_DISTINTO,
    CAUSA_VUELO_DISTINTO,
    CAUSA_MODELO_NO_VERIFICADO,
    CAUSA_PUNTAJE_NO_FINITO,
    CAUSA_UMBRAL_NO_FINITO,
    CAUSA_ALERTA_NO_EVIDENCIADA,
    CAUSA_CORTE_NO_EVIDENCIADO,
    CAUSA_DISPONIBLE_DESDE_NO_EVIDENCIADO,
    CAUSA_CORTE_POSTERIOR_ALERTA,
    CAUSA_DISPONIBLE_DESPUES_ALERTA,
    CAUSA_DISPONIBLE_ANTES_DEL_CORTE,
)


@dataclass(frozen=True)
class PuntajePersistido:
    """Registro de puntaje **persistido** de la partición de prueba (§7.1).

    Es un contenedor sin reglas: el llamador lo arma con la fila de
    ``public.puntaje_riesgo`` (``equipaje_id``, ``vuelo_id``, ``puntaje``,
    ``umbral``, ``modelo``, ``corte_utc``, ``disponible_desde``) y esta capa
    decide. La ausencia de validación es deliberada: un registro incompleto o
    incoherente no puede romper la respuesta, solo dejarla no disponible.

    ``disponible_desde`` es ``None`` cuando el lote no dejó evidencia de ese
    corte; nunca se rellena con ``corte_utc`` ni con el reloj.
    """

    equipaje_id: str
    vuelo_id: str
    puntaje: float
    umbral: float
    modelo: str
    corte_utc: datetime | None
    disponible_desde: datetime | None


@dataclass(frozen=True)
class RiesgoDisponible:
    """Variante ``disponible: true`` de ``riesgo`` (§5.4), sin otra clave."""

    puntaje: float
    umbral: float
    modelo: str
    corte_utc: datetime

    def __post_init__(self) -> None:
        # Los valores ya fueron validados por :func:`seleccionar_riesgo`; aquí
        # solo se normaliza el tipo para que la serialización sea JSON-nativa.
        object.__setattr__(self, "puntaje", float(self.puntaje))
        object.__setattr__(self, "umbral", float(self.umbral))

    @property
    def disponible(self) -> bool:
        return True

    @property
    def supera_umbral(self) -> bool:
        """Comparación **inclusiva**: ``puntaje >= umbral`` (§6.1)."""
        return self.puntaje >= self.umbral

    def como_dict(self) -> dict[str, object]:
        """``riesgo`` de §5.4 con sus seis claves y en su orden."""
        return {
            "disponible": self.disponible,
            "puntaje": self.puntaje,
            "umbral": self.umbral,
            "supera_umbral": self.supera_umbral,
            "modelo": self.modelo,
            "corte_utc": formatear_utc(self.corte_utc),
        }


@dataclass(frozen=True)
class RiesgoNoDisponiblePorCausa(RiesgoNoDisponible):
    """Variante no disponible del detalle **más** la causa interna.

    Hereda la forma y el ``motivo`` de :class:`app.servicios.rampa.RiesgoNoDisponible`
    y añade :attr:`causa` solo para el registro de la ruta y las pruebas:
    ``como_dict`` sigue publicando exactamente ``disponible`` y ``motivo``.
    """

    causa: str = CAUSA_SIN_REGISTRO

    def __post_init__(self) -> None:
        if self.causa not in CAUSAS:
            raise ValueError(f"causa: {self.causa!r} no está en {CAUSAS!r}.")


def puede_ver_puntaje(rol: object) -> bool:
    """``True`` solo para el rol verificado ``operador`` (§8).

    Cualquier otro valor —incluidos ``pasajero``, ``presentador``, ``None`` y
    roles fuera del catálogo— se cierra: no se publica el detalle de puntaje.
    """
    return rol == ROL_OPERADOR


def _es_instante(valor: object) -> bool:
    return (
        isinstance(valor, datetime)
        and valor.tzinfo is not None
        and valor.utcoffset() is not None
    )


def _es_numero_finito(valor: object) -> bool:
    # ``bool`` es subclase de ``int``: un margen booleano no es un margen.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False
    return math.isfinite(float(valor))


def _no_disponible(causa: str) -> RiesgoNoDisponiblePorCausa:
    return RiesgoNoDisponiblePorCausa(motivo=RIESGO_NO_DISPONIBLE_MOTIVO, causa=causa)


def _evaluar(
    registro: PuntajePersistido,
    *,
    equipaje_id: str,
    vuelo_id: str,
    fecha_alerta_utc: object,
) -> RiesgoDisponible | RiesgoNoDisponiblePorCausa:
    """Decide la variante de un registro presente; el orden fija la causa."""
    if registro.equipaje_id != equipaje_id:
        return _no_disponible(CAUSA_EQUIPAJE_DISTINTO)
    if registro.vuelo_id != vuelo_id:
        return _no_disponible(CAUSA_VUELO_DISTINTO)
    if registro.modelo != MODELO_ESPERADO:
        return _no_disponible(CAUSA_MODELO_NO_VERIFICADO)
    if not _es_numero_finito(registro.puntaje):
        return _no_disponible(CAUSA_PUNTAJE_NO_FINITO)
    if not _es_numero_finito(registro.umbral):
        return _no_disponible(CAUSA_UMBRAL_NO_FINITO)
    if not _es_instante(fecha_alerta_utc):
        return _no_disponible(CAUSA_ALERTA_NO_EVIDENCIADA)
    if not _es_instante(registro.corte_utc):
        return _no_disponible(CAUSA_CORTE_NO_EVIDENCIADO)
    if not _es_instante(registro.disponible_desde):
        return _no_disponible(CAUSA_DISPONIBLE_DESDE_NO_EVIDENCIADO)

    corte = registro.corte_utc
    disponible_desde = registro.disponible_desde
    alerta = fecha_alerta_utc

    # §6.1, comparaciones inclusivas (``<=``): el límite exacto sigue valiendo.
    if corte > alerta:
        return _no_disponible(CAUSA_CORTE_POSTERIOR_ALERTA)
    if disponible_desde > alerta:
        return _no_disponible(CAUSA_DISPONIBLE_DESPUES_ALERTA)
    # Coherencia: el puntaje no pudo existir antes del corte de sus variables.
    if disponible_desde < corte:
        return _no_disponible(CAUSA_DISPONIBLE_ANTES_DEL_CORTE)

    return RiesgoDisponible(
        puntaje=registro.puntaje,
        umbral=registro.umbral,
        modelo=registro.modelo,
        corte_utc=corte,
    )


def seleccionar_riesgo(
    registro: PuntajePersistido | None,
    *,
    equipaje_id: str,
    vuelo_id: str,
    fecha_alerta_utc: object,
    rol: object,
) -> RiesgoDisponible | RiesgoNoDisponible | None:
    """Selecciona y serializa la variante ``riesgo`` de una alerta (§5.4, §6.1).

    Precondición: el llamador ya autorizó la lectura de **esa** alerta y aporta
    el rol verificado del solicitante (§8). Esta capa no consulta la base: el
    registro persistido llega inyectado o como ``None``.

    Devolución:

    - :class:`RiesgoDisponible` cuando el par ``equipaje_id`` + ``vuelo_id``
      coincide, la procedencia del modelo es la esperada, el margen y el umbral
      son finitos y ``corte_utc``/``disponible_desde`` están evidenciados en UTC
      con ``disponible_desde >= corte_utc``, ambos ``<= fecha_alerta_utc``;
    - la variante no disponible con su ``motivo`` y su ``causa`` interna en
      cualquier otro caso de un rol habilitado;
    - ``None`` cuando el rol no recibe detalle de puntaje (§8): el llamador
      omite la clave ``riesgo``.
    """
    if not puede_ver_puntaje(rol):
        return None
    if registro is None:
        return _no_disponible(CAUSA_SIN_REGISTRO)
    return _evaluar(
        registro,
        equipaje_id=equipaje_id,
        vuelo_id=vuelo_id,
        fecha_alerta_utc=fecha_alerta_utc,
    )


__all__ = [
    "CAUSAS",
    "CAUSA_ALERTA_NO_EVIDENCIADA",
    "CAUSA_CORTE_NO_EVIDENCIADO",
    "CAUSA_CORTE_POSTERIOR_ALERTA",
    "CAUSA_DISPONIBLE_ANTES_DEL_CORTE",
    "CAUSA_DISPONIBLE_DESDE_NO_EVIDENCIADO",
    "CAUSA_DISPONIBLE_DESPUES_ALERTA",
    "CAUSA_EQUIPAJE_DISTINTO",
    "CAUSA_MODELO_NO_VERIFICADO",
    "CAUSA_PUNTAJE_NO_FINITO",
    "CAUSA_SIN_REGISTRO",
    "CAUSA_UMBRAL_NO_FINITO",
    "CAUSA_VUELO_DISTINTO",
    "CLAVES_RIESGO_DISPONIBLE",
    "MODELO_ESPERADO",
    "PuntajePersistido",
    "RIESGO_NO_DISPONIBLE_MOTIVO",
    "ROL_OPERADOR",
    "ROLES_SIN_PUNTAJE",
    "RiesgoDisponible",
    "RiesgoNoDisponiblePorCausa",
    "puede_ver_puntaje",
    "seleccionar_riesgo",
]
