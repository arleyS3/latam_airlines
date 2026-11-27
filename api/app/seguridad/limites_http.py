"""Adaptador FastAPI del límite de peticiones por principal (§8 · T10).

``app/seguridad/limites.py`` (commit ``5debee0``) decide el cupo; este módulo
solo lo enchufa a rutas **ya autenticadas**, sin redefinir el contrato ni la
identidad:

- ``identidad_de_lectura`` e ``identidad_de_copiloto`` son dependencias finas:
  reciben la ``Identidad`` que ya verificó ``identidad_actual`` (§8), usan solo
  su ``sub`` como principal del cubo y devuelven la **misma** identidad;
- todas las rutas de lectura comparten un único cubo de 240/min y Copiloto
  tiene el suyo de 60/min (§8). Un cubo agotado no consume ni libera el otro;
- un rechazo levanta ``LimiteExcedido`` y el manejador registrado publica el
  ``429 LIMITE_EXCEDIDO`` del catálogo de §4.3 con el sobre único de §4.1, el
  mismo ``traza_id`` en ``error``, ``meta`` y ``X-Traza-Id``, y un
  ``Retry-After`` entero positivo coherente con ``Decision.reintentar_en``;
- el estado es **una instancia de ``Limitador`` por app**, guardada en
  ``app.state``: dos apps nunca comparten cupos y el módulo no declara ningún
  singleton mutable. El candado de este archivo solo serializa la creación
  perezosa del estado, no el cupo.

Nunca se lee identidad cruda: este módulo no mira ``Authorization``, la query
ni el cuerpo. El principal es siempre ``identidad.sub`` de un JWT ya verificado
por ``identidad_actual``; un token ausente o inválido se rechaza antes de tocar
el limitador. Tampoco se imprime ni se devuelve el token ni la pregunta del
pasajero (§8, «Logs»).

Cableado previsto (lo hará la unidad de ruta, no este módulo)::

    from app.seguridad.limites_http import (
        IdentidadConCopiloto,
        IdentidadConLectura,
        instalar_limites,
    )

    app = FastAPI(...)
    instalar_limites(app)          # al construir la app, antes de servir

    @router.get("/rampa/alertas")
    def alertas(identidad: IdentidadConLectura) -> Sobre[Lista[Alerta]]: ...

    @router.post("/copiloto/consultas")
    def consulta(identidad: IdentidadConCopiloto) -> Sobre[Respuesta]: ...

``IdentidadConLectura`` e ``IdentidadConCopiloto`` ya incluyen
``identidad_actual``: una ruta declara **solo** el alias limitado (FastAPI
cachea la verificación) y recibe la identidad verificada. Declarar además
``IdentidadVerificada`` no duplica el cobro, pero es redundante.

``instalar_limites`` es el seam explícito que ``app/main.py`` deberá invocar al
construir la app. Registra el manejador de ``LimiteExcedido``; sin esa llamada
el rechazo no tendría sobre de error y saldría como ``500``. Por eso se instala
**antes** de servir: Starlette construye su pila de middleware al arrancar y un
manejador agregado después no se aplica. El helper es idempotente y la app
publicada hoy no lo invoca: esta unidad no modifica ``main.py``.
"""

from __future__ import annotations

import math
import threading
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from app.contrato.errores import respuesta_de_error
from app.contrato.modelos import CodigoError
from app.seguridad.dependencia import IdentidadVerificada
from app.seguridad.jwt import Identidad
from app.seguridad.limites import COPILOTO, LECTURA, Clase, Decision, Limitador

#: Atributo de ``app.state`` donde vive el ``Limitador`` de la instancia.
ATRIBUTO_LIMITADOR = "limitador_peticiones"
#: Cabecera estándar con los segundos que faltan para reintentar (§8, 429).
CABECERA_REINTENTO = "Retry-After"

#: Candado **de creación** del estado perezoso; no protege cupos ni se comparte.
#: Dos peticiones simultáneas de una app recién importada no crean dos
#: limitadores distintos y ninguna pierde el cupo que ya cobró.
_CANDADO_INSTALACION = threading.Lock()


class LimiteExcedido(Exception):
    """Rechazo del limitador para una clase de cubo; viaja solo en el proceso.

    No transporta token, identidad ni pregunta: únicamente la clase y la
    decisión ya calculada, que el manejador convierte en el sobre de §4.3.
    """

    def __init__(self, clase: Clase, decision: Decision) -> None:
        if decision.permitido:
            raise ValueError("LimiteExcedido exige una decisión denegada")
        super().__init__(f"límite de {clase} excedido")
        self.clase = clase
        self.decision = decision


