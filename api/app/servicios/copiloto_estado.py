"""Respuesta mixta del Copiloto de Equipaje (T12 · S8 · ``AGENT.md`` §5.2/§6.2).

Ensambla en **un solo** ``datos`` el segmento ``ESTADO`` —construido a partir de
un :class:`EstadoEquipaje` **ya autorizado y ya proyectado** al corte— con el
segmento documental ``PROCEDIMIENTO`` o ``ATENCION_HUMANA`` que devuelve la
recuperación TF-IDF existente, reutilizando sin cambios las guardas de canal de
``app.servicios.copiloto``.

Capa **pura**: no autentica, no autoriza, no consulta la base de datos, no lee
el reloj, no accede a la red y no conoce HTTP. Recibe el estado que la capa de
permisos ya resolvió (§8) y la base documental ya cargada, y devuelve las
``datos.intencion``, ``datos.segmentos``, ``datos.requiere_humano`` y
``datos.modo`` del contrato (§5.2, §9).

Reglas aplicadas, todas de ``AGENT.md``:

- **Guardas de canal primero** (§6.2): la negativa segura de
  :func:`app.servicios.copiloto.evaluar_canal` decide antes de citar y antes de
  cualquier ``ESTADO``; viaja **sin fuente** y nunca afirma peso, riesgo,
  ubicación ni pérdida. Esta capa no reordena ni amplía esas guardas, pero sí
  informa ``requiere_humano: true`` cuando la intención es ``FUERA_DE_ALCANCE``
  (§5.2: «requiere_humano = true cuando la intención es ATENCION_HUMANA o el
  tema excede el catálogo»), también si el tema interno llegó evadido con
  separadores, *leetspeak* o homóglifos.
- **Orden de segmentos** (§6.2, «el frontend pinta segmentos en orden»):
  ``ESTADO`` primero y después ``PROCEDIMIENTO`` o ``ATENCION_HUMANA``, y solo
  cuando la recuperación aporta una cita defendible (umbral 0.24 y margen 0.06
  de :func:`app.servicios.documentos.recuperar`).
- **Intención** (§5.2): ``MIXTA`` con estado y cita, ``ESTADO`` con solo estado,
  ``PROCEDIMIENTO`` con solo cita y ``ACLARACION`` cuando no hay ninguna. Con
  una cita de categoría ``atencion`` el segmento es ``ATENCION_HUMANA`` y
  ``requiere_humano`` pasa a ``true`` (§6.2, «deriva a persona»); con
  ``FUERA_DE_ALCANCE`` también es ``true``, porque el tema excede el catálogo.
- **Sin lecturas al corte** (§6.2): título «Actualización pendiente» y un
  mensaje que **no** afirma pérdida; sin lectura no hay fuente que citar.
- **Lenguaje corriente y sin códigos internos** (§5.2): el segmento ``ESTADO``
  nombra la zona por su ``nombre_zona`` —nunca el ``nodo_id``—, traduce el tipo
  de evento a español y deja el código del equipaje fuera de la frase, porque
  la consulta ya identifica el caso. El catálogo de zonas lo aporta la
  transacción que ya leyó los eventos (:func:`con_zonas`); sin él la frase
  degrada a ciudad e instante y jamás al identificador del nodo.
- **Solo lecturas confirmadas y hasta el corte** (§5.1, §6.2): esta capa no
  recibe eventos crudos, así que no puede reclasificar un resultado; además
  comprueba que la lectura proyectada no sea posterior al corte. Un
  ``EstadoEquipaje`` que cite un escaneo futuro o que traiga historial sin
  último escaneo es una proyección inconsistente y falla con
  :class:`ErrorComposicion`: nunca se publica.
- **Un equipaje por consulta** (§6.2): la consulta no busca otro equipaje. Si la
  petición declara un ``equipaje_id`` distinto del proyectado, o si la pregunta
  nombra un código distinto, la capa falla de forma explícita en vez de
  responder con el estado ajeno.

Frontera pública de §5.2. §5.2 enumera «más de un código ``BAG-``» entre los
motivos de ``PETICION_INVALIDA`` (400) y §6.2 lo trata como guarda de canal
``ACLARACION``. Como aquí se compone la respuesta **pública**, la precedencia es
la de §5.2: :func:`validar_peticion_publica` rechaza con
:class:`~app.servicios.copiloto.PeticionInvalida` la pregunta con dos códigos
``BAG-`` **distintos** (motivo ``equipajes_multiples``) antes de evaluar
cualquier guarda, para que el router responda 400 sin componer segmentos. La
guarda de §6.2 :func:`~app.servicios.copiloto.evaluar_canal` **no** se modifica:
sigue devolviendo ``ACLARACION`` para esa pregunta en la capa de canal, y las
pruebas existentes de §6.2 se conservan tal cual. Repetir el mismo código no es
ambigüedad.

Consecuencia que se documenta para que nadie la «arregle» por error: en la ruta
pública la guarda ``EQUIPAJES_MULTIPLES`` es **código muerto**. El 400 de
:func:`validar_peticion_publica` gana siempre —se evalúa antes y sobre la misma
pregunta—, así que ``evaluar_canal`` nunca puede devolver esa guarda aquí. Se
conserva porque §6.2 la define para el canal, porque la capa de canal la prueba
por sí misma y porque retirarla obligaría a reordenar la frontera, que es
justamente lo que §5.2 no permite.

Deuda registrada, sin cambios en esta unidad: una pregunta **mixta** que mezcla
un término interno con una parte respondible —«¿cuál es el puntaje y dónde está
mi maleta BAG-000040?»— se rechaza completa y pierde la parte respondible. La
guarda de §6.2 es de canal y gana entera; rescatar el segmento ``ESTADO``
requiere una regla de segmentación que §6.2 no define, así que queda diferido y
no se improvisa aquí.

Quedan fuera de esta unidad —son de la ruta, no de la composición— la
autenticación y autorización por rol, el corte ``min(corte_solicitado, now())``,
la consulta a Postgres, el sobre ``Sobre[T]``, los avisos ``RESPUESTA_MIXTA``,
``consulta_id`` y el ``ETag``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from app.servicios.copiloto import (
    CATEGORIA_ATENCION,
    MODOS,
    MODO_ESTRUCTURADO,
    SIN_CITA_MENSAJE,
    SIN_CITA_TITULO,
    ErrorModo,
    PeticionInvalida,
    RespuestaCopiloto,
    codigos_equipaje,
    evaluar_canal,
    segmento_atencion_humana,
    segmento_procedimiento,
    validar_peticion,
)
from app.servicios.documentos import BaseConocimiento, Recuperacion, recuperar
from app.servicios.estado import EstadoEquipaje, Escaneo

#: Motivo informado en ``error.detalle.motivo`` cuando la pregunta mezcla
#: equipajes distintos (§5.2: «más de un código ``BAG-``»).
MOTIVO_EQUIPAJES_MULTIPLES = "equipajes_multiples"

#: Título del segmento ``ESTADO`` sin lecturas al corte (§6.2, texto exacto).
TITULO_ACTUALIZACION_PENDIENTE = "Actualización pendiente"

#: Títulos por ``tipo_evento`` del catálogo cerrado (§2). Solo nombran la
#: lectura confirmada; el ``CHECKIN`` usa el título del ejemplo de §5.2 y
#: ninguno afirma pérdida, peso, riesgo ni ubicación futura.
TITULOS_POR_TIPO_EVENTO: Mapping[str, str] = {
    "CHECKIN": "Equipaje recibido",
    "CLASIFICACION_ORIGEN": "Equipaje clasificado en origen",
    "CARGA_CONFIRMADA": "Equipaje cargado",
    "DESCARGA_CONFIRMADA": "Equipaje descargado",
    "CLASIFICACION_DESTINO": "Equipaje clasificado en destino",
    "INGRESO_FAJA": "Equipaje en la faja de entrega",
}

#: Etiqueta del ``tipo_evento`` para la frase del pasajero: español corriente,
#: nunca el código del catálogo de §2. El título sigue siendo corto y factual;
#: esto es lo que se lee dentro de la frase.
ETIQUETAS_POR_TIPO_EVENTO: Mapping[str, str] = {
    "CHECKIN": "check-in",
    "CLASIFICACION_ORIGEN": "clasificación en origen",
    "CARGA_CONFIRMADA": "carga en el avión",
    "DESCARGA_CONFIRMADA": "descarga",
    "CLASIFICACION_DESTINO": "clasificación en destino",
    "INGRESO_FAJA": "entrega en faja",
}

#: Ciudad del aeropuerto de la lectura: el pasajero reconoce el lugar, no el
#: código. Es solo presentación; el aeropuerto publicado sigue siendo §2.
CIUDADES_POR_AEROPUERTO: Mapping[str, str] = {"SCL": "Santiago", "LIM": "Lima"}

#: Mensaje del segmento ``ESTADO`` con lectura confirmada (§5.2, ejemplo): una
#: sola frase, sin código del equipaje, sin ``nodo_id`` y sin el corte, que ya
#: viaja en ``datos.corte_utc``.
MENSAJE_ULTIMO_ESCANEO = (
    "Última lectura confirmada: {etiqueta} en {zona}, {ciudad}, {fecha} UTC."
)

#: La misma frase cuando la transacción no aportó el catálogo de zonas: nombra
#: la ciudad y el instante, nunca el identificador del nodo.
MENSAJE_ULTIMO_ESCANEO_SIN_ZONA = (
    "Última lectura confirmada: {etiqueta} en {ciudad}, {fecha} UTC."
)

#: ``fuente.referencia`` del escaneo citado: tipo legible y zona, sin códigos.
REFERENCIA_ULTIMO_ESCANEO = "{etiqueta} · {zona}"
REFERENCIA_ULTIMO_ESCANEO_SIN_ZONA = "{etiqueta}"

#: Mensaje del segmento ``ESTADO`` sin lecturas al corte (§6.2). No afirma
#: pérdida: solo informa que todavía no hay registro confirmado.
MENSAJE_ACTUALIZACION_PENDIENTE = (
    "Aún no hay una lectura confirmada de {equipaje_id} al corte de la consulta "
    "({corte} UTC). Vuelve a consultar más tarde."
)

#: Presentación de fechas del mensaje: ``01/07/2026 17:16`` (§5.2, ejemplo).
#: Una sola forma legible para el pasajero; los segundos no aportan nada a la
#: frase y el instante exacto sigue en ``datos`` en ISO-8601 UTC.
FORMATO_FECHA_MENSAJE = "%d/%m/%Y %H:%M"


class ErrorComposicion(ValueError):
    """La entrada no es una proyección ya autorizada y consistente al corte.

    Es un error del llamador, no una petición inválida del pasajero: nunca se
    traduce a ``PETICION_INVALIDA`` ni se publica un estado parcial.
    """


def _instante(texto: object, campo: str) -> datetime:
    """Instante UTC a partir del ISO-8601 con ``Z`` del contrato (§4.2)."""
    if not isinstance(texto, str) or not texto:
        raise ErrorComposicion(f"{campo}: se esperaba un texto ISO-8601 UTC.")
    crudo = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        momento = datetime.fromisoformat(crudo)
    except ValueError:
        raise ErrorComposicion(f"{campo}: {texto!r} no es ISO-8601 UTC.") from None
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ErrorComposicion(f"{campo}: falta la zona horaria; toda fecha viaja en UTC.")
    return momento.astimezone(timezone.utc)


def _presentar(momento: datetime) -> str:
    return momento.strftime(FORMATO_FECHA_MENSAJE)


def _titulo(escaneo: Escaneo) -> str:
    titulo = TITULOS_POR_TIPO_EVENTO.get(escaneo.tipo_evento)
    if titulo is None:
        raise ErrorComposicion(
            f"tipo_evento: {escaneo.tipo_evento!r} no pertenece al catálogo §2; "
            "no se inventa un título."
        )
    return titulo


def _etiqueta(escaneo: Escaneo) -> str:
    """Tipo de evento en español corriente para la frase (§5.2)."""
    etiqueta = ETIQUETAS_POR_TIPO_EVENTO.get(escaneo.tipo_evento)
    if etiqueta is None:
        raise ErrorComposicion(
            f"tipo_evento: {escaneo.tipo_evento!r} no pertenece al catálogo §2; "
            "no se inventa una etiqueta."
        )
    return etiqueta


def _ciudad(escaneo: Escaneo) -> str:
    """Ciudad del aeropuerto de la lectura (§2); el aeropuerto ya está validado."""
    ciudad = CIUDADES_POR_AEROPUERTO.get(escaneo.aeropuerto)
    if ciudad is None:
        raise ErrorComposicion(
            f"aeropuerto: {escaneo.aeropuerto!r} no está en "
            f"{list(CIUDADES_POR_AEROPUERTO)} (§2)."
        )
    return ciudad


def _zona(escaneo: Escaneo, zonas: Mapping[str, str] | None) -> str | None:
    """Nombre de la zona que la transacción aportó para el nodo de la lectura.

    Sin catálogo, o con un nombre vacío, devuelve ``None``: la frase degrada y
    **nunca** cae al identificador del nodo.
    """
    if not zonas:
        return None
    nombre = zonas.get(escaneo.nodo_id)
    if not isinstance(nombre, str):
        return None
    limpio = nombre.strip()
    return limpio or None


def segmento_estado(
    estado: EstadoEquipaje, zonas: Mapping[str, str] | None = None
) -> dict[str, object]:
    """Segmento ``ESTADO`` del estado ya proyectado al corte (§5.2, §6.2).

    Con lectura confirmada cita el último escaneo (``ESCANEO``) con su tipo y su
    zona en lenguaje corriente. ``zonas`` es el catálogo ``nodo_id`` →
    ``nombre_zona`` que la transacción ya leyó; sin él la frase nombra la ciudad
    y el instante, nunca el nodo. Sin lecturas devuelve «Actualización
    pendiente» **sin fuente**: no hay registro que citar y el mensaje no afirma
    pérdida. Una proyección que cite un escaneo posterior al corte, o que traiga
    historial sin último escaneo, falla con :class:`ErrorComposicion` en vez de
    publicarse.
    """
    corte = _instante(estado.corte_utc, "corte_utc")
    escaneo = estado.ultimo_escaneo
    if escaneo is None:
        if estado.historial:
            raise ErrorComposicion(
                "estado: el historial no puede traer escaneos sin ultimo_escaneo."
            )
        return {
            "tipo": "ESTADO",
            "titulo": TITULO_ACTUALIZACION_PENDIENTE,
            "mensaje": MENSAJE_ACTUALIZACION_PENDIENTE.format(
                equipaje_id=estado.equipaje_id, corte=_presentar(corte)
            ),
            "fuente": None,
        }
    fecha = _instante(escaneo.fecha_hora_utc, "fecha_hora_utc")
    if fecha > corte:
        raise ErrorComposicion(
            f"ultimo_escaneo: {escaneo.evento_id!r} es posterior al corte "
            f"{estado.corte_utc!r}; no se cita una lectura futura."
        )
    etiqueta = _etiqueta(escaneo)
    ciudad = _ciudad(escaneo)
    zona = _zona(escaneo, zonas)
    presentada = _presentar(fecha)
    if zona is None:
        mensaje = MENSAJE_ULTIMO_ESCANEO_SIN_ZONA.format(
            etiqueta=etiqueta, ciudad=ciudad, fecha=presentada
        )
        referencia = REFERENCIA_ULTIMO_ESCANEO_SIN_ZONA.format(
            etiqueta=etiqueta.capitalize()
        )
    else:
        mensaje = MENSAJE_ULTIMO_ESCANEO.format(
            etiqueta=etiqueta, zona=zona, ciudad=ciudad, fecha=presentada
        )
        referencia = REFERENCIA_ULTIMO_ESCANEO.format(
            etiqueta=etiqueta.capitalize(), zona=zona
        )
    return {
        "tipo": "ESTADO",
        "titulo": _titulo(escaneo),
        "mensaje": mensaje,
        "fuente": {
            "tipo": "ESCANEO",
            "id": escaneo.evento_id,
            "referencia": referencia,
            "url": None,
        },
    }


def con_zonas(
    datos: Mapping[str, Any],
    estado: EstadoEquipaje,
    zonas: Mapping[str, str],
) -> dict[str, Any]:
    """Fija el segmento ``ESTADO`` con el catálogo de zonas de la transacción.

    La composición es pura y no conoce la base: cuando compone la ruta, el
    segmento ``ESTADO`` sale con la frase degradada. El repositorio, que leyó
    ``seguridad.nombre_zona`` en la misma sentencia que los eventos, entrega
    aquí ese catálogo para que la frase publicada nombre la zona (§5.2). Se
    reemplaza solo el primer segmento de tipo ``ESTADO``; los demás segmentos,
    las otras cuatro claves de ``datos`` y su orden no cambian. Sin segmento
    ``ESTADO`` —una guarda de canal o una aclaración— la respuesta se devuelve
    intacta. ``datos`` no se muta.
    """
    segmentos = datos.get("segmentos")
    if not isinstance(segmentos, (list, tuple)):
        raise ErrorComposicion(
            "datos.segmentos: se esperaba la lista compuesta de §5.2."
        )
    finales = [dict(segmento) for segmento in segmentos]
    for indice, segmento in enumerate(finales):
        if segmento.get("tipo") == "ESTADO":
            finales[indice] = segmento_estado(estado, zonas)
            break
    return {**datos, "segmentos": finales}


def validar_peticion_publica(
    pregunta: str | None,
    *,
    corte_utc: datetime | None = None,
    ahora: datetime | None = None,
) -> str:
    """Valida la petición **pública** de §5.2 y devuelve la pregunta sin bordes.

    Rechaza con :class:`~app.servicios.copiloto.PeticionInvalida` —que el router
    traduce a ``PETICION_INVALIDA`` (400)— la pregunta vacía —también si solo
    trae caracteres invisibles—, la de más de 450 puntos de código tras
    normalizar a NFC, el corte futuro o sin zona UTC, y los **dos o más códigos
    ``BAG-`` distintos** (motivo :data:`MOTIVO_EQUIPAJES_MULTIPLES`), con la
    precedencia de §5.2 sobre la guarda ``ACLARACION`` de §6.2. El detalle
    publica solo campo y motivo, nunca la pregunta ni los códigos.
    """
    texto = validar_peticion(pregunta, corte_utc=corte_utc, ahora=ahora)
    if len(codigos_equipaje(texto)) > 1:
        raise PeticionInvalida("pregunta", MOTIVO_EQUIPAJES_MULTIPLES)
    return texto


def _verificar_vinculo(
    pregunta: str, equipaje_id: str | None, estado: EstadoEquipaje
) -> None:
    """Un equipaje por consulta: nunca se responde con el estado de otro.

    La petición y la pregunta deben coincidir con el equipaje **ya autorizado y
    proyectado**; esta capa no busca un estado alternativo ni sustituye uno por
    otro. La ambigüedad de dos códigos distintos ya se rechazó en la frontera.
    """
    if equipaje_id is not None and equipaje_id != estado.equipaje_id:
        raise ErrorComposicion(
            f"equipaje_id: la petición pide {equipaje_id!r} y el estado "
            f"autorizado es de {estado.equipaje_id!r}."
        )
    codigos = codigos_equipaje(pregunta)
    if codigos and codigos[0] != estado.equipaje_id:
        raise ErrorComposicion(
            f"pregunta: nombra {codigos[0]!r} y el estado autorizado es de "
            f"{estado.equipaje_id!r}."
        )


def _cita(recuperacion: Recuperacion) -> tuple[dict[str, object], bool]:
    """Segmento documental pertinente y si deriva a una persona (§6.2)."""
    if recuperacion.documento.categoria == CATEGORIA_ATENCION:
        return segmento_atencion_humana(recuperacion), True
    return segmento_procedimiento(recuperacion), False


def componer_respuesta_mixta(
    base: BaseConocimiento,
    pregunta: str | None,
    *,
    equipaje_id: str | None = None,
    estado: EstadoEquipaje | None = None,
    modo: str = MODO_ESTRUCTURADO,
    zonas: Mapping[str, str] | None = None,
) -> RespuestaCopiloto:
    """Compone la respuesta mixta del canal de pasajeros (§5.2, §6.2).

    ``estado`` es la proyección **ya autorizada** de ``equipaje_id`` al corte de
    la consulta; si falta, la respuesta es la documental previa y no se inventa
    ningún ``ESTADO``. ``zonas`` es el catálogo ``nodo_id`` → ``nombre_zona``
    que el llamador ya leyó; viaja al segmento ``ESTADO`` y es opcional porque
    esta capa no consulta la base. ``pregunta`` debe cumplir la frontera pública
    de §5.2 (:func:`validar_peticion_publica`); el router valida y traduce
    :class:`~app.servicios.copiloto.PeticionInvalida` a 400. Un ``modo`` fuera
    del catálogo falla con :class:`~app.servicios.copiloto.ErrorModo`.
    """
    if modo not in MODOS:
        raise ErrorModo(f"modo {modo!r} no pertenece al catálogo {list(MODOS)}")
    texto = validar_peticion_publica(pregunta)

    guarda = evaluar_canal(texto)
    if guarda is not None:
        # La negativa segura gana: sin cita y sin segmento de estado.
        return RespuestaCopiloto(
            intencion=guarda.intencion,
            segmentos=(guarda.segmento(),),
            requiere_humano=guarda.requiere_humano,
            modo=modo,
        )

    segmentos: list[dict[str, object]] = []
    if estado is not None:
        _verificar_vinculo(texto, equipaje_id, estado)
        segmentos.append(segmento_estado(estado, zonas))

    recuperacion = recuperar(base, texto)
    requiere_humano = False
    if recuperacion is not None:
        segmento, requiere_humano = _cita(recuperacion)
        segmentos.append(segmento)

    if not segmentos:
        # Sin cita defendible no se cita: se pide detalle (§6.2, umbral y margen).
        return RespuestaCopiloto(
            intencion="ACLARACION",
            segmentos=(
                {
                    "tipo": "ACLARACION",
                    "titulo": SIN_CITA_TITULO,
                    "mensaje": SIN_CITA_MENSAJE,
                    "fuente": None,
                },
            ),
            requiere_humano=False,
            modo=modo,
        )

    if estado is not None and recuperacion is not None:
        intencion = "MIXTA"
    elif estado is not None:
        intencion = "ESTADO"
    else:
        intencion = "PROCEDIMIENTO"
    return RespuestaCopiloto(
        intencion=intencion,
        segmentos=tuple(segmentos),
        requiere_humano=requiere_humano,
        modo=modo,
    )


__all__ = [
    "CIUDADES_POR_AEROPUERTO",
    "ErrorComposicion",
    "ETIQUETAS_POR_TIPO_EVENTO",
    "FORMATO_FECHA_MENSAJE",
    "MENSAJE_ACTUALIZACION_PENDIENTE",
    "MENSAJE_ULTIMO_ESCANEO",
    "MENSAJE_ULTIMO_ESCANEO_SIN_ZONA",
    "MOTIVO_EQUIPAJES_MULTIPLES",
    "REFERENCIA_ULTIMO_ESCANEO",
    "REFERENCIA_ULTIMO_ESCANEO_SIN_ZONA",
    "TITULOS_POR_TIPO_EVENTO",
    "TITULO_ACTUALIZACION_PENDIENTE",
    "componer_respuesta_mixta",
    "con_zonas",
    "segmento_estado",
    "validar_peticion_publica",
]
