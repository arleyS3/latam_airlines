#!/usr/bin/env python3
"""Pruebas de comportamiento de la recuperación documental del Copiloto (T12 · S8).

Cubren las reglas verificables de ``AGENT.md`` §6.2 para la recuperación
documental, sin clasificador externo, sin credenciales y sin red:

- corpus = ``pregunta`` + ``preguntas_alternativas`` + alias curados por
  documento;
- vectorizador ``char_wb`` con ``ngram_range=(3, 5)`` y normalización sin
  acentos ni signos;
- cita solo si similitud ≥ 0.24 **y** margen ≥ 0.06 sobre el segundo
  documento; en cualquier otro caso no hay cita (negativa segura ante
  ambigüedad);
- salida ``DOC-00N`` con ``referencia`` y ``url`` cuando el JSON declara
  ``fuente_url``;
- ``preguntas_alternativas`` es opcional y los documentos extra son válidos:
  v1.1 trae 8 y se exigen ``DOC-001``…``DOC-005``;
- validación de importación: IDs únicos, formato ``DOC-\\d{3}`` y campos
  requeridos presentes;
- ``datasets/agentes/base_conocimiento.json`` es de solo lectura.

Los valores de TF-IDF se contrastan de dos formas independientes del módulo de
producción: (a) dos casos derivados a mano con la fórmula de ``sklearn``
(``smooth_idf`` y normalización L2), y (b) una implementación de referencia
propia escrita en este archivo, que no importa el módulo y calcula la similitud
con coseno explícito sobre vectores sin normalizar.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/copiloto -v
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import tempfile
import unicodedata
import unittest
from collections import Counter
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
BASE_CONOCIMIENTO = RAIZ_REPO / "datasets" / "agentes" / "base_conocimiento.json"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios.documentos import (  # noqa: E402  (import tras fijar sys.path)
    ANALIZADOR,
    IDS_REQUERIDOS,
    MARGEN_MINIMO,
    NGRAMA_MAX,
    NGRAMA_MIN,
    UMBRAL_SIMILITUD,
    ErrorBaseConocimiento,
    cargar_base_conocimiento_archivo,
    ngramas_char_wb,
    normalizar,
    puntuar,
    recuperar,
)

# ---------------------------------------------------------------------------
# Utilidades de las pruebas: bases temporales fuera del árbol de trabajo.
# ---------------------------------------------------------------------------


def documento(
    documento_id: str,
    pregunta: str,
    *,
    categoria: str = "seguimiento",
    respuesta: str | None = None,
    alternativas: list[str] | None = None,
    alias: list[str] | None = None,
    fuente_url: str | None = None,
) -> dict[str, object]:
    """Documento mínimo del JSON, con los campos opcionales solo si se piden."""
    datos: dict[str, object] = {
        "id": documento_id,
        "categoria": categoria,
        "pregunta": pregunta,
        "respuesta": respuesta or f"Procedimiento de demostración para {documento_id}.",
    }
    if alternativas is not None:
        datos["preguntas_alternativas"] = alternativas
    if alias is not None:
        datos["alias"] = alias
    if fuente_url is not None:
        datos["fuente_url"] = fuente_url
    return datos


def base_json(documentos: list[dict[str, object]]) -> dict[str, object]:
    return {
        "nombre": "LATAM Equipaje - Base de conocimientos",
        "version": "1.1",
        "tipo": "DEMOSTRATIVA",
        "descripcion": "Contenido de prueba para el agente Copiloto de Equipaje.",
        "documentos": documentos,
    }


class CasoBaseTemporal(unittest.TestCase):
    """Escribe bases de conocimiento en un directorio temporal y lo borra."""

    def setUp(self) -> None:
        self._temporal = tempfile.TemporaryDirectory(prefix="copiloto-documentos-")
        self.directorio = Path(self._temporal.name)
        self.addCleanup(self._temporal.cleanup)

    def escribir(self, contenido: object, nombre: str = "base_conocimiento.json") -> Path:
        ruta = self.directorio / nombre
        texto = contenido if isinstance(contenido, str) else json.dumps(contenido, ensure_ascii=False)
        ruta.write_text(texto, encoding="utf-8")
        return ruta

    def cargar(self, contenido: object):
        return cargar_base_conocimiento_archivo(self.escribir(contenido))


# ---------------------------------------------------------------------------
# Referencia independiente: TF-IDF char_wb (3, 5) y coseno explícito.
# ---------------------------------------------------------------------------


def _normalizar_referencia(texto: str) -> str:
    """Normaliza sin acentos ni signos con un camino de código propio."""
    descompuesto = unicodedata.normalize("NFKD", texto.lower())
    plano = "".join(caracter for caracter in descompuesto if not unicodedata.combining(caracter))
    return " ".join(re.findall(r"[a-z0-9]+", plano))


def _gramas_referencia(texto: str) -> list[str]:
    """``char_wb`` reescrito con ventanas: una palabra corta cuenta una vez."""
    gramas: list[str] = []
    for palabra in _normalizar_referencia(texto).split():
        relleno = f" {palabra} "
        for tamano in range(3, 6):
            if len(relleno) <= tamano:
                gramas.append(relleno)
                break
            gramas.extend(
                relleno[inicio : inicio + tamano]
                for inicio in range(len(relleno) - tamano + 1)
            )
    return gramas


def _similitudes_referencia(documentos: list[dict[str, object]], pregunta: str) -> dict[str, float]:
    """Similitud coseno por documento, con vectores crudos y normas explícitas."""
    textos: list[tuple[str, str]] = []
    for datos in documentos:
        identificador = str(datos["id"])
        for frase in (
            str(datos["pregunta"]),
            *[str(alternativa) for alternativa in datos.get("preguntas_alternativas", ())],
            *[str(alias) for alias in datos.get("alias", ())],
        ):
            textos.append((identificador, frase))

    gramas = [(identificador, _gramas_referencia(frase)) for identificador, frase in textos]
    frecuencia_documental = Counter(
        grama for _, lista in gramas for grama in set(lista)
    )
    total = len(gramas)
    idf = {
        grama: math.log((1 + total) / (1 + frecuencia)) + 1.0
        for grama, frecuencia in frecuencia_documental.items()
    }

    consulta = Counter(_gramas_referencia(pregunta))
    vector_consulta = {grama: veces * idf[grama] for grama, veces in consulta.items() if grama in idf}
    norma_consulta = math.sqrt(sum(valor * valor for valor in vector_consulta.values()))

    similitudes: dict[str, float] = {str(datos["id"]): 0.0 for datos in documentos}
    for identificador, lista in gramas:
        conteo = Counter(lista)
        vector = {grama: veces * idf[grama] for grama, veces in conteo.items()}
        norma = math.sqrt(sum(valor * valor for valor in vector.values()))
        if not norma or not norma_consulta:
            continue
        producto = sum(
            valor * vector.get(grama, 0.0) for grama, valor in vector_consulta.items()
        )
        similitudes[identificador] = max(
            similitudes[identificador], producto / (norma * norma_consulta)
        )
    return similitudes


def _idf(total: int, frecuencia_documental: int) -> float:
    """``idf = ln((1 + n) / (1 + df)) + 1`` con ``smooth_idf`` (derivación a mano)."""
    return math.log((1 + total) / (1 + frecuencia_documental)) + 1.0


# ---------------------------------------------------------------------------
# Parámetros del contrato de recuperación (§6.2).
# ---------------------------------------------------------------------------


class PruebasParametros(unittest.TestCase):
    def test_parametros_documentados_en_agent(self) -> None:
        self.assertEqual(ANALIZADOR, "char_wb")
        self.assertEqual((NGRAMA_MIN, NGRAMA_MAX), (3, 5))
        self.assertEqual(UMBRAL_SIMILITUD, 0.24)
        self.assertEqual(MARGEN_MINIMO, 0.06)
        self.assertEqual(IDS_REQUERIDOS, ("DOC-001", "DOC-002", "DOC-003", "DOC-004", "DOC-005"))


# ---------------------------------------------------------------------------
# Normalización y tokenizador char_wb.
# ---------------------------------------------------------------------------


class PruebasNormalizacion(unittest.TestCase):
    def test_quita_acentos_signos_y_mayusculas(self) -> None:
        self.assertEqual(normalizar("¿Qué significa un escáneo?"), "que significa un escaneo")
        self.assertEqual(normalizar("LLEGÓ  a la   FAJA."), "llego a la faja")

    def test_texto_sin_letras_queda_vacio(self) -> None:
        self.assertEqual(normalizar("¿¡!?"), "")

    def test_ngramas_char_wb_rellenan_los_bordes(self) -> None:
        self.assertEqual(ngramas_char_wb("ab"), [" ab", "ab ", " ab "])

    def test_ngramas_char_wb_no_cruzan_fronteras_de_palabra(self) -> None:
        gramas = ngramas_char_wb("ab cd")

        self.assertNotIn("b c", gramas)
        self.assertNotIn("b cd", gramas)
        self.assertIn(" ab ", gramas)
        self.assertIn(" cd ", gramas)

    def test_ngramas_char_wb_ignoran_acentos_y_signos(self) -> None:
        self.assertEqual(ngramas_char_wb("escáneo"), ngramas_char_wb("escaneo"))
        self.assertEqual(ngramas_char_wb("¿escaneo?"), ngramas_char_wb("escaneo"))

    def test_palabra_corta_cuenta_una_sola_vez(self) -> None:
        # `` a `` (3 caracteres con relleno) rinde un único 3-grama y se detiene.
        self.assertEqual(ngramas_char_wb("a"), [" a "])
        # `` al `` (4 caracteres) rinde sus 3-gramas y 4-gramas, y se detiene.
        self.assertEqual(ngramas_char_wb("al"), [" al", "al ", " al "])

    def test_pregunta_vacia_no_genera_ngramas(self) -> None:
        self.assertEqual(ngramas_char_wb("   "), [])


# ---------------------------------------------------------------------------
# Validación de importación del JSON.
# ---------------------------------------------------------------------------


class PruebasCarga(CasoBaseTemporal):
    def test_semilla_v11_trae_ocho_documentos_y_los_cinco_requeridos(self) -> None:
        base = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)

        self.assertEqual(len(base.documentos), 8)
        for requerido in IDS_REQUERIDOS:
            self.assertIn(requerido, base.documentos)
        self.assertEqual(
            [documento.documento_id for documento in base.documentos.values()],
            [f"DOC-{numero:03d}" for numero in range(1, 9)],
        )
        self.assertEqual(base.version, "1.1")

    def test_documento_extra_es_valido_sin_cambiar_codigo(self) -> None:
        documentos = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in range(1, 6)
        ]
        documentos.append(documento("DOC-006", "pregunta extra del documento nuevo"))

        base = self.cargar(base_json(documentos))

        self.assertIn("DOC-006", base.documentos)

    def test_id_duplicado_falla(self) -> None:
        documentos = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in range(1, 6)
        ]
        documentos.append(documento("DOC-003", "otra pregunta con el mismo id"))

        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            self.cargar(base_json(documentos))

        self.assertIn("DOC-003", str(contexto.exception))

    def test_falta_un_documento_requerido_falla(self) -> None:
        documentos = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in (1, 2, 3, 4)
        ]

        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            self.cargar(base_json(documentos))

        self.assertIn("DOC-005", str(contexto.exception))

    def test_id_con_formato_invalido_falla(self) -> None:
        documentos = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in range(1, 6)
        ]
        documentos[2]["id"] = "DOC-3"

        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            self.cargar(base_json(documentos))

        self.assertIn("DOC-3", str(contexto.exception))

    def test_campos_requeridos_del_documento(self) -> None:
        for campo in ("categoria", "pregunta", "respuesta"):
            with self.subTest(campo=campo):
                documentos = [
                    documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
                    for numero in range(1, 6)
                ]
                del documentos[1][campo]

                with self.assertRaises(ErrorBaseConocimiento) as contexto:
                    self.cargar(base_json(documentos))

                self.assertIn(campo, str(contexto.exception))

    def test_preguntas_alternativas_es_opcional_y_se_valida(self) -> None:
        sin_alternativas = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in range(1, 6)
        ]
        base = self.cargar(base_json(sin_alternativas))
        self.assertEqual(base.documentos["DOC-002"].preguntas_alternativas, ())

        for valor_invalido in ("una cadena", ["", "frase válida"], [7]):
            with self.subTest(valor=valor_invalido):
                documentos = [
                    documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
                    for numero in range(1, 6)
                ]
                documentos[1]["preguntas_alternativas"] = valor_invalido

                with self.assertRaises(ErrorBaseConocimiento) as contexto:
                    self.cargar(base_json(documentos))

                self.assertIn("preguntas_alternativas", str(contexto.exception))

    def test_alias_opcional_reemplaza_los_curados(self) -> None:
        documentos = [
            documento(f"DOC-{numero:03d}", f"asunto numero {numero}", alias=[])
            for numero in range(1, 6)
        ]
        documentos[0]["alias"] = ["quiero ver el seguimiento"]

        base = self.cargar(base_json(documentos))

        self.assertEqual(base.documentos["DOC-001"].alias, ("quiero ver el seguimiento",))
        self.assertEqual(base.documentos["DOC-002"].alias, ())
        recuperacion = recuperar(base, "quiero ver el seguimiento")
        self.assertEqual(recuperacion.documento.documento_id, "DOC-001")
        self.assertIsNone(recuperar(base, "no hay escaneo"))

    def test_fuente_url_se_valida_y_se_conserva(self) -> None:
        documentos = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in range(1, 6)
        ]
        documentos[0]["fuente_url"] = "https://www.latamairlines.com/pe/es/centro-ayuda"

        base = self.cargar(base_json(documentos))
        self.assertEqual(
            base.documentos["DOC-001"].fuente_url,
            "https://www.latamairlines.com/pe/es/centro-ayuda",
        )
        self.assertIsNone(base.documentos["DOC-002"].fuente_url)

        documentos[0]["fuente_url"] = "centro-ayuda"
        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            self.cargar(base_json(documentos))
        self.assertIn("fuente_url", str(contexto.exception))

    def test_json_invalido_falla(self) -> None:
        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            self.cargar("{ no es json }")

        self.assertIn("base_conocimiento.json", str(contexto.exception))

    def test_archivo_inexistente_falla(self) -> None:
        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            cargar_base_conocimiento_archivo(self.directorio / "no_existe.json")

        self.assertIn("no_existe.json", str(contexto.exception))

    def test_raiz_sin_documentos_falla(self) -> None:
        for contenido in ([], {}, {"documentos": []}, {"documentos": "DOC-001"}):
            with self.subTest(contenido=contenido):
                with self.assertRaises(ErrorBaseConocimiento) as contexto:
                    self.cargar(contenido)
                self.assertIn("documentos", str(contexto.exception))

    def test_documento_que_no_es_objeto_falla(self) -> None:
        documentos: list[object] = [
            documento(f"DOC-{numero:03d}", f"pregunta numero {numero}")
            for numero in range(1, 6)
        ]
        documentos[1] = "DOC-002"

        with self.assertRaises(ErrorBaseConocimiento) as contexto:
            self.cargar(base_json(documentos))  # type: ignore[arg-type]

        self.assertIn("documentos[2]", str(contexto.exception))

    def test_nombre_de_archivo_por_defecto_en_directorio(self) -> None:
        self.escribir(base_json([documento(f"DOC-{n:03d}", f"pregunta {n}") for n in range(1, 6)]))

        base = cargar_base_conocimiento_archivo(self.directorio)

        self.assertEqual(len(base.documentos), 5)


# ---------------------------------------------------------------------------
# TF-IDF char_wb: derivación a mano y contraste con la referencia propia.
# ---------------------------------------------------------------------------


class PruebasTfidf(CasoBaseTemporal):
    def test_coseno_derivado_a_mano_con_idf_asimetrico(self) -> None:
        # Cinco documentos de una palabra de igual largo (9 n-gramas únicos
        # cada uno): ``alfa`` aparece en dos (df = 2) y ``beta`` en uno
        # (df = 1). Con n = 5, smooth_idf y norma L2 el coseno de un documento
        # contra la consulta ``alfa beta`` es idf/√(idf_a²+idf_b²); el término
        # más raro pesa más, y esa asimetría es lo que distingue el resultado de
        # un TF plano.
        base = self.cargar(
            base_json(
                [
                    documento("DOC-001", "alfa", alias=[]),
                    documento("DOC-002", "alfa", alias=[]),
                    documento("DOC-003", "beta", alias=[]),
                    documento("DOC-004", "gama", alias=[]),
                    documento("DOC-005", "duna", alias=[]),
                ]
            )
        )
        idf_alfa = _idf(5, 2)
        idf_beta = _idf(5, 1)
        denominador = math.sqrt(idf_alfa**2 + idf_beta**2)

        ranking = puntuar(base, "alfa beta")

        similitudes = {puntaje.documento.documento_id: puntaje.similitud for puntaje in ranking}
        self.assertAlmostEqual(similitudes["DOC-003"], idf_beta / denominador, places=12)
        self.assertAlmostEqual(similitudes["DOC-001"], idf_alfa / denominador, places=12)
        self.assertAlmostEqual(similitudes["DOC-004"], 0.0, places=12)
        self.assertGreater(similitudes["DOC-003"], similitudes["DOC-001"])

        recuperacion = recuperar(base, "alfa beta")
        self.assertIsNotNone(recuperacion)
        self.assertEqual(recuperacion.documento.documento_id, "DOC-003")
        self.assertAlmostEqual(recuperacion.similitud, 0.7782829228046183, places=12)
        self.assertAlmostEqual(recuperacion.margen, 0.15036916115362503, places=12)

    def test_empate_simetrico_no_cita(self) -> None:
        # Documentos disjuntos de una palabra: idf plano, dos documentos empatan
        # en 1/√2 frente a una consulta con dos palabras. La similitud supera el
        # umbral, pero el margen es 0: sin cita.
        base = self.cargar(
            base_json(
                [
                    documento("DOC-001", "alfa", alias=[]),
                    documento("DOC-002", "beta", alias=[]),
                    documento("DOC-003", "gama", alias=[]),
                    documento("DOC-004", "duna", alias=[]),
                    documento("DOC-005", "mopa", alias=[]),
                ]
            )
        )

        ranking = puntuar(base, "alfa beta")
        similitudes = [puntaje.similitud for puntaje in ranking]

        self.assertAlmostEqual(similitudes[0], 1 / math.sqrt(2), places=12)
        self.assertAlmostEqual(similitudes[1], 1 / math.sqrt(2), places=12)
        self.assertIsNone(recuperar(base, "alfa beta"))
        # Con el margen en el límite exacto (0.0) sí hay cita, y el empate se
        # resuelve por identificador ascendente.
        self.assertEqual(
            recuperar(base, "alfa beta", margen=0.0).documento.documento_id, "DOC-001"
        )

    def test_paridad_con_implementacion_de_referencia(self) -> None:
        documentos = [
            documento(
                "DOC-001",
                "¿Qué diferencia hay entre descarga confirmada e ingreso a faja?",
                alternativas=[
                    "Dice que mi maleta fue descargada, ¿ya puedo recogerla?",
                    "¿Qué significa que mi equipaje ingresó a la cinta?",
                ],
                alias=[],
            ),
            documento(
                "DOC-002",
                "¿Qué indica la hora del último escaneo y cómo se actualiza?",
                alternativas=["¿El seguimiento es en tiempo real?"],
                alias=[],
            ),
            documento(
                "DOC-003",
                "¿Cómo consultar mi equipaje?",
                alternativas=["dónde está mi maleta", "rastrear equipaje"],
                alias=[],
            ),
            documento(
                "DOC-004",
                "¿Qué significa un escaneo faltante?",
                alternativas=["no hay escaneo", "hace rato no cambia el estado"],
                alias=[],
            ),
            documento(
                "DOC-005",
                "¿Cuándo interviene una persona?",
                alternativas=["quiero hablar con una persona"],
                alias=[],
            ),
        ]
        ruta = self.escribir(base_json(documentos))
        base = cargar_base_conocimiento_archivo(ruta)

        preguntas = [
            "¿Qué significa que mi equipaje ingresó a la cinta?",
            "mi maleta no salió en la faja de entrega de lima",
            "¿el rastreo se actualiza solo?",
            "necesito que una persona revise mi caso",
            "¿dónde está mi maleta?",
            "condiciones del contrato de transporte aéreo",
        ]
        for pregunta in preguntas:
            with self.subTest(pregunta=pregunta):
                referencia = _similitudes_referencia(documentos, pregunta)
                obtenidas = {
                    puntaje.documento.documento_id: puntaje.similitud
                    for puntaje in puntuar(base, pregunta)
                }
                self.assertEqual(sorted(obtenidas), sorted(referencia))
                for identificador, esperado in referencia.items():
                    self.assertAlmostEqual(
                        obtenidas[identificador],
                        esperado,
                        places=12,
                        msg=f"{identificador} · {pregunta}",
                    )

    def test_similitud_de_la_propia_frase_es_uno(self) -> None:
        base = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)
        for requerido in IDS_REQUERIDOS:
            with self.subTest(documento=requerido):
                pregunta = base.documentos[requerido].pregunta
                recuperacion = recuperar(base, pregunta)

                self.assertIsNotNone(recuperacion)
                self.assertEqual(recuperacion.documento.documento_id, requerido)
                self.assertAlmostEqual(recuperacion.similitud, 1.0, places=12)

    def test_similitudes_quedan_en_el_intervalo_unitario(self) -> None:
        base = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)
        for pregunta in ("maleta", "avión", "¿Qué significa un escaneo faltante?", "xyz"):
            with self.subTest(pregunta=pregunta):
                for puntaje in puntuar(base, pregunta):
                    self.assertGreaterEqual(puntaje.similitud, 0.0)
                    self.assertLessEqual(puntaje.similitud, 1.0)


# ---------------------------------------------------------------------------
# Umbral, margen y negativa segura.
# ---------------------------------------------------------------------------


class PruebasUmbralMargen(CasoBaseTemporal):
    def setUp(self) -> None:
        super().setUp()
        self.base = self.cargar(
            base_json(
                [
                    documento(
                        "DOC-001",
                        "¿Cómo consultar mi equipaje?",
                        alternativas=["dónde está mi maleta", "rastrear equipaje"],
                        alias=[],
                    ),
                    documento(
                        "DOC-002",
                        "¿Qué significa un escaneo faltante?",
                        alternativas=["no hay escaneo"],
                        alias=[],
                    ),
                    documento(
                        "DOC-003",
                        "¿Qué hago si mi maleta no aparece?",
                        alternativas=["mi equipaje no apareció"],
                        alias=[],
                    ),
                    documento("DOC-004", "¿Qué significa una alerta?", alias=[]),
                    documento("DOC-005", "¿Cuándo interviene una persona?", alias=[]),
                ]
            )
        )

    def test_umbral_es_inclusivo_en_el_limite(self) -> None:
        ranking = puntuar(self.base, "no hay escaneo")
        similitud = ranking[0].similitud

        en_el_limite = recuperar(self.base, "no hay escaneo", umbral=similitud)
        self.assertIsNotNone(en_el_limite)
        self.assertEqual(en_el_limite.documento.documento_id, "DOC-002")
        self.assertIsNone(
            recuperar(self.base, "no hay escaneo", umbral=math.nextafter(similitud, 1.0))
        )

    def test_margen_es_inclusivo_en_el_limite(self) -> None:
        ranking = puntuar(self.base, "no hay escaneo")
        diferencia = ranking[0].similitud - ranking[1].similitud

        self.assertIsNotNone(recuperar(self.base, "no hay escaneo", margen=diferencia))
        self.assertIsNone(
            recuperar(self.base, "no hay escaneo", margen=math.nextafter(diferencia, 1.0))
        )

    def test_pregunta_ajena_al_catalogo_no_cita(self) -> None:
        # Temas claramente fuera del catálogo, sin términos del corpus: el
        # umbral basta para no citar. Las guardas por tema (mascotas, reserva,
        # clima…) las aplica el router antes de citar, en otra unidad.
        for pregunta in (
            "¿Cuánto cuesta un pasaje a Madrid?",
            "¿Cuál es la capital de Francia?",
            "xyz",
            "zzz qqq",
        ):
            with self.subTest(pregunta=pregunta):
                self.assertIsNone(recuperar(self.base, pregunta))

    def test_pregunta_vacia_no_cita(self) -> None:
        self.assertIsNone(recuperar(self.base, ""))
        self.assertIsNone(recuperar(self.base, "   "))

    def test_recuperacion_informa_las_dos_similitudes(self) -> None:
        ranking = puntuar(self.base, "dónde está mi maleta")

        recuperacion = recuperar(self.base, "dónde está mi maleta")

        self.assertEqual(recuperacion.documento.documento_id, ranking[0].documento.documento_id)
        self.assertAlmostEqual(recuperacion.similitud, ranking[0].similitud, places=12)
        self.assertAlmostEqual(recuperacion.segunda_similitud, ranking[1].similitud, places=12)
        self.assertAlmostEqual(
            recuperacion.margen, ranking[0].similitud - ranking[1].similitud, places=12
        )

    def test_ranking_es_estable_y_ordenado(self) -> None:
        primera = puntuar(self.base, "maleta")
        segunda = puntuar(self.base, "maleta")

        self.assertEqual(
            [puntaje.documento.documento_id for puntaje in primera],
            [puntaje.documento.documento_id for puntaje in segunda],
        )
        similitudes = [puntaje.similitud for puntaje in primera]
        self.assertEqual(similitudes, sorted(similitudes, reverse=True))
        # Empates: orden por identificador ascendente.
        self.assertEqual(
            [puntaje.documento.documento_id for puntaje in primera if puntaje.similitud == 0.0],
            sorted(puntaje.documento.documento_id for puntaje in primera if puntaje.similitud == 0.0),
        )


# ---------------------------------------------------------------------------
# Recuperación sobre la semilla v1.1 y salida de citación.
# ---------------------------------------------------------------------------


class PruebasRecuperacionSemilla(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)

    def test_pregunta_oficial_cita_su_documento(self) -> None:
        for requerido in IDS_REQUERIDOS:
            with self.subTest(documento=requerido):
                recuperacion = recuperar(self.base, self.base.documentos[requerido].pregunta)
                self.assertEqual(recuperacion.documento.documento_id, requerido)

    def test_preguntas_alternativas_del_json_citan(self) -> None:
        casos = (
            ("¿Cómo abro un reporte por equipaje no recibido?", "DOC-003"),
            ("¿Descarga confirmada significa que la maleta ya está en la faja?", "DOC-006"),
            ("¿El seguimiento es en tiempo real?", "DOC-007"),
            ("¿Qué representa la hora que aparece en el seguimiento?", "DOC-007"),
        )
        for pregunta, esperado in casos:
            with self.subTest(pregunta=pregunta):
                recuperacion = recuperar(self.base, pregunta)
                self.assertIsNotNone(recuperacion)
                self.assertEqual(recuperacion.documento.documento_id, esperado)

    def test_alias_curados_del_copiloto_citan(self) -> None:
        casos = (
            ("hace rato no cambia el estado", "DOC-002"),
            ("quiero hablar con una persona", "DOC-005"),
            ("mi maleta no llegó a la faja", "DOC-003"),
            ("dónde está mi maleta", "DOC-001"),
        )
        for pregunta, esperado in casos:
            with self.subTest(pregunta=pregunta):
                recuperacion = recuperar(self.base, pregunta)
                self.assertIsNotNone(recuperacion)
                self.assertEqual(recuperacion.documento.documento_id, esperado)

    def test_fuente_documental_reproduce_el_contrato(self) -> None:
        recuperacion = recuperar(self.base, "¿Qué significa un escaneo faltante?")

        self.assertEqual(
            recuperacion.documento.fuente(),
            {
                "tipo": "DOCUMENTO",
                "id": "DOC-002",
                "referencia": "Base demostrativa v1.1 · escaneo",
                "url": None,
            },
        )
        self.assertEqual(recuperacion.fuente(), recuperacion.documento.fuente())

    def test_fuente_url_se_informa_cuando_el_json_la_declara(self) -> None:
        recuperacion = recuperar(self.base, "¿Qué hago si mi maleta no aparece?")

        fuente = recuperacion.documento.fuente()
        self.assertEqual(fuente["id"], "DOC-003")
        self.assertEqual(fuente["tipo"], "DOCUMENTO")
        self.assertEqual(fuente["referencia"], "Base demostrativa v1.1 · incidencias")
        self.assertTrue(str(fuente["url"]).startswith("https://www.latamairlines.com/"))

    def test_tema_ajeno_no_cita(self) -> None:
        # La guarda de temas ajenos (mascotas, reembolsos, reserva, clima…) vive
        # en el router; aquí se verifica que el catálogo no cite lo que no le
        # corresponde por contenido.
        for pregunta in (
            "¿Cuánto cuesta un pasaje a Madrid?",
            "¿Cuál es la capital de Francia?",
            "zzz qqq",
        ):
            with self.subTest(pregunta=pregunta):
                self.assertIsNone(recuperar(self.base, pregunta))

    def test_dataset_de_solo_lectura(self) -> None:
        antes = hashlib.sha256(BASE_CONOCIMIENTO.read_bytes()).hexdigest()

        base = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)
        recuperar(base, "¿Qué significa un escaneo faltante?")

        despues = hashlib.sha256(BASE_CONOCIMIENTO.read_bytes()).hexdigest()
        self.assertEqual(antes, despues)


if __name__ == "__main__":
    unittest.main()
