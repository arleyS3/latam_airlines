"""Recuperación documental del Copiloto de Equipaje (T12 · S8 · ``AGENT.md`` §6.2).

Implementa **solo** la recuperación de conocimiento local: sin clasificador
externo, sin credenciales, sin red y con la biblioteca estándar para la
normalización y el índice TF-IDF. El corpus vive en Postgres
(``public.documento_conocimiento``, ``017_documento_conocimiento.sql``) y se lee
con una única función acotada, ``public.documentos_conocimiento()``; ``psycopg``
se importa en el primer uso y solo por ese camino (§3, §8: la conexión es la del
servicio, ``DATABASE_URL``, nunca ``service_role``).

Reglas del contrato que este módulo hace cumplir:

- **Fuente de la petición: la tabla.** ``cargar_base_conocimiento()`` no toma
  ruta: lee el almacén cuando el proceso tiene ``DATABASE_URL`` y, solo si no lo
  tiene, el archivo versionado por omisión. La caída al archivo es **explícita y
  estrecha**: existe para los entornos sin base —pruebas unitarias, la capa pura
  de ``api/evaluacion/evaluar.py`` y la validación offline del JSON—, se declara
  en :attr:`BaseConocimiento.origen` y **no** ocurre cuando hay un DSN
  configurado: en ese caso una tabla vacía o inalcanzable es un fallo de
  despliegue y se informa como tal, nunca se tapa leyendo el archivo. Forzar el
  archivo con una ruta concreta es cosa de
  :func:`cargar_base_conocimiento_archivo`, que siempre honra la ruta que
  recibe.
- **El archivo sigue siendo el dato versionado del lote.** Lo carga
  ``api/datos/cargar_documentos.py`` de forma idempotente; para validarlo sin
  base, :func:`cargar_base_conocimiento_archivo` conserva el camino de archivo.
- **Corpus por documento** (``AGENT.md`` §6.2): ``pregunta`` +
  ``preguntas_alternativas`` + alias curados del documento. Los alias curados
  reproducen la tabla del cuaderno ``LATAM_Equipaje_Sistema_Multiagente.ipynb``
  (referencia metodológica, solo lectura) y un documento puede declarar su
  propio campo opcional ``alias`` en el JSON para reemplazarlos; así se aceptan
  documentos nuevos sin cambiar código. La tabla guarda los alias **efectivos**,
  así que el índice se construye igual por los dos caminos.
- **Vectorizador** ``char_wb`` con ``ngram_range=(3, 5)`` sobre el texto
  normalizado sin acentos ni signos (``normalizar``). La tokenización replica
  el comportamiento de ``sklearn.feature_extraction.text`` para que los
  puntajes sean comparables con la referencia del cuaderno.
- **TF-IDF** con ponderación ``tf * idf``, ``smooth_idf`` (``idf = ln((1 + n) /
  (1 + df)) + 1``) y normalización L2, igual que
  ``TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))`` con sus valores
  por defecto. La similitud de la consulta contra un documento es el máximo
  coseno contra sus frases del corpus.
- **Umbral y margen**: hay cita solo si la mejor similitud es ``>= 0.24`` **y**
  supera a la del segundo documento por ``>= 0.06``. En cualquier otro caso
  ``recuperar`` devuelve ``None``: la ambigüedad nunca se resuelve adivinando.
- **Salida**: ``DOC-00N`` con ``referencia`` y ``url`` (esta última solo cuando
  el JSON declara ``fuente_url``), tal como la consume el segmento
  ``PROCEDIMIENTO`` del sobre (``AGENT.md`` §5.2). ``referencia`` se deriva de
  ``tipo``, ``version`` y ``categoria``, y no se guarda en la tabla: una sola
  fuente para la cadena citada.
- **Validación**: IDs únicos con formato ``DOC-\\d{3}``, presencia de
  ``DOC-001``…``DOC-005`` y documentos extra válidos (v1.1 trae 8). Se aplica
  **igual** a lo que llega del almacén y a lo que llega del archivo: el lector
  no confía en la tabla más de lo que confiaba en el JSON.

Un catálogo inválido falla con :class:`ErrorBaseConocimiento`; nunca se ignora
en silencio una fila ni un campo malformado.
"""

