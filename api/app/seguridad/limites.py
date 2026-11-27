"""Límite de peticiones por principal autenticado: 60/min y 240/min (§8).

``AGENT.md`` §8 fija los límites del piloto:

- 60 peticiones por minuto y usuario en ``copiloto``;
- 240 peticiones por minuto y usuario en **lectura**, en un solo cubo
  compartido por todas las rutas de lectura;
- respuesta ``LIMITE_EXCEDIDO`` (429) cuando se supera.

Este módulo implementa **solo** esa decisión, como una pieza pura y segura
entre hilos. No autentica, no lee la petición cruda, no conoce FastAPI, no
abre base de datos, no escribe logs y no guarda estado en el módulo: el estado
vive en una instancia de ``Limitador`` que el proceso crea al arrancar.

Uso independiente (el router futuro lo aplica **después** de autenticar y
**antes** de consultar el almacén)::

    from app.contrato.errores import respuesta_de_error
    from app.contrato.modelos import CodigoError
    from app.seguridad.limites import COPILOTO, LECTURA, Limitador

    limitador = Limitador()          # una instancia por proceso, en app.state

    decision = limitador.permitir(identidad.sub, COPILOTO)
    if not decision.permitido:
        return respuesta_de_error(request, CodigoError.LIMITE_EXCEDIDO, detalle={})

``identidad.sub`` es el ``sub`` ya verificado por la guarda (§8); el limitador
nunca lo deduce de ``Authorization``, de una cabecera de proxy ni del cuerpo.
El router decide además si publica ``Retry-After`` con
``decision.reintentar_en``; esta unidad no toca routers ni ``app/main.py``.

Decisiones de diseño:

- **Ventana deslizante exacta.** Cada permiso concedido se registra con su
  instante monótono y cuenta mientras ``t > ahora - 60``. La ventana es
  ``(ahora - 60, ahora]``: un evento del instante ``t`` deja de contar
  exactamente en ``t + 60``. No es una ventana fija por minuto de calendario,
  así que no hay ráfagas del doble del cupo al cambiar de minuto.
- **Solo los permisos concedidos consumen cupo.** Un rechazo no se registra:
  martillar con peticiones rechazadas no agranda el estado ni alarga el
  castigo. ``reintentar_en`` informa cuánto falta para que venza el permiso
  más antiguo.
- **Reloj inyectado y monótono.** Por defecto ``time.monotonic``, que no salta
  con cambios de hora del sistema. Las pruebas inyectan un reloj falso y
  determinista. Un reloj que retrocede o no es finito levanta ``ValueError``
  antes de mutar estado: un instante futuro registrado por error nunca
  vencería.
- **Un candado por instancia.** Comprobar y registrar son una sola sección
  crítica; dos peticiones solapadas del mismo principal nunca pueden pasar una
  de más. El candado protege el diccionario completo de la instancia.
- **Limpieza acotada.** En cada llamada se podan los eventos vencidos del
  principal consultado; además, una vez por ventana (y con ``limpiar()``) se
  recorren todos los principales y se eliminan los que ya no tienen eventos.
  El barrido periódico acota el trabajo amortizado y la memoria: como máximo se
  conservan los principales con actividad dentro de la ventana, cada uno con a
  lo sumo 60 + 240 instantes.
- **Sin tope arbitrario de principales.** No hay un máximo de principales que
  pueda rechazar a un llamador autorizado: la memoria crece con los
  principales auténticos activos en la ventana, no con el histórico. Un tope
  fijo convertiría una decisión de capacidad en un ``LIMITE_EXCEDIDO`` a quien
  no lo merece. El costo de un pico de principales queda acotado por la
  ventana y por los límites por principal; la capacidad del proceso se
  dimensiona en el despliegue. No hay un hilo de fondo: si el proceso deja de
  recibir peticiones, el estado se conserva hasta la siguiente llamada, que
  dispara el barrido.
- **Sin singleton global.** El módulo solo declara constantes. Cada proceso
  crea su ``Limitador`` y lo comparte a través de ``app.state``; dos instancias
  no comparten cupos (y así lo prueba la suite).
- **Nada de datos personales.** El principal es la clave del diccionario y no
  se registra, imprime ni escribe en logs. Este módulo no importa
  ``logging``. Si un día hace falta observabilidad, se publican conteos, nunca
  el identificador ni la pregunta del pasajero (§8, «Logs»).

**Alcance del piloto y escalado.** El estado es **por proceso**: en una sola
instancia (el piloto actual) el límite efectivo es 60/240 por minuto. Con
varios workers de uvicorn o varias réplicas, cada proceso lleva su propio
contador y el límite efectivo se multiplica por el número de procesos. Para
escalar hay que mover el estado a un almacén compartido (Redis o Postgres) con
la misma semántica de ventana deslizante y limpieza; este módulo no lo hace y
no debe considerarse un límite distribuido.

Los tipos de ``datos`` y los errores del contrato no se redefinen aquí: el
futuro router mapea ``permitido = False`` a ``LIMITE_EXCEDIDO`` de
``app.contrato.errores`` (429, mensaje exacto de §4.3).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Literal

#: Cubos de §8: Copiloto y el cubo compartido de lectura.
Clase = Literal["copiloto", "lectura"]

#: Clave del cubo de Copiloto (60 por minuto y usuario).
COPILOTO: Clase = "copiloto"
#: Clave del cubo compartido de lectura (240 por minuto y usuario).
LECTURA: Clase = "lectura"

#: Límite de peticiones de Copiloto por ventana y principal (§8).
LIMITE_COPILOTO = 60
#: Límite de peticiones de lectura por ventana y principal (§8).
LIMITE_LECTURA = 240
#: Ventana deslizante en segundos: un minuto (§8).
VENTANA_SEGUNDOS = 60.0

#: Límite por clase. Es la única tabla que decide el cupo.
_CLASES: tuple[Clase, ...] = (COPILOTO, LECTURA)


def _limite(clase: Clase) -> int:
    """Cupo de la clase ya validada; no hay una tercera clase posible."""

    return LIMITE_COPILOTO if clase == COPILOTO else LIMITE_LECTURA


@dataclass(frozen=True)
class Decision:
    """Resultado de una petición al limitador.

    ``permitido`` es la decisión; ``restantes`` es el cupo que queda **después**
    de esta petición (0 si fue rechazada) y ``reintentar_en`` es el tiempo en
    segundos hasta que venza el permiso más antiguo (0.0 si fue permitida).
    """

    permitido: bool
    restantes: int
    reintentar_en: float


@dataclass
class _Cupo:
    """Instantes monótonos de los permisos concedidos a un principal."""

    copiloto: deque[float] = field(default_factory=deque)
    lectura: deque[float] = field(default_factory=deque)

    def cola(self, clase: Clase) -> deque[float]:
        return self.copiloto if clase == COPILOTO else self.lectura


class Limitador:
    """Limitador de ventana deslizante por principal, seguro entre hilos.

    Una instancia por proceso (sin singleton global). El principal lo entrega
    la guarda ya autenticada; este objeto no autentica ni normaliza la
    identidad. El reloj se inyecta para poder probar las fronteras con un reloj
    falso determinista.
    """

    def __init__(self, *, reloj: Callable[[], float] = time.monotonic) -> None:
        self._reloj = reloj
        self._candado = threading.RLock()
        self._cupos: dict[str, _Cupo] = {}
        self._ultimo_barrido: float | None = None
        self._ultimo_reloj: float | None = None

    def permitir(self, principal: str, clase: Clase = LECTURA) -> Decision:
        """Decide y, si se concede, registra una petición del principal.

        ``clase`` es ``COPILOTO`` o ``LECTURA``; cualquier otro valor levanta
        ``ValueError`` sin crear estado. ``principal`` debe ser el sujeto
        autenticado no vacío, tal como lo entrega la guarda: se usa **exacto**
        como clave, sin recortar ni normalizar, para que dos identidades
        distintas nunca compartan cupo.
        """

        if not isinstance(principal, str) or not principal.strip():
            raise ValueError(
                "el principal debe ser el sujeto autenticado, no una cadena vacía"
            )
        if clase not in _CLASES:
            raise ValueError(f"clase de límite desconocida: {clase!r}")

        with self._candado:
            ahora = self._ahora()
            cupo = self._cupos.get(principal)
            if cupo is None:
                cupo = _Cupo()
                self._cupos[principal] = cupo

            cola = cupo.cola(clase)
            limite = _limite(clase)
            self._podar(cola, ahora)

            if len(cola) >= limite:
                decision = Decision(
                    permitido=False,
                    restantes=0,
                    reintentar_en=max(cola[0] + VENTANA_SEGUNDOS - ahora, 0.0),
                )
            else:
                cola.append(ahora)
                decision = Decision(
                    permitido=True,
                    restantes=limite - len(cola),
                    reintentar_en=0.0,
                )

            self._barrer_si_toca(ahora)
            return decision

    def limpiar(self) -> int:
        """Elimina los principales sin actividad y devuelve cuántos quitó.

        La operación es explícita para el mantenimiento y para las pruebas; el
        barrido automático ya ocurre una vez por ventana durante ``permitir``.
        """

        with self._candado:
            ahora = self._ahora()
            antes = len(self._cupos)
            self._barrer(ahora)
            self._ultimo_barrido = ahora
            return antes - len(self._cupos)

    @property
    def principales_activos(self) -> int:
        """Principales con al menos un evento retenido (solo lectura)."""

        with self._candado:
            return len(self._cupos)

    @property
    def eventos_en_memoria(self) -> int:
        """Instantes retenidos en ambos cubos; sirve para verificar la limpieza."""

        with self._candado:
            return sum(
                len(cupo.copiloto) + len(cupo.lectura)
                for cupo in self._cupos.values()
            )

    def _ahora(self) -> float:
        """Instante actual del reloj inyectado, validado como monótono."""

        ahora = float(self._reloj())
        if not math.isfinite(ahora):
            raise ValueError("el reloj del limitador debe ser un número finito")
        if self._ultimo_reloj is not None and ahora < self._ultimo_reloj:
            raise ValueError(
                "el reloj del limitador debe ser monótono: retrocedió de "
                f"{self._ultimo_reloj} a {ahora}"
            )
        self._ultimo_reloj = ahora
        return ahora

    @staticmethod
    def _podar(cola: deque[float], ahora: float) -> None:
        """Descarta los eventos que ya salieron de la ventana ``(ahora-60, ahora]``."""

        vencido = ahora - VENTANA_SEGUNDOS
        while cola and cola[0] <= vencido:
            cola.popleft()

    def _barrer_si_toca(self, ahora: float) -> None:
        """Barrido global amortizado: como máximo una vez por ventana."""

        if self._ultimo_barrido is None:
            self._ultimo_barrido = ahora
            return
        if ahora - self._ultimo_barrido < VENTANA_SEGUNDOS:
            return
        self._ultimo_barrido = ahora
        self._barrer(ahora)

    def _barrer(self, ahora: float) -> None:
        """Poda ambos cubos de todos los principales y quita los vacíos."""

        for principal, cupo in list(self._cupos.items()):
            self._podar(cupo.copiloto, ahora)
            self._podar(cupo.lectura, ahora)
            if not cupo.copiloto and not cupo.lectura:
                del self._cupos[principal]
