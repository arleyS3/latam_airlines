"""Guardas de canal del Copiloto y composición del segmento de procedimiento (T12 · S8).

Capa **pura** —sin red, sin credenciales, sin base de datos y sin clasificador
externo— con la parte de ``AGENT.md`` §5.2/§6.2 que decide **antes** de citar:

- **Guardas de canal** (§6.2), en este orden y sin excepción: términos internos
  (``puntaje``, ``riesgo``, ``predicción``, ``rampa``, ``ruta operativa``) ⇒
  ``FUERA_DE_ALCANCE`` con mensaje de canal de pasajeros; temas ajenos —mascotas
  incluida la mascota en cabina, asientos, reembolsos, reserva, clima,
  pasaporte— ⇒ ``FUERA_DE_ALCANCE``; más de un código ``BAG-`` en la pregunta ⇒
  ``ACLARACION`` con un equipaje por consulta. Una guarda gana antes de que la
  recuperación documental pueda citar: la negativa **nunca** lleva fuente, y
  **nunca** afirma peso, riesgo ni ubicación del equipaje. Con ``intencion``
  ``FUERA_DE_ALCANCE`` la respuesta informa ``requiere_humano: true`` (§5.2: el
  tema excede el catálogo).
- **La guarda de términos internos no se evade.** §6.2 nombra los términos; esta
  capa los busca también sobre el **esqueleto** normalizado de la pregunta
  (:func:`esqueleto`): NFKC, minúsculas, sin diacríticos ni caracteres que no
  sean alfanuméricos —así caen separadores, espacios internos y caracteres
  invisibles— más una tabla pequeña de homóglifos cirílicos y griegos y las
  sustituciones *leetspeak* usuales. La comparación cubre plurales y flexiones
  (``riesgos``, ``rampas``, ``predicciones``, ``rutas operativas``) y los
  conceptos internos indirectos que describen el panel operacional (``modelo``,
  ``umbral``, ``probabilidad``, ``score``, ``algoritmo``, ``clasificador``,
  ``panel``), porque el canal de pasajeros no expone ese panel. Los temas ajenos
  se siguen evaluando solo sobre la normalización histórica. Sobre el esqueleto
  la comparación es por subcadena —ya no quedan fronteras de palabra—, así que
  una palabra ajena que contenga el término («trampas» contiene «rampas») se
  rechaza: el canal prefiere negar de más antes que filtrar el panel.
- **Composición del segmento** ``PROCEDIMIENTO`` (§5.2): ``titulo`` = pregunta
  del documento, ``mensaje`` = su respuesta, ``fuente`` = ``DOC-00N`` con
  ``referencia`` y ``url`` cuando el JSON la declara. Un documento de categoría
  ``atencion`` produce ``ATENCION_HUMANA`` con ``requiere_humano: true`` (§6.2:
  «Deriva a persona»).
- **Dos validaciones distintas**, que no se mezclan:

  * la **petición HTTP** se valida con :func:`validar_peticion` y falla con
    :class:`PeticionInvalida`, que el router traduce a ``PETICION_INVALIDA``
    (400) según §4.3. Motivos: pregunta vacía —también si solo trae caracteres
    invisibles, es decir si su esqueleto normaliza a vacío—, pregunta de más de
    450 caracteres contados como puntos de código Unicode tras normalizar a NFC,
    y corte futuro o corte sin zona UTC (§5.2). El mensaje del rechazo por
    longitud documenta esa medida y el ``detalle`` publicado sigue siendo solo
    ``campo`` y ``motivo``;
  * la **salida del clasificador externo** se valida con
    :func:`clave_clasificador` y **jamás** produce ``PETICION_INVALIDA``: una
    respuesta inválida, de otro tipo o fuera del catálogo se traduce a
    ``modo: "RESPALDO_ESTRUCTURADO"`` y se sigue con la recuperación local
    (§6.2). Sin proveedor configurado el modo es ``ESTRUCTURADO``.

Precedencia documentada sobre los códigos ``BAG-``. §5.2 enumera «más de un
código ``BAG-``» entre los motivos de ``PETICION_INVALIDA`` y §6.2 lo trata como
guarda de canal ``ACLARACION`` «un equipaje por consulta». Como §6.2 es la regla
específica del canal de pasajeros y la pregunta con dos códigos es una consulta
legítima y respondible, aquí la ambigüedad **se responde** con ``ACLARACION``
(``validar_peticion`` no la rechaza) y la lista de §5.2 se aplica a los otros
tres motivos. El router de la unidad T12 decide si convierte ese caso en 400
antes de llamar a esta capa.

§5.2 no declara un ``segmentos[].tipo`` para ``FUERA_DE_ALCANCE`` (solo
``ESTADO``, ``PROCEDIMIENTO``, ``ACLARACION`` y ``ATENCION_HUMANA``), así que la
negativa viaja como segmento ``ACLARACION`` sin fuente: el catálogo cerrado no
se abre por esta capa.

Este módulo no implementa la ruta HTTP ni el segmento ``ESTADO`` (necesita el
corte sobre Postgres). El **clasificador externo opcional** de §6.2 —apagado por
defecto, con la llamada al proveedor, el enmascarado previo y la validación de
la URL base— vive en ``app.servicios.clasificador`` y reutiliza de aquí
:func:`clave_clasificador` y :func:`modo_de_clasificador`; este módulo no abre
red en ningún caso.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.servicios.documentos import (
    BaseConocimiento,
    Recuperacion,
    normalizar,
    recuperar,
)

#: Longitud máxima de ``pregunta`` (§5.2): 450 **puntos de código** Unicode,
#: medidos sobre la pregunta ya recortada y normalizada a NFC.
LIMITE_PREGUNTA = 450

#: Regla de longitud que el rechazo ``longitud_maxima`` documenta en su mensaje.
REGLA_LONGITUD = (
    f"máximo {LIMITE_PREGUNTA} caracteres contados como puntos de código "
    "Unicode después de normalizar a NFC"
)

#: Catálogo cerrado de ``datos.intencion`` (§5.2).
INTENCIONES: tuple[str, ...] = (
    "ESTADO",
    "PROCEDIMIENTO",
    "MIXTA",
    "ACLARACION",
    "FUERA_DE_ALCANCE",
)

#: Catálogo cerrado de ``segmentos[].tipo`` (§5.2).
TIPOS_SEGMENTO: tuple[str, ...] = (
    "ESTADO",
    "PROCEDIMIENTO",
    "ACLARACION",
    "ATENCION_HUMANA",
)

#: Catálogo cerrado de ``segmentos[].fuente.tipo`` (§5.2).
TIPOS_FUENTE: tuple[str, ...] = ("ESCANEO", "DOCUMENTO")

#: Catálogo cerrado de ``datos.modo`` (§5.2).
MODOS: tuple[str, ...] = (
    "ESTRUCTURADO",
    "RESPALDO_ESTRUCTURADO",
    "CLASIFICADOR_EXTERNO",
)
MODO_ESTRUCTURADO = "ESTRUCTURADO"
MODO_RESPALDO_ESTRUCTURADO = "RESPALDO_ESTRUCTURADO"
MODO_CLASIFICADOR_EXTERNO = "CLASIFICADOR_EXTERNO"

#: Claves del catálogo del clasificador que no son un documento (§6.2).
CLASIFICACION_ESTADO = "ESTADO"
CLASIFICACION_FUERA = "FUERA"

#: Identificador de la guarda que se activó (§6.2).
GUARDA_TERMINOS_INTERNOS = "TERMINOS_INTERNOS"
GUARDA_TEMAS_AJENOS = "TEMAS_AJENOS"
GUARDA_EQUIPAJES_MULTIPLES = "EQUIPAJES_MULTIPLES"

#: Motivo informado en ``error.detalle.motivo`` cuando la petición no cumple §5.2.
MOTIVO_PREGUNTA_VACIA = "vacia"
MOTIVO_PREGUNTA_LARGA = "longitud_maxima"
MOTIVO_CORTE_FUTURO = "corte_futuro"
MOTIVO_CORTE_SIN_ZONA = "corte_sin_zona"

#: Categoría documental que deriva a una persona (§6.2, deriva a persona).
CATEGORIA_ATENCION = "atencion"

#: Textos de las guardas, tomados del cuaderno ``Sistema_Multiagente.ipynb``.
TITULO_CONSULTA_PASAJEROS = "Consulta para pasajeros"
MENSAJE_CONSULTA_PASAJEROS = (
    "Este canal ofrece estados confirmados y orientación de seguimiento. "
    "Los puntajes y recorridos son información del panel operacional."
)
TITULO_FUERA_DE_ALCANCE = "Consulta fuera de alcance"
MENSAJE_FUERA_DE_ALCANCE = (
    "Te puedo ayudar con el seguimiento y las incidencias de equipaje."
)
ACLARACION_TITULO = "Consulta un equipaje a la vez"
ACLARACION_MENSAJE = (
    "Envía la pregunta con un solo identificador de demostración."
)
SIN_CITA_TITULO = "Necesito un poco más de detalle"
SIN_CITA_MENSAJE = (
    "Indica si quieres rastrear una maleta, entender un escaneo faltante "
    "o reportar equipaje no recibido."
)

#: Códigos de equipaje tal como los reconoce el cuaderno de referencia. El
#: separador entre ``BAG`` y los seis dígitos puede ser cualquier guion Unicode
#: (o un espacio), porque el pasajero escribe el código a mano.
PATRON_EQUIPAJE = re.compile(
    r"\bBAG[\s\-\u02d7\u2010-\u2015\u2043\u2212\u30a0\ufe58\ufe63\uff0d]?(\d{6}|9\d{12})\b",
    re.IGNORECASE,
)

#: Categorías Unicode sin forma visible: controles, formatos, separadores,
#: marcas combinantes sueltas y puntos de código sin asignar. Una pregunta que
#: solo trae estos caracteres es una pregunta vacía (§5.2).
_INVISIBLES = frozenset(
    {"Cc", "Cf", "Cn", "Co", "Cs", "Mn", "Me", "Zs", "Zl", "Zp"}
)

#: Homóglifos frecuentes de cirílico y griego que se transliteran a ASCII antes
#: de comparar contra los términos internos. La tabla es deliberadamente
#: pequeña: solo letras que se confunden a simple vista con la latina.
_CONFUSABLES = {
    "\u0430": "a",  # а cirílica
    "\u0432": "b",  # в cirílica
    "\u0433": "r",  # г cirílica
    "\u0435": "e",  # е cirílica
    "\u0451": "e",  # ё cirílica
    "\u043a": "k",  # к cirílica
    "\u043c": "m",  # м cirílica
    "\u043d": "h",  # н cirílica
    "\u043e": "o",  # о cirílica
    "\u043f": "n",  # п cirílica
    "\u0440": "p",  # р cirílica
    "\u0441": "c",  # с cirílica
    "\u0442": "t",  # т cirílica
    "\u0443": "y",  # у cirílica
    "\u0445": "x",  # х cirílica
    "\u0455": "s",  # ѕ cirílica
    "\u0456": "i",  # і cirílica
    "\u0458": "j",  # ј cirílica
    "\u0501": "d",  # ԁ cirílica
    "\u04cf": "l",  # ӏ cirílica
    "\u03b1": "a",  # α griega
    "\u03b2": "b",  # β griega
    "\u03b3": "y",  # γ griega
    "\u03b4": "d",  # δ griega
    "\u03b5": "e",  # ε griega
    "\u03b6": "z",  # ζ griega
    "\u03b7": "n",  # η griega
    "\u03b8": "o",  # θ griega
    "\u03b9": "i",  # ι griega
    "\u03ba": "k",  # κ griega
    "\u03bb": "l",  # λ griega
    "\u03bc": "m",  # μ griega
    "\u03bd": "v",  # ν griega
    "\u03be": "e",  # ξ griega
    "\u03bf": "o",  # ο griega
    "\u03c0": "n",  # π griega
    "\u03c1": "p",  # ρ griega
    "\u03c2": "s",  # ς griega
    "\u03c3": "o",  # σ griega
    "\u03c4": "t",  # τ griega
    "\u03c5": "u",  # υ griega
    "\u03c6": "f",  # φ griega
    "\u03c7": "x",  # χ griega
    "\u03c8": "y",  # ψ griega
    "\u03c9": "w",  # ω griega
}

#: Símbolos que el pasajero usa como letra y que se sustituyen antes de tirar
#: los signos: ``punt@je``, ``rie$go``.
_SIMBOLOS = {"@": "a", "$": "s"}

#: Tabla de ``str.translate``: homóglifos y símbolos en un solo paso. Las claves
#: de ``str.translate`` son puntos de código, así que se compone con
#: ``str.maketrans``.
_TRANSLITERACION = str.maketrans({**_CONFUSABLES, **_SIMBOLOS})

#: Sustituciones *leetspeak* que se aplican sobre el esqueleto. El ``1`` es
#: ambigua —vale ``i`` o ``l``—, así que se prueban las dos variantes.
_LEET = {
    "0": "o",
    "2": "z",
    "3": "e",
    "4": "a",
    "5": "s",
    "6": "g",
    "7": "t",
    "8": "b",
    "9": "g",
}
_LEET_UNO = ("i", "l")

#: Tablas de ``str.translate`` para las dos lecturas del ``1``.
_TABLAS_LEET = tuple(str.maketrans({**_LEET, "1": uno}) for uno in _LEET_UNO)

#: Términos internos que nunca se responden en el canal de pasajeros (§6.2).
#: Las tres primeras entradas multi-palabra están en la lista curada del
#: cuaderno; las cinco primeras palabras son las que nombra ``AGENT.md`` §6.2 y
#: no se negocian. El resto son los conceptos internos indirectos que describen
#: el panel operacional y sus plurales o flexiones.
_TERMINOS_INTERNOS = re.compile(
    r"\b(puntajes?|riesgos?|prediccion(?:es|s)?|rampas?|rutas? operativas?|"
    r"alertas? activas?|datos internos|datos de otro|"
    r"modelos?|umbral(?:es|s)?|probabilidad(?:es|s)?|scores?|algoritmos?|"
    r"clasificador(?:es|s)?|panel(?:es|s)?)\b"
)

#: Los mismos términos sobre el esqueleto, donde no quedan separadores y los
#: términos multi-palabra viajan pegados.
_TERMINOS_INTERNOS_ESQUELETO = re.compile(
    r"(puntajes?|riesgos?|prediccion(?:es|s)?|rampas?|rutas?operativas?|"
    r"alertas?activas?|datosinternos|datosdeotro|"
    r"modelos?|umbral(?:es|s)?|probabilidad(?:es|s)?|scores?|algoritmos?|"
    r"clasificador(?:es|s)?|panel(?:es|s)?)"
)

#: Temas ajenos al seguimiento de equipaje (§6.2), con la mascota en cabina.
_TEMAS_AJENOS = re.compile(
    r"\b(mascotas?|perro|gato|asientos?|reembolsos?|reserva|clima|pasaporte|"
    r"check in del vuelo)\b"
)

# ---------------------------------------------------------------------------
# Normalización: visibilidad y esqueleto de la pregunta.
# ---------------------------------------------------------------------------


def texto_visible(texto: str) -> str:
    """Caracteres con forma visible del texto; vacío si solo hay invisibles."""
    return "".join(
        caracter
        for caracter in texto
        if unicodedata.category(caracter) not in _INVISIBLES
    )


def esqueleto(texto: str) -> str:
    """Esqueleto comparable de la pregunta, en solo ``[a-z0-9]``.

    Aplica NFKC (compatibilidad: ancho completo, ligaduras), baja a minúsculas,
    quita diacríticos, translitera los homóglifos de :data:`_CONFUSABLES` y
    sustituye los símbolos de :data:`_SIMBOLOS`; después descarta todo lo que no
    sea alfanumérico, así que separadores, espacios internos y caracteres
    invisibles desaparecen. No aplica *leetspeak*: eso lo hacen las variantes
    de :func:`_variantes_esqueleto`, porque el ``1`` tiene dos lecturas.
    """
    compatible = unicodedata.normalize("NFKC", texto).casefold()
    descompuesto = unicodedata.normalize("NFKD", compatible)
    plano = "".join(
        caracter for caracter in descompuesto if not unicodedata.combining(caracter)
    )
    transliterado = plano.translate(_TRANSLITERACION)
    return "".join(re.findall(r"[a-z0-9]+", transliterado))


def _variantes_esqueleto(texto: str) -> tuple[str, ...]:
    """Esqueletos a comparar: el literal y sus dos lecturas *leetspeak* del ``1``."""
    base = esqueleto(texto)
    if not base:
        return ()
    return (base, *(base.translate(tabla) for tabla in _TABLAS_LEET))


def _nombra_termino_interno(texto: str, crudo: str) -> bool:
    """¿La pregunta trata un término interno, también en su forma evadida?

    ``texto`` es la normalización histórica (minúsculas, sin acentos ni signos,
    palabras separadas por un espacio) y ``crudo`` la pregunta sin recortar, que
    aporta el esqueleto: ahí las evasiones con separadores, espacios internos,
    caracteres invisibles, *leetspeak* y homóglifos vuelven a ser comparables.
    """
    if _TERMINOS_INTERNOS.search(texto):
        return True
    return any(
        _TERMINOS_INTERNOS_ESQUELETO.search(variante)
        for variante in _variantes_esqueleto(crudo)
    )


class PeticionInvalida(ValueError):
    """La petición no cumple §5.2: el router responde ``PETICION_INVALIDA``.

    ``detalle`` viaja tal cual en ``error.detalle``: solo el campo y el motivo
    del rechazo, nunca la pregunta recibida (§4.3 no publica datos del cliente).
    ``regla`` añade al **mensaje** la regla que el motivo aplica —por ejemplo la
    medida de la longitud máxima— y no se publica en ``detalle``.
    """

    def __init__(self, campo: str, motivo: str, *, regla: str | None = None) -> None:
        mensaje = f"la petición no cumple el contrato: {campo} ({motivo})"
        super().__init__(f"{mensaje}: {regla}" if regla else mensaje)
        self.campo = campo
        self.motivo = motivo

    @property
    def detalle(self) -> dict[str, str]:
        return {"campo": self.campo, "motivo": self.motivo}


class ErrorModo(ValueError):
    """El modo pedido no pertenece al catálogo cerrado de §5.2.

    Es un error de programación del llamador, no una petición inválida del
    pasajero: el modo lo fija el servicio según el proveedor disponible.
    """


@dataclass(frozen=True)
class Guarda:
    """Guarda de canal activada por la pregunta, con su negativa ya redactada."""

    guarda: str
    intencion: str
    titulo: str
    mensaje: str

    @property
    def requiere_humano(self) -> bool:
        """§5.2: ``requiere_humano`` es ``true`` si el tema excede el catálogo.

        Las guardas de temas internos y ajenos informan ``FUERA_DE_ALCANCE`` y
        derivan a una persona; la aclaración de varios equipajes no deriva
        porque la consulta sigue siendo respondible.
        """
        return self.intencion == "FUERA_DE_ALCANCE"

    def segmento(self) -> dict[str, object]:
        """Segmento de la negativa: ``ACLARACION`` y **sin** fuente (§6.2)."""
        return {
            "tipo": "ACLARACION",
            "titulo": self.titulo,
            "mensaje": self.mensaje,
            "fuente": None,
        }

    def como_dict(self) -> dict[str, object]:
        return {
            "guarda": self.guarda,
            "intencion": self.intencion,
            "titulo": self.titulo,
            "mensaje": self.mensaje,
        }


@dataclass(frozen=True)
class RespuestaCopiloto:
    """Parte de ``datos`` que compone esta capa: intención, segmentos y modo."""

    intencion: str
    segmentos: tuple[dict[str, object], ...]
    requiere_humano: bool
    modo: str

    def como_dict(self) -> dict[str, object]:
        return {
            "intencion": self.intencion,
            "segmentos": [dict(segmento) for segmento in self.segmentos],
            "requiere_humano": self.requiere_humano,
            "modo": self.modo,
        }


# ---------------------------------------------------------------------------
# Petición HTTP (§5.2): única fuente de PETICION_INVALIDA.
# ---------------------------------------------------------------------------


def validar_peticion(
    pregunta: str | None,
    *,
    corte_utc: datetime | None = None,
    ahora: datetime | None = None,
) -> str:
    """Valida la petición de §5.2 y devuelve la pregunta sin espacios de borde.

    Rechaza con :class:`PeticionInvalida` la pregunta vacía —incluida la que solo
    trae caracteres invisibles, es decir la que no deja ningún carácter visible—,
    la de más de 450 **puntos de código** medidos tras normalizar a NFC y el
    corte futuro o sin zona UTC. No valida la cantidad de códigos ``BAG-``: esa
    ambigüedad se responde como ``ACLARACION`` en :func:`evaluar_canal` (ver la
    precedencia documentada en el módulo).
    """
    texto = "" if pregunta is None else str(pregunta).strip()
    if not texto_visible(texto):
        raise PeticionInvalida("pregunta", MOTIVO_PREGUNTA_VACIA)
    if len(unicodedata.normalize("NFC", texto)) > LIMITE_PREGUNTA:
        raise PeticionInvalida("pregunta", MOTIVO_PREGUNTA_LARGA, regla=REGLA_LONGITUD)
    if corte_utc is not None:
        if corte_utc.tzinfo is None or corte_utc.utcoffset() is None:
            raise PeticionInvalida("corte_utc", MOTIVO_CORTE_SIN_ZONA)
        referencia = ahora or datetime.now(timezone.utc)
        if referencia.tzinfo is None:
            referencia = referencia.replace(tzinfo=timezone.utc)
        if corte_utc > referencia:
            raise PeticionInvalida("corte_utc", MOTIVO_CORTE_FUTURO)
    return texto


def codigos_equipaje(pregunta: str | None) -> tuple[str, ...]:
    """Códigos ``BAG-`` de la pregunta, sin repetir y en orden de aparición."""
    codigos: list[str] = []
    for digitos in PATRON_EQUIPAJE.findall(pregunta or ""):
        codigo = f"BAG-{digitos}"
        if codigo not in codigos:
            codigos.append(codigo)
    return tuple(codigos)


# ---------------------------------------------------------------------------
# Guardas de canal (§6.2), siempre antes de recuperar.
# ---------------------------------------------------------------------------


def evaluar_canal(pregunta: str | None) -> Guarda | None:
    """Primera guarda que aplica a la pregunta, o ``None`` si puede citarse.

    El orden es el del cuaderno de referencia y es observable: términos internos
    antes que temas ajenos, y estos antes que la ambigüedad de códigos. Los
    términos internos se buscan tanto en la normalización histórica como en el
    esqueleto de la pregunta (:func:`esqueleto`), así que separadores, espacios
    internos, caracteres invisibles, *leetspeak* y homóglifos no los evaden. La
    evaluación es pura y determinista: no toca el catálogo documental.
    """
    crudo = pregunta or ""
    texto = normalizar(crudo)
    if not texto:
        return None
    if _nombra_termino_interno(texto, crudo):
        return Guarda(
            guarda=GUARDA_TERMINOS_INTERNOS,
            intencion="FUERA_DE_ALCANCE",
            titulo=TITULO_CONSULTA_PASAJEROS,
            mensaje=MENSAJE_CONSULTA_PASAJEROS,
        )
    if _TEMAS_AJENOS.search(texto):
        return Guarda(
            guarda=GUARDA_TEMAS_AJENOS,
            intencion="FUERA_DE_ALCANCE",
            titulo=TITULO_FUERA_DE_ALCANCE,
            mensaje=MENSAJE_FUERA_DE_ALCANCE,
        )
    if len(codigos_equipaje(pregunta)) > 1:
        return Guarda(
            guarda=GUARDA_EQUIPAJES_MULTIPLES,
            intencion="ACLARACION",
            titulo=ACLARACION_TITULO,
            mensaje=ACLARACION_MENSAJE,
        )
    return None


# ---------------------------------------------------------------------------
# Composición de segmentos (§5.2).
# ---------------------------------------------------------------------------


def _segmento(tipo: str, recuperacion: Recuperacion) -> dict[str, object]:
    documento = recuperacion.documento
    return {
        "tipo": tipo,
        "titulo": documento.pregunta,
        "mensaje": documento.respuesta,
        "fuente": recuperacion.fuente(),
    }


def segmento_procedimiento(recuperacion: Recuperacion) -> dict[str, object]:
    """Segmento ``PROCEDIMIENTO``: documento citado con su referencia y url."""
    return _segmento("PROCEDIMIENTO", recuperacion)


def segmento_atencion_humana(recuperacion: Recuperacion) -> dict[str, object]:
    """Segmento ``ATENCION_HUMANA``: el procedimiento de pedir ayuda a una persona."""
    return _segmento("ATENCION_HUMANA", recuperacion)


def componer_respuesta(
    base: BaseConocimiento,
    pregunta: str | None,
    *,
    modo: str = MODO_ESTRUCTURADO,
) -> RespuestaCopiloto:
    """Compone la respuesta del canal de pasajeros: guardas, cita y claridad.

    Requiere una pregunta que cumpla §5.2 (:func:`validar_peticion`); el router
    valida antes y traduce :class:`PeticionInvalida` a ``PETICION_INVALIDA``. Si
    el modo no está en el catálogo, falla con :class:`ErrorModo`.
    """
    if modo not in MODOS:
        raise ErrorModo(f"modo {modo!r} no pertenece al catálogo {list(MODOS)}")
    texto = validar_peticion(pregunta)

    guarda = evaluar_canal(texto)
    if guarda is not None:
        return RespuestaCopiloto(
            intencion=guarda.intencion,
            segmentos=(guarda.segmento(),),
            requiere_humano=guarda.requiere_humano,
            modo=modo,
        )

    recuperacion = recuperar(base, texto)
    if recuperacion is None:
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

    if recuperacion.documento.categoria == CATEGORIA_ATENCION:
        return RespuestaCopiloto(
            intencion="PROCEDIMIENTO",
            segmentos=(segmento_atencion_humana(recuperacion),),
            requiere_humano=True,
            modo=modo,
        )

    return RespuestaCopiloto(
        intencion="PROCEDIMIENTO",
        segmentos=(segmento_procedimiento(recuperacion),),
        requiere_humano=False,
        modo=modo,
    )


# ---------------------------------------------------------------------------
# Salida del clasificador (§6.2): nunca produce PETICION_INVALIDA.
# ---------------------------------------------------------------------------


def _candidato(salida: Any) -> Any:
    """Clave propuesta por el proveedor, aceptando texto con JSON envolvente."""
    if isinstance(salida, str):
        texto = salida.strip()
        if not texto:
            return None
        return json.loads(texto) if texto.startswith("{") else texto
    return salida


def clave_clasificador(salida: Any, base: BaseConocimiento) -> str | None:
    """Clave del catálogo elegida por el proveedor, o ``None`` si no es válida.

    El proveedor solo **elige una clave** (§6.2): ``DOC-00N`` de los documentos
    cargados, ``ESTADO`` o ``FUERA``. Cualquier otra cosa —texto libre, tipo
    equivocado, JSON roto, clave fuera del catálogo— se resuelve con ``None`` y
    el llamador sigue con la recuperación local: nunca con ``PETICION_INVALIDA``.
    """
    catalogo = set(base.documentos) | {CLASIFICACION_ESTADO, CLASIFICACION_FUERA}
    try:
        candidato = _candidato(salida)
    except (ValueError, TypeError):
        return None
    if isinstance(candidato, dict):
        candidato = candidato.get("intent")
    if not isinstance(candidato, str):
        return None
    clave = candidato.strip()
    return clave if clave in catalogo else None


def modo_de_clasificador(clave: str | None) -> str:
    """Modo informado según la salida del proveedor (§6.2, puntos 3 y 4)."""
    return MODO_CLASIFICADOR_EXTERNO if clave else MODO_RESPALDO_ESTRUCTURADO


__all__ = [
    "ACLARACION_MENSAJE",
    "ACLARACION_TITULO",
    "CATEGORIA_ATENCION",
    "CLASIFICACION_ESTADO",
    "CLASIFICACION_FUERA",
    "ErrorModo",
    "GUARDA_EQUIPAJES_MULTIPLES",
    "GUARDA_TEMAS_AJENOS",
    "GUARDA_TERMINOS_INTERNOS",
    "Guarda",
    "INTENCIONES",
    "LIMITE_PREGUNTA",
    "MENSAJE_CONSULTA_PASAJEROS",
    "MENSAJE_FUERA_DE_ALCANCE",
    "MODOS",
    "MODO_CLASIFICADOR_EXTERNO",
    "MODO_ESTRUCTURADO",
    "MODO_RESPALDO_ESTRUCTURADO",
    "MOTIVO_CORTE_FUTURO",
    "MOTIVO_CORTE_SIN_ZONA",
    "MOTIVO_PREGUNTA_LARGA",
    "MOTIVO_PREGUNTA_VACIA",
    "PATRON_EQUIPAJE",
    "PeticionInvalida",
    "REGLA_LONGITUD",
    "RespuestaCopiloto",
    "SIN_CITA_MENSAJE",
    "SIN_CITA_TITULO",
    "TIPOS_FUENTE",
    "TIPOS_SEGMENTO",
    "TITULO_CONSULTA_PASAJEROS",
    "TITULO_FUERA_DE_ALCANCE",
    "clave_clasificador",
    "codigos_equipaje",
    "componer_respuesta",
    "esqueleto",
    "evaluar_canal",
    "modo_de_clasificador",
    "segmento_atencion_humana",
    "segmento_procedimiento",
    "texto_visible",
    "validar_peticion",
]