from __future__ import annotations

import json
import math
import os
import re
import unicodedata
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterator, Mapping, Sequence

ANALIZADOR = "char_wb"
NGRAMA_MIN = 3
NGRAMA_MAX = 5
UMBRAL_SIMILITUD = 0.24
MARGEN_MINIMO = 0.06

NOMBRE_ARCHIVO = "base_conocimiento.json"
#: Catálogo versionado que usa el lector cuando el proceso no tiene almacén.
#:
#: Se resuelve aquí, no en el router: la ruta es del lector. En la imagen del
#: servicio coincide con ``/app/datasets/agentes/base_conocimiento.json``
#: (``api/datos/DESPLIEGUE.md`` §3).
RUTA_CATALOGO_POR_OMISION = (
    Path(__file__).resolve().parents[3] / "datasets" / "agentes" / NOMBRE_ARCHIVO
)
#: Tabla y función del catálogo en Postgres (``017_documento_conocimiento.sql``).
TABLA_CATALOGO = "public.documento_conocimiento"
SQL_CATALOGO = "select public.documentos_conocimiento()"
#: Origen de la base cargada: la tabla del almacén o el archivo del repositorio.
ORIGEN_ALMACEN = "almacen"
ORIGEN_ARCHIVO = "archivo"
IDS_REQUERIDOS: tuple[str, ...] = (
    "DOC-001",
    "DOC-002",
    "DOC-003",
    "DOC-004",
    "DOC-005",
)
PATRON_ID = re.compile(r"DOC-\d{3}")

# Alias curados del cuaderno ``LATAM_Equipaje_Sistema_Multiagente.ipynb``
# (``AGENT.md`` §6.2: «alias curados por documento»). Un documento puede
# declarar ``alias`` en el JSON y reemplazar esta tabla sin tocar el código.
ALIAS_CURADOS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "DOC-001": (
            "cómo consulto el seguimiento",
            "dónde está mi maleta",
            "rastrear equipaje",
            "cómo reviso el estado de mi equipaje",
        ),
        "DOC-002": (
            "no se actualiza mi maleta",
            "no hay escaneo",
            "no veo ningún movimiento",
            "hace rato no cambia el estado",
            "qué significa lectura faltante",
        ),
        "DOC-003": (
            "mi maleta no llegó a la faja",
            "no salió en la cinta",
            "reporto equipaje no recibido",
            "mi equipaje no apareció",
            "cómo reporto que mi maleta no llegó",
        ),
        "DOC-004": (
            "recibí un aviso",
            "qué significa una alerta",
            "por qué me llegó una notificación",
        ),
        "DOC-005": (
            "puedo hablar con alguien",
            "quiero hablar con una persona",
            "necesito ayuda humana",
            "necesito que una persona revise mi caso",
            "quiero hablar con un asesor",
        ),
    }
)


class ErrorBaseConocimiento(ValueError):
    """El JSON de conocimiento no cumple las reglas de importación de §6.2."""


def normalizar(texto: str) -> str:
    """Minúsculas sin acentos ni signos, con palabras separadas por un espacio."""
    descompuesto = unicodedata.normalize("NFKD", texto.lower())
    plano = "".join(
        caracter for caracter in descompuesto if not unicodedata.combining(caracter)
    )
    return " ".join(re.findall(r"[a-z0-9]+", plano))