def reintentar_en_segundos(decision: Decision) -> int:
    """``Retry-After`` en segundos enteros, positivo y nunca menor que el plazo.

    Se redondea hacia arriba: anunciar menos de lo que falta haría que el
    cliente reintente antes de que el permiso más antiguo venza y reciba otro
    429. ``max(1, …)`` garantiza un entero positivo aunque el plazo restante sea
    una fracción de segundo.
    """

    if decision.permitido:
        raise ValueError("una decisión permitida no publica Retry-After")
    return max(1, math.ceil(decision.reintentar_en))


def manejar_limite_excedido(
    request: Request, exc: LimiteExcedido
) -> JSONResponse:
    """``429 LIMITE_EXCEDIDO`` del catálogo con sobre, traza y ``Retry-After``.

    ``detalle`` queda vacío: §4.3 no define datos adicionales para este código
    y el plazo viaja en la cabecera. La respuesta la arma ``respuesta_de_error``
    (mismo ``traza_id`` y ``X-Traza-Id``); aquí solo se agrega ``Retry-After``.
    """

    respuesta = respuesta_de_error(request, CodigoError.LIMITE_EXCEDIDO, detalle={})
    respuesta.headers[CABECERA_REINTENTO] = str(reintentar_en_segundos(exc.decision))
    return respuesta


def registrar_manejador_de_limite(app: FastAPI) -> None:
    """Registra el manejador de ``LimiteExcedido``; es idempotente."""

    app.add_exception_handler(LimiteExcedido, manejar_limite_excedido)


def limitador_de(app: FastAPI) -> Limitador:
    """``Limitador`` de la app; lo crea una sola vez si aún no existe.

    Es la inicialización determinista y perezosa del estado por app. El
    cableado normal la evita con ``instalar_limites(app)`` al construir la app;
    esta ruta existe para que una app que use las dependencias sin instalarlas
    reciba un limitador propio, nunca uno global compartido.
    """

    estado = app.state
    limitador = getattr(estado, ATRIBUTO_LIMITADOR, None)
    if limitador is not None:
        return limitador
    with _CANDADO_INSTALACION:
        limitador = getattr(estado, ATRIBUTO_LIMITADOR, None)
        if limitador is None:
            limitador = Limitador()
            setattr(estado, ATRIBUTO_LIMITADOR, limitador)
    return limitador


def instalar_limites(
    app: FastAPI, *, limitador: Limitador | None = None
) -> Limitador:
    """Seam de instalación: fija el estado por app y registra el manejador.

    Se llama **una vez** al construir la app y antes de servir (ver el
    docstring del módulo). ``limitador`` permite inyectar un reloj de prueba; si
    se omite, se usa —o se crea— el de ``app.state``. Reemplazar un limitador
    ya instalado descartaría el cupo cobrado, así que se rechaza con
    ``ValueError`` en lugar de hacerlo en silencio.
    """

    if limitador is not None:
        existente = getattr(app.state, ATRIBUTO_LIMITADOR, None)
        if existente is not None and existente is not limitador:
            raise ValueError(
                "la app ya tiene un limitador instalado; instalar otro "
                "descartaría el cupo ya consumido"
            )
        setattr(app.state, ATRIBUTO_LIMITADOR, limitador)
    else:
        limitador = limitador_de(app)
    registrar_manejador_de_limite(app)
    return limitador


def _cobrar(request: Request, identidad: Identidad, clase: Clase) -> Identidad:
    """Cobra el cupo del principal verificado y devuelve la misma identidad."""

    decision = limitador_de(request.app).permitir(identidad.sub, clase)
    if not decision.permitido:
        raise LimiteExcedido(clase, decision)
    return identidad


def identidad_de_lectura(
    request: Request, identidad: IdentidadVerificada
) -> Identidad:
    """Identidad verificada con el cubo compartido de lectura (240/min, §8)."""

    return _cobrar(request, identidad, LECTURA)


def identidad_de_copiloto(
    request: Request, identidad: IdentidadVerificada
) -> Identidad:
    """Identidad verificada con el cubo propio de Copiloto (60/min, §8)."""

    return _cobrar(request, identidad, COPILOTO)


#: Anotaciones listas para las firmas de las rutas: ya autentican y limitan.
IdentidadConLectura = Annotated[Identidad, Depends(identidad_de_lectura)]
IdentidadConCopiloto = Annotated[Identidad, Depends(identidad_de_copiloto)]
