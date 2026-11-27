"""Idempotencia de mutaciones ``POST``: alcance, huella y repetición (§4.2, §5.5).

``AGENT.md`` §4.2 fija la regla de mutaciones del contrato único —«``POST`` exige
header ``Idempotency-Key`` (UUID). Repetir la clave devuelve el mismo ``datos``
con ``datos.idempotente = true``; ``meta`` no cambia de forma»— y §5.5 la
detalla: repetir la clave no vuelve a escribir y una clave reutilizada con otro
cuerpo responde ``CONFLICTO_IDEMPOTENCIA`` (409). ``§7.4`` es la misma regla del
lado del simulador: el almacén guarda la respuesta por clave y la relectura
devuelve ``idempotente: true``. Este módulo es el único lugar donde se decide
esa repetición, para que ningún router invente su propia comparación.

El módulo es **puro**: no abre base de datos, no lee el entorno, no conoce
tablas ni rutas concretas. Recibe el almacén por parámetro (``AlmacenDeIdempotencia``)
y la mutación como una función que devuelve su ``datos``. Así la misma regla se
prueba con un almacén en memoria y se enchufa en producción con un adaptador de
Postgres, sin duplicar la decisión.

Decisiones que no se pueden cambiar sin cambiar el contrato:

- **Nadie ejecuta antes de tener el reclamo.** El llamado de la mutación no lo
  invoca este módulo: lo invoca el almacén **dentro** de su operación atómica
  ``ejecutar_una_vez``, que primero excluye a cualquier otra petición de la
  misma clave de almacén. Sin reclamo no hay llamado, así que dos peticiones
  solapadas no pueden escribir dos veces: una ejecuta y la otra recibe la
  repetición o el conflicto. El reclamo, el llamado y la persistencia son una
  sola operación; si el llamado o la persistencia fallan, se revierte el
  reclamo completo y **el fallo no queda cacheado**.
- **La clave es un UUID en forma canónica.** Se acepta cualquier versión
  (``§4.2`` solo pide UUID; ``§5.5`` pide v4 al cliente) y se normaliza a
  minúsculas tras recortar espacios y tabuladores, para que el mismo UUID
  escrito de otra forma no cree dos registros. Las formas que ``uuid.UUID``
  tolera pero el contrato no publica —sin guiones, ``{…}``, ``urn:uuid:…``— se
  rechazan con ``PETICION_INVALIDA`` en vez de normalizarse en silencio, y un
  salto de línea se rechaza en lugar de recortarse: no son OWS de una cabecera
  HTTP válida.
- **El alcance es principal autenticado + recurso + clave.** El principal lo
  entrega la guarda de la ruta, ya autenticado (§8); este módulo **nunca** lo
  deduce de la petición —ni de ``Authorization``, ni de una cabecera de proxy,
  ni del cuerpo— porque una cabecera sin validar no identifica a nadie. El
  alcance se arma con ``clave_de_almacen``, que exige los dos datos y escapa el
  separador para que dos alcances distintos no puedan escribirse igual. Todo
  almacén persistente futuro tiene que indexar por ese alcance completo: la
  misma clave de dos pasajeros, o de dos recursos, son registros distintos.
- **La huella es canónica.** Se calcula sobre el cuerpo normalizado a JSON
  (``jsonable_encoder``: un modelo y su diccionario equivalente dan lo mismo) y
  serializado con claves ordenadas y sin espacios, en UTF-8: el orden de las
  claves no cambia la huella y cualquier diferencia de contenido sí. Un cuerpo
  distinto —un valor, un tipo o una clave de más— es otra carga y por tanto un
  conflicto.
- **``datos`` tiene que declarar ``idempotente``.** Es el indicador de §4.2, y
  el ayudante lo fija él mismo: ``false`` en la primera ejecución y ``true`` en
  la repetición. Un ``datos`` que no lo declare (campo del modelo o clave del
  diccionario) levanta ``ValueError`` en vez de publicar un sobre incompleto.
- **La respuesta es una instantánea, no una vista del almacén.** Lo que el
  almacén guarda y lo que el sobre publica son estructuras separadas, en
  profundidad: ni la primera respuesta ni la repetición comparten el
  diccionario —ni sus listas y diccionarios anidados— con el registro
  persistido. Si compartieran contenedores, cualquiera que mutara el ``datos``
  de la respuesta corrompería la carga guardada y todas las repeticiones
  siguientes. El registro que se persiste también es una instantánea del
  ``datos`` que devolvió la mutación, para que la ruta no pueda alterarlo
  después de responder.

Integración pendiente (T13, ``§7.4``): el adaptador de Postgres debe reclamar la
clave de almacén con una transacción —``pg_advisory_xact_lock`` o
``insert … on conflict (alcance) do nothing`` más relectura—, ejecutar la
mutación en esa misma transacción y confirmar respuesta y escritura juntas; si
el llamado falla, la transacción se revierte y la clave queda libre. Este módulo
no hace SQL ni abre conexiones.

Uso desde un router::

    try:
        sobre = ejecutar_idempotente(
            request,
            principal=principal_autenticado,   # lo resolvió la guarda
            recurso="simulacion.avanzar",
            almacen=almacen,
            cuerpo=cuerpo,
            ejecutar=avanzar,
            origen="postgres",
            version_datos="semilla-2026-11-18",
        )
    except RechazoDeIdempotencia as rechazo:
        return respuesta_de_rechazo(request, rechazo)
    respuesta.headers["X-Traza-Id"] = sobre.meta.traza_id
    return sobre

El rechazo se publica con ``respuesta_de_rechazo``, que delega en el error único
de ``app.contrato.errores``: el mensaje y el estado salen del catálogo de §4.3,
no de este módulo.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.contrato.errores import MENSAJES, respuesta_de_error
from app.contrato.modelos import CodigoError
from app.contrato.sobre import (
    Aviso,
    Origen,
    Sobre,
    sobre_de_exito,
    traza_de_la_peticion,
)

#: Cabecera obligatoria de toda mutación (§4.2, §5.5).
CABECERA = "Idempotency-Key"
#: Indicador que el ayudante fija en ``datos``: ``false`` la primera vez, ``true`` al repetir.
CAMPO_INDICADOR = "idempotente"
#: Forma canónica: 8-4-4-4-12 hexadecimales. Ni corchetes, ni ``urn:``, ni sin guiones.
FORMA_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
#: Motivos de rechazo; viajan en ``error.detalle.motivo``, nunca el valor recibido.
MOTIVO_AUSENTE = "ausente"
MOTIVO_NO_UUID = "no_es_uuid"
MOTIVO_CUERPO_DISTINTO = "cuerpo_distinto"
#: Separador de las tres partes del alcance: principal, recurso y clave.
SEPARADOR_DE_ALCANCE = ":"
#: Caracteres que se dejan legibles al escapar cada parte del alcance.
LEGIBLES_EN_EL_ALCANCE = "-._~@"


class RechazoDeIdempotencia(Exception):
    """Petición rechazada por el contrato de idempotencia (§4.3).

    Lleva el código del catálogo y el ``detalle`` ya listo para publicar: el
    campo del contrato y el motivo, sin el valor recibido ni el cuerpo. La ruta
    lo traduce con :func:`respuesta_de_rechazo`; el mensaje exacto sale de
    ``MENSAJES`` y no se redacta aquí.
    """

    def __init__(self, codigo: CodigoError, motivo: str) -> None:
        self.codigo = codigo
        self.motivo = motivo
        self.detalle: dict[str, Any] = {"campo": CABECERA, "motivo": motivo}
        super().__init__(f"{codigo.value}: {CABECERA} {motivo}")

    @property
    def mensaje(self) -> str:
        """``error.mensaje`` exacto de §4.3 para este código."""

        return MENSAJES[self.codigo]


@dataclass(frozen=True)
class RegistroDeIdempotencia:
    """Lo que el almacén guarda por alcance: la huella de la carga y su respuesta.

    ``datos`` es la respuesta ya publicable —JSON normalizado, con
    ``idempotente: false``—, de modo que una repetición devuelve exactamente lo
    mismo salvo el indicador.
    """

    huella: str
    datos: dict[str, Any]


@dataclass(frozen=True)
class ResultadoDeIdempotencia:
    """Resultado de la operación atómica del almacén.

    ``repetido`` distingue las dos únicas salidas posibles: ``False`` cuando
    esta petición reclamó la clave y el llamado corrió dentro del reclamo, y
    ``True`` cuando la clave ya existía y **no se llamó a nadie**. ``registro``
    es, en ambos casos, lo que quedó guardado: el almacén nunca devuelve un
    registro que no esté persistido.
    """

    registro: RegistroDeIdempotencia
    repetido: bool


class AlmacenDeIdempotencia(Protocol):
    """Almacén atómico del reclamo, el llamado y la persistencia.

    Es la única pieza que decide exclusión mutua; el módulo no ejecuta el
    llamado por su cuenta, así que ninguna ruta puede escribir antes de que el
    almacén haya excluido a las peticiones concurrentes de la misma clave.

    Contrato que un adaptador persistente tiene que cumplir:

    - indexar por la clave de almacén completa —principal autenticado, recurso y
      clave—, nunca solo por la clave del cliente;
    - si el alcance ya existe, **no llamar** a ``ejecutar`` y devolver ese
      registro con ``repetido=True``;
    - si no existe, reclamarlo de forma exclusiva (bloqueo o inserción con
      conflicto), llamar a ``ejecutar`` **exactamente una vez** dentro del
      reclamo y persistir el registro que devuelve, con ``repetido=False``;
    - si ``ejecutar`` o la persistencia fallan, revertir el reclamo completo y
      propagar la excepción: un fallo no deja respuesta cacheada ni la clave
      ocupada.
    """

    def ejecutar_una_vez(
        self, clave_de_almacen: str, ejecutar: Callable[[], RegistroDeIdempotencia]
    ) -> ResultadoDeIdempotencia:
        """Reclama el alcance y ejecuta la mutación dentro del reclamo."""


def clave_de_idempotencia(valor: str | None) -> str:
    """Valida la cabecera y la devuelve en forma canónica (minúsculas).

    Ausente, vacía o con otra forma ⇒ ``PETICION_INVALIDA`` con el motivo
    correspondiente (§4.3). Solo se recortan espacios y tabuladores alrededor:
    un valor con un salto de línea no es una cabecera válida.
    """

    limpio = (valor or "").strip(" \t")
    if not limpio:
        raise RechazoDeIdempotencia(CodigoError.PETICION_INVALIDA, MOTIVO_AUSENTE)
    if FORMA_UUID.fullmatch(limpio) is None:
        raise RechazoDeIdempotencia(CodigoError.PETICION_INVALIDA, MOTIVO_NO_UUID)
    return limpio.lower()


def clave_de_la_peticion(request: Request) -> str:
    """Lee ``Idempotency-Key`` de la petición y la normaliza (§4.2)."""

    return clave_de_idempotencia(request.headers.get(CABECERA))


def _parte_del_alcance(valor: str | None, nombre: str) -> str:
    """Escapa una parte del alcance y exige que esté presente.

    El principal y el recurso son decisiones ya tomadas (guarda de la ruta y
    ruta declarada), no datos que este módulo pueda suponer: si faltan, se falla
    cerrado con ``ValueError`` en vez de inventar un alcance compartido.
    """

    limpio = (valor or "").strip()
    if not limpio:
        raise ValueError(
            f"el alcance de idempotencia exige {nombre} "
            "(principal autenticado y recurso declarado; AGENT.md §4.2, §8)"
        )
    return quote(limpio, safe=LEGIBLES_EN_EL_ALCANCE)


def clave_de_almacen(*, principal: str, recurso: str, clave: str) -> str:
    """Alcance del almacén: ``<principal>:<recurso>:<clave canónica>``.

    Las tres partes viajan escapadas, así que el separador no se puede inyectar
    y dos alcances distintos nunca producen la misma cadena. El principal tiene
    que ser el sujeto **autenticado** por la guarda de la ruta: este módulo no
    lo lee de la petición.
    """

    return SEPARADOR_DE_ALCANCE.join(
        (
            _parte_del_alcance(principal, "principal"),
            _parte_del_alcance(recurso, "recurso"),
            clave_de_idempotencia(clave),
        )
    )


def huella_del_cuerpo(cuerpo: Any) -> str:
    """Huella SHA-256 del cuerpo canónico: solo depende del contenido.

    El cuerpo se normaliza a JSON con ``jsonable_encoder`` (un modelo Pydantic y
    su diccionario equivalente dan la misma huella) y se serializa con claves
    ordenadas, sin espacios y en UTF-8, igual que el cuerpo canónico del
    validador de caché (``app.contrato.cache``): el mismo contenido da siempre
    el mismo texto, en cualquier proceso y en cualquier máquina.
    """

    canonico = json.dumps(
        jsonable_encoder(cuerpo),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def _instantanea(datos: dict[str, Any]) -> dict[str, Any]:
    """Copia profunda de ``datos``: la respuesta no comparte contenedores.

    El almacén guarda su propio registro y el sobre publica una estructura
    separada. Se copia en profundidad porque ``datos`` puede traer listas y
    diccionarios anidados: una copia superficial dejaría esos contenedores
    aliados y mutar la respuesta alteraría la carga guardada (y con ella todas
    las repeticiones siguientes).
    """

    return deepcopy(datos)


def respuesta_de_rechazo(
    request: Request, rechazo: RechazoDeIdempotencia
) -> JSONResponse:
    """Publica el rechazo con el sobre de error único (§4.1, §4.3)."""

    return respuesta_de_error(request, rechazo.codigo, rechazo.detalle)


def _marcar(datos: Any, valor: bool) -> Any:
    """Fija ``idempotente`` en ``datos``, que tiene que declararlo (§4.2).

    Con un modelo Pydantic se copia con el campo declarado; con un diccionario
    se reemplaza la clave. Si el indicador no está declarado se levanta
    ``ValueError``: publicar una mutación sin él rompería el contrato.
    """

    if isinstance(datos, BaseModel):
        if CAMPO_INDICADOR not in type(datos).model_fields:
            raise ValueError(
                f"los datos de una mutación declaran {CAMPO_INDICADOR} "
                "(AGENT.md §4.2)"
            )
        return datos.model_copy(update={CAMPO_INDICADOR: valor})
    if isinstance(datos, Mapping):
        if CAMPO_INDICADOR not in datos:
            raise ValueError(
                f"los datos de una mutación declaran {CAMPO_INDICADOR} "
                "(AGENT.md §4.2)"
            )
        return {**datos, CAMPO_INDICADOR: valor}
    raise ValueError(
        "los datos de una mutación son un modelo o un diccionario, "
        f"no {type(datos).__name__} (AGENT.md §4.2)"
    )


def _sobre_de_repeticion(
    request: Request,
    *,
    previo: RegistroDeIdempotencia,
    huella: str,
    recurso: str,
    origen: Origen,
    version_datos: str,
    corte_utc: str | None,
    avisos: Sequence[Aviso] | None,
) -> Sobre[dict[str, Any]]:
    """Repetición: mismo ``datos`` con ``idempotente: true``, o conflicto 409."""

    if previo.huella != huella:
        raise RechazoDeIdempotencia(
            CodigoError.CONFLICTO_IDEMPOTENCIA, MOTIVO_CUERPO_DISTINTO
        )
    publicados = _instantanea(previo.datos)
    publicados[CAMPO_INDICADOR] = True
    return sobre_de_exito(
        datos=publicados,
        recurso=recurso,
        traza_id=traza_de_la_peticion(request),
        origen=origen,
        version_datos=version_datos,
        corte_utc=corte_utc,
        avisos=avisos,
    )


def ejecutar_idempotente(
    request: Request,
    *,
    principal: str,
    recurso: str,
    almacen: AlmacenDeIdempotencia,
    cuerpo: Any,
    ejecutar: Callable[[], Any],
    origen: Origen,
    version_datos: str,
    corte_utc: str | None = None,
    avisos: Sequence[Aviso] | None = None,
) -> Sobre[dict[str, Any]]:
    """Ejecuta la mutación una sola vez por alcance y publica el sobre único.

    Pasos: valida la cabecera (§4.2), calcula la huella canónica del cuerpo y
    entrega al almacén una sola operación —reclamo, llamado y persistencia—
    que corre bajo exclusión de la misma clave de almacén. ``principal`` es el
    sujeto ya autenticado por la guarda de la ruta: no se deduce de la petición.
    El llamado de la mutación se ejecuta **dentro** de esa operación, nunca
    antes, así que dos peticiones solapadas no pueden escribir dos veces.

    Una clave repetida con el mismo cuerpo devuelve el ``datos`` guardado con
    ``idempotente: true`` sin volver a ejecutar; con otro cuerpo levanta
    ``CONFLICTO_IDEMPOTENCIA``. El ``datos`` publicado —primera vez y
    repetición— es el mismo diccionario JSON, y la ``meta`` conserva sus siete
    claves en ambos casos. Si el llamado o la persistencia fallan, el almacén
    revierte el reclamo y la excepción sube: no se cachea nada.
    """

    clave = clave_de_la_peticion(request)
    huella = huella_del_cuerpo(cuerpo)
    alcance = clave_de_almacen(
        principal=principal, recurso=recurso, clave=clave
    )

    def producir() -> RegistroDeIdempotencia:
        """Datos publicables de esta ejecución; el almacén lo persiste tal cual."""

        datos = _instantanea(jsonable_encoder(_marcar(ejecutar(), False)))
        return RegistroDeIdempotencia(huella=huella, datos=datos)

    resultado = almacen.ejecutar_una_vez(alcance, producir)
    if resultado.repetido:
        return _sobre_de_repeticion(
            request,
            previo=resultado.registro,
            huella=huella,
            recurso=recurso,
            origen=origen,
            version_datos=version_datos,
            corte_utc=corte_utc,
            avisos=avisos,
        )

    return sobre_de_exito(
        datos=_instantanea(resultado.registro.datos),
        recurso=recurso,
        traza_id=traza_de_la_peticion(request),
        origen=origen,
        version_datos=version_datos,
        corte_utc=corte_utc,
        avisos=avisos,
    )