def ngramas_char_wb(texto: str) -> list[str]:
    """N-gramas de carácter (3,5) que no cruzan fronteras de palabra.

    Cada palabra se rellena con un espacio a cada lado, así los n-gramas de los
    bordes quedan distinguidos; una palabra cuyo relleno no supera el tamaño del
    n-grama aporta un único término. Reproduce ``_char_wb_ngrams`` de
    ``sklearn`` para que la paridad numérica con el cuaderno sea verificable.
    """
    gramas: list[str] = []
    for palabra in normalizar(texto).split():
        relleno = f" {palabra} "
        largo = len(relleno)
        for tamano in range(NGRAMA_MIN, NGRAMA_MAX + 1):
            desplazamiento = 0
            gramas.append(relleno[desplazamiento : desplazamiento + tamano])
            while desplazamiento + tamano < largo:
                desplazamiento += 1
                gramas.append(relleno[desplazamiento : desplazamiento + tamano])
            if desplazamiento == 0:
                # Palabra corta: el relleno entero ya se contó una sola vez.
                break
    return gramas


@dataclass(frozen=True)
class Documento:
    """Documento de conocimiento listo para citar (``AGENT.md`` §5.2/§6.2)."""

    documento_id: str
    categoria: str
    pregunta: str
    respuesta: str
    referencia: str
    preguntas_alternativas: tuple[str, ...] = ()
    alias: tuple[str, ...] = ()
    fuente_url: str | None = None

    def frases(self) -> tuple[str, ...]:
        """Corpus del documento: pregunta, alternativas y alias curados."""
        return (self.pregunta, *self.preguntas_alternativas, *self.alias)

    def fuente(self) -> dict[str, object]:
        """``segmentos[].fuente`` del contrato cuando la cita es documental."""
        return {
            "tipo": "DOCUMENTO",
            "id": self.documento_id,
            "referencia": self.referencia,
            "url": self.fuente_url,
        }

    def como_dict(self) -> dict[str, object]:
        return {
            "documento_id": self.documento_id,
            "categoria": self.categoria,
            "pregunta": self.pregunta,
            "respuesta": self.respuesta,
            "preguntas_alternativas": list(self.preguntas_alternativas),
            "alias": list(self.alias),
            "fuente_url": self.fuente_url,
            "referencia": self.referencia,
        }


@dataclass(frozen=True)
class BaseConocimiento:
    """Base cargada más el índice TF-IDF calculado una sola vez."""

    nombre: str
    version: str
    tipo: str
    descripcion: str
    documentos: Mapping[str, Documento]
    idf: Mapping[str, float]
    vectores: Mapping[str, tuple[Mapping[str, float], ...]]
    #: De dónde salió esta base: ``almacen`` (la tabla) o ``archivo``.
    origen: str = ORIGEN_ARCHIVO


@dataclass(frozen=True)
class Puntuacion:
    """Similitud de la consulta contra un documento del catálogo."""

    documento: Documento
    similitud: float


@dataclass(frozen=True)
class Recuperacion:
    """Cita documental elegida junto a la evidencia que la sostiene."""

    documento: Documento
    similitud: float
    segunda_similitud: float
    margen: float

    def fuente(self) -> dict[str, object]:
        return self.documento.fuente()


# ---------------------------------------------------------------------------
# Validación de importación
# ---------------------------------------------------------------------------


def _texto(valor: object, nombre: str, contexto: str, campo: str) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorBaseConocimiento(
            f"{nombre}: {contexto}: el campo {campo!r} debe ser un texto no vacío."
        )
    return valor.strip()


def _texto_opcional(valor: object, nombre: str, contexto: str, campo: str) -> str:
    if valor is None:
        return ""
    return _texto(valor, nombre, contexto, campo)


def _lista_textos(valor: object, nombre: str, contexto: str, campo: str) -> tuple[str, ...]:
    if not isinstance(valor, list):
        raise ErrorBaseConocimiento(
            f"{nombre}: {contexto}: el campo {campo!r} debe ser una lista de textos "
            f"no vacíos; se leyó {valor!r}."
        )
    return tuple(_texto(item, nombre, f"{contexto}: {campo}", "elemento") for item in valor)


def _documento(crudo: object, posicion: int, nombre: str, referencia_base: str) -> Documento:
    contexto = f"documentos[{posicion}]"
    if not isinstance(crudo, dict):
        raise ErrorBaseConocimiento(
            f"{nombre}: {contexto} debe ser un objeto JSON con los campos del documento."
        )
    documento_id = _texto(crudo.get("id"), nombre, contexto, "id")
    contexto = f"documentos[{posicion}] (id={documento_id})"
    if not PATRON_ID.fullmatch(documento_id):
        raise ErrorBaseConocimiento(
            f"{nombre}: {contexto}: el campo 'id' debe cumplir el formato DOC-\\d{{3}}; "
            f"se leyó {documento_id!r}."
        )
    categoria = _texto(crudo.get("categoria"), nombre, contexto, "categoria")
    pregunta = _texto(crudo.get("pregunta"), nombre, contexto, "pregunta")
    respuesta = _texto(crudo.get("respuesta"), nombre, contexto, "respuesta")
    alternativas = (
        _lista_textos(
            crudo["preguntas_alternativas"], nombre, contexto, "preguntas_alternativas"
        )
        if "preguntas_alternativas" in crudo
        else ()
    )
    alias = (
        _lista_textos(crudo["alias"], nombre, contexto, "alias")
        if "alias" in crudo
        else ALIAS_CURADOS.get(documento_id, ())
    )
    if "fuente_url" in crudo:
        fuente_url = _texto(crudo["fuente_url"], nombre, contexto, "fuente_url")
        if not fuente_url.startswith(("https://", "http://")):
            raise ErrorBaseConocimiento(
                f"{nombre}: {contexto}: el campo 'fuente_url' debe ser una URL http(s); "
                f"se leyó {fuente_url!r}."
            )
    else:
        fuente_url = None
    return Documento(
        documento_id=documento_id,
        categoria=categoria,
        pregunta=pregunta,
        respuesta=respuesta,
        referencia=f"{referencia_base} · {categoria}",
        preguntas_alternativas=alternativas,
        alias=alias,
        fuente_url=fuente_url,
    )


def _leer_json(archivo: Path) -> object:
    nombre = archivo.name
    try:
        texto = archivo.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ErrorBaseConocimiento(
            f"{nombre}: no existe el archivo de conocimiento ({archivo})."
        ) from None
    except UnicodeDecodeError as error:
        raise ErrorBaseConocimiento(
            f"{nombre}: no es UTF-8 válido ({error.reason})."
        ) from None
    except OSError as error:
        raise ErrorBaseConocimiento(
            f"{nombre}: no se pudo leer el archivo ({error.strerror})."
        ) from None
    try:
        return json.loads(texto)
    except json.JSONDecodeError as error:
        raise ErrorBaseConocimiento(
            f"{nombre}: JSON inválido ({error.msg}, línea {error.lineno})."
        ) from None


# ---------------------------------------------------------------------------
# Índice TF-IDF
# ---------------------------------------------------------------------------


def _construir_indice(
    documentos: Sequence[Documento],
) -> tuple[Mapping[str, float], Mapping[str, tuple[Mapping[str, float], ...]]]:
    """Calcula idf y vectores L2 normalizados de las frases del corpus."""
    apariciones: list[tuple[str, tuple[str, ...]]] = [
        (documento.documento_id, tuple(ngramas_char_wb(frase)))
        for documento in documentos
        for frase in documento.frases()
    ]
    total = len(apariciones)
    frecuencia_documental: Counter[str] = Counter()
    for _, gramas in apariciones:
        frecuencia_documental.update(set(gramas))
    idf = {
        grama: math.log((1 + total) / (1 + frecuencia)) + 1.0
        for grama, frecuencia in frecuencia_documental.items()
    }

    vectores: dict[str, list[Mapping[str, float]]] = {
        documento.documento_id: [] for documento in documentos
    }
    for documento_id, gramas in apariciones:
        conteo = Counter(gramas)
        crudo = {grama: veces * idf[grama] for grama, veces in conteo.items()}
        norma = math.sqrt(math.fsum(valor * valor for valor in crudo.values()))
        vectores[documento_id].append(
            MappingProxyType({grama: valor / norma for grama, valor in crudo.items()})
            if norma
            else MappingProxyType({})
        )
    return (
        MappingProxyType(idf),
        MappingProxyType(
            {documento_id: tuple(lista) for documento_id, lista in vectores.items()}
        ),
    )


def _base_desde_crudo(crudo: object, nombre: str, origen: str) -> BaseConocimiento:
    """Valida el catálogo de §6.2 y construye el índice TF-IDF.

    ``crudo`` tiene la forma del archivo (``nombre``, ``version``, ``tipo``,
    ``descripcion`` y ``documentos[]``) tanto si llega del JSON como del
    almacén: ``public.documentos_conocimiento()`` devuelve exactamente esa
    forma, así que la validación y el índice son el **mismo** código por los dos
    caminos y una diferencia de comportamiento no puede pasar inadvertida.
    ``nombre`` es la fuente que aparece en los mensajes de error (el archivo o la
    tabla), nunca un valor del catálogo.
    """

    if not isinstance(crudo, dict):
        raise ErrorBaseConocimiento(
            f"{nombre}: la raíz debe ser un objeto JSON con la lista 'documentos'."
        )
    if "documentos" not in crudo:
        raise ErrorBaseConocimiento(
            f"{nombre}: falta la lista 'documentos'."
        )
    documentos_crudos = crudo["documentos"]
    if not isinstance(documentos_crudos, list) or not documentos_crudos:
        raise ErrorBaseConocimiento(
            f"{nombre}: 'documentos' debe ser una lista no vacía de documentos."
        )

    version = _texto(crudo.get("version"), nombre, "raíz", "version")
    tipo = _texto(crudo.get("tipo"), nombre, "raíz", "tipo")
    nombre_base = _texto_opcional(crudo.get("nombre"), nombre, "raíz", "nombre")
    descripcion = _texto_opcional(crudo.get("descripcion"), nombre, "raíz", "descripcion")
    referencia_base = f"Base {tipo.lower()} v{version}"

    documentos: dict[str, Documento] = {}
    for posicion, documento_crudo in enumerate(documentos_crudos, start=1):
        documento = _documento(documento_crudo, posicion, nombre, referencia_base)
        if documento.documento_id in documentos:
            raise ErrorBaseConocimiento(
                f"{nombre}: documentos[{posicion}] repite el id "
                f"{documento.documento_id!r}; los IDs deben ser únicos."
            )
        documentos[documento.documento_id] = documento

    faltantes = [requerido for requerido in IDS_REQUERIDOS if requerido not in documentos]
    if faltantes:
        raise ErrorBaseConocimiento(
            f"{nombre}: faltan los documentos requeridos {faltantes}."
        )

    ordenados = {documento_id: documentos[documento_id] for documento_id in sorted(documentos)}
    idf, vectores = _construir_indice(list(ordenados.values()))
    return BaseConocimiento(
        nombre=nombre_base,
        version=version,
        tipo=tipo,
        descripcion=descripcion,
        documentos=MappingProxyType(ordenados),
        idf=idf,
        vectores=vectores,
        origen=origen,
    )


def cargar_base_conocimiento_archivo(ruta: str | Path) -> BaseConocimiento:
    """Carga el JSON de conocimiento (archivo o directorio) y valida §6.2.

    Es el camino **offline**: validar el archivo antes de cargarlo
    (``api/datos/cargar_documentos.py``), la capa pura del evaluador y los
    entornos sin ``DATABASE_URL``. La petición del servicio no lo usa cuando hay
    almacén configurado (ver :func:`cargar_base_conocimiento`).
    """

    archivo = Path(ruta)
    if archivo.is_dir():
        archivo = archivo / NOMBRE_ARCHIVO
    return _base_desde_crudo(_leer_json(archivo), archivo.name, ORIGEN_ARCHIVO)


def _almacen():
    """Módulo del pool del servicio, importado en el primer uso.

    ``app.db.pool`` solo importa biblioteca estándar al cargarse (el driver nace
    dentro de sus funciones), así que este módulo sigue importándose sin
    ``psycopg`` instalado ni base configurada.
    """

    from app.db import pool

    return pool


def dsn_del_almacen(entorno: Mapping[str, str] | None = None) -> str | None:
    """DSN del servicio (``DATABASE_URL``) o ``None`` si el proceso no tiene base.

    Es la **única** entrada de conexión de este módulo, la misma del pool
    (``app/db/pool.py``): se lee solo del entorno y nunca se imprime ni viaja en
    un mensaje de error.
    """

    variables = os.environ if entorno is None else entorno
    dsn = (variables.get(_almacen().VARIABLE_DSN) or "").strip()
    return dsn or None


@contextmanager
def _conexion_del_almacen(dsn: str) -> Iterator[Any]:
    """Conexión de solo lectura para el catálogo, con los ajustes del pool."""

    pool = _almacen()
    try:
        import psycopg
    except ModuleNotFoundError:  # pragma: no cover - entorno sin el driver
        raise ErrorBaseConocimiento(
            f"{TABLA_CATALOGO}: el intérprete no tiene psycopg 3 y hay "
            f"{pool.VARIABLE_DSN} configurada; el catálogo no se pudo leer "
            "del almacén."
        ) from None

    try:
        conexion = psycopg.connect(
            dsn,
            connect_timeout=int(pool.ESPERA_SEGUNDOS),
            **pool.opciones_de_conexion(),
        )
    except psycopg.Error:
        # Mensaje fijo y saneado: ni DSN, ni host, ni usuario, ni rol.
        raise ErrorBaseConocimiento(
            f"{TABLA_CATALOGO}: no se pudo abrir la conexión del almacén para "
            "leer el catálogo; revisa el despliegue de la base."
        ) from None

    try:
        conexion.read_only = True
        yield conexion
    finally:
        conexion.close()


def base_conocimiento_del_almacen(conexion: Any) -> BaseConocimiento:
    """Carga el catálogo de ``public.documento_conocimiento`` (§7.1).

    Lee con la **única** función acotada de ``017_documento_conocimiento.sql``
    (``public.documentos_conocimiento()``) y revalida con las mismas reglas de
    §6.2 que el archivo. Una tabla vacía **no** cae al archivo: es un fallo de
    despliegue y se informa como tal.
    """

    import psycopg

    try:
        with conexion.cursor() as cursor:
            cursor.execute(SQL_CATALOGO)
            fila = cursor.fetchone()
    except psycopg.Error:
        raise ErrorBaseConocimiento(
            f"{TABLA_CATALOGO}: no se pudo leer el catálogo del almacén; "
            "revisa que las migraciones estén aplicadas (§7.1)."
        ) from None

    crudo = fila[0] if fila else None
    if crudo is None:
        raise ErrorBaseConocimiento(
            f"{TABLA_CATALOGO}: el catálogo no está cargado en la base; "
            "cárgalo con api/datos/cargar_documentos.py --directorio datasets."
        )
    return _base_desde_crudo(crudo, TABLA_CATALOGO, ORIGEN_ALMACEN)


def cargar_base_conocimiento(*, conexion: Any | None = None) -> BaseConocimiento:
    """Carga el catálogo del Copiloto desde el almacén (o desde el archivo).

    **No acepta una ruta**: la fuente la decide el entorno, y
    ``BaseConocimiento.origen`` dice cuál se usó. Orden de precedencia, sin
    ambigüedad:

    1. ``conexion`` explícita ⇒ lee la tabla por esa conexión.
    2. ``DATABASE_URL`` configurada ⇒ lee la tabla con una conexión propia de
       solo lectura. El archivo **no** se toca: si la tabla está vacía o es
       inalcanzable, la carga falla y lo dice.
    3. Sin ``DATABASE_URL`` ⇒ lee el archivo versionado por omisión
       (:data:`RUTA_CATALOGO_POR_OMISION`) con
       :func:`cargar_base_conocimiento_archivo`. Este es el entorno sin base
       (pruebas unitarias, capa pura del evaluador, validación offline).

    Forzar un archivo concreto es cosa de :func:`cargar_base_conocimiento_archivo`:
    una sola forma de pedir el archivo, y siempre honra la ruta recibida.
    """

    if conexion is not None:
        return base_conocimiento_del_almacen(conexion)
    dsn = dsn_del_almacen()
    if dsn is None:
        return cargar_base_conocimiento_archivo(RUTA_CATALOGO_POR_OMISION)
    with _conexion_del_almacen(dsn) as conexion_abierta:
        return base_conocimiento_del_almacen(conexion_abierta)


# ---------------------------------------------------------------------------
# Recuperación
# ---------------------------------------------------------------------------


def _vector_consulta(base: BaseConocimiento, pregunta: str) -> Mapping[str, float]:
    conteo = Counter(
        grama for grama in ngramas_char_wb(pregunta) if grama in base.idf
    )
    crudo = {grama: veces * base.idf[grama] for grama, veces in conteo.items()}
    norma = math.sqrt(math.fsum(valor * valor for valor in crudo.values()))
    if not norma:
        return MappingProxyType({})
    return MappingProxyType({grama: valor / norma for grama, valor in crudo.items()})


def puntuar(base: BaseConocimiento, pregunta: str) -> tuple[Puntuacion, ...]:
    """Similitud coseno por documento, de mayor a menor y con desempate por id."""
    consulta = _vector_consulta(base, pregunta)
    ordenados = tuple(sorted(consulta))
    puntajes: list[Puntuacion] = []
    for documento in base.documentos.values():
        similitud = max(
            (
                math.fsum(
                    consulta[grama] * vector[grama]
                    for grama in ordenados
                    if grama in vector
                )
                for vector in base.vectores[documento.documento_id]
            ),
            default=0.0,
        )
        puntajes.append(
            Puntuacion(documento=documento, similitud=min(1.0, max(0.0, similitud)))
        )
    puntajes.sort(key=lambda puntaje: (-puntaje.similitud, puntaje.documento.documento_id))
    return tuple(puntajes)


def recuperar(
    base: BaseConocimiento,
    pregunta: str,
    *,
    umbral: float = UMBRAL_SIMILITUD,
    margen: float = MARGEN_MINIMO,
) -> Recuperacion | None:
    """Cita el documento ganador o devuelve ``None`` si no hay cita defendible.

    Hay cita solo si la mejor similitud alcanza ``umbral`` (0.24 por defecto) y
    si su ventaja sobre el segundo documento alcanza ``margen`` (0.06 por
    defecto). Ante un empate o una ventaja menor, no se cita: la ambigüedad se
    informa al llamador, nunca se resuelve por azar.
    """
    ranking = puntuar(base, pregunta)
    if not ranking:
        return None
    primero = ranking[0]
    segunda = ranking[1].similitud if len(ranking) > 1 else 0.0
    diferencia = primero.similitud - segunda
    if primero.similitud < umbral or diferencia < margen:
        return None
    return Recuperacion(
        documento=primero.documento,
        similitud=primero.similitud,
        segunda_similitud=segunda,
        margen=diferencia,
    )


__all__ = [
    "ALIAS_CURADOS",
    "ANALIZADOR",
    "BaseConocimiento",
    "Documento",
    "ErrorBaseConocimiento",
    "IDS_REQUERIDOS",
    "MARGEN_MINIMO",
    "NGRAMA_MAX",
    "NGRAMA_MIN",
    "NOMBRE_ARCHIVO",
    "ORIGEN_ALMACEN",
    "ORIGEN_ARCHIVO",
    "Puntuacion",
    "Recuperacion",
    "RUTA_CATALOGO_POR_OMISION",
    "SQL_CATALOGO",
    "TABLA_CATALOGO",
    "UMBRAL_SIMILITUD",
    "base_conocimiento_del_almacen",
    "cargar_base_conocimiento",
    "cargar_base_conocimiento_archivo",
    "dsn_del_almacen",
    "ngramas_char_wb",
    "normalizar",
    "puntuar",
    "recuperar",
]
