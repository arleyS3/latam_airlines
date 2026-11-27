#!/usr/bin/env python3
"""Pruebas de las guardas de canal y de la composición de segmentos del Copiloto (T12 · S8).

Cubren las reglas verificables de ``AGENT.md`` §5.2 y §6.2 en la capa pura que
va **antes** de la recuperación documental y en la composición del segmento
``PROCEDIMIENTO``:

- guarda de términos internos (``puntaje``, ``riesgo``, ``predicción``,
  ``rampa``, ``ruta operativa``) ⇒ ``FUERA_DE_ALCANCE`` con mensaje de canal de
  pasajeros y **sin cita**; la guarda también cubre sus plurales y flexiones,
  los conceptos internos indirectos (``modelo``, ``umbral``, ``probabilidad``,
  ``score``, ``algoritmo``, ``clasificador``, ``panel``) y las evasiones con
  separadores, espacios internos, caracteres invisibles, *leetspeak* y
  homóglifos cirílicos o griegos, porque se evalúa además sobre el **esqueleto**
  normalizado de la pregunta;
- guarda de temas ajenos, incluida la mascota en cabina ⇒ ``FUERA_DE_ALCANCE``;
- más de un código ``BAG-`` en la pregunta (ambigüedad) ⇒ ``ACLARACION``: un
  equipaje por consulta, sin cita;
- las guardas se evalúan **antes** de recuperar: una pregunta bloqueada nunca
  cita un documento, aunque el catálogo tenga una coincidencia;
- validación de la **petición HTTP** (§5.2) distinta de la validación de la
  **salida del clasificador** (§6.2): la pregunta vacía —también la que solo
  trae caracteres invisibles—, la que supera 450 caracteres (puntos de código
  tras normalizar a NFC) y el corte futuro producen ``PETICION_INVALIDA``; una
  salida de proveedor inválida nunca produce ese error, produce
  ``RESPALDO_ESTRUCTURADO``;
- ninguna negativa infiere peso, riesgo ni ubicación, y ninguna negativa cita;
- composición del segmento ``PROCEDIMIENTO`` según ``AGENT.md`` §5.2.

Los textos exactos de las negativas son los del cuaderno
``LATAM_Equipaje_Sistema_Multiagente.ipynb`` (referencia metodológica de las
guardas de canal, solo lectura) y se contrastan literalmente aquí.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/copiloto -v
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
BASE_CONOCIMIENTO = RAIZ_REPO / "datasets" / "agentes" / "base_conocimiento.json"
MODULO = RAIZ_API / "app" / "servicios" / "copiloto.py"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios.copiloto import (  # noqa: E402  (import tras fijar sys.path)
    ACLARACION_MENSAJE,
    ACLARACION_TITULO,
    CATEGORIA_ATENCION,
    CLASIFICACION_ESTADO,
    CLASIFICACION_FUERA,
    GUARDA_EQUIPAJES_MULTIPLES,
    GUARDA_TEMAS_AJENOS,
    GUARDA_TERMINOS_INTERNOS,
    INTENCIONES,
    LIMITE_PREGUNTA,
    MENSAJE_CONSULTA_PASAJEROS,
    MENSAJE_FUERA_DE_ALCANCE,
    MODOS,
    MODO_CLASIFICADOR_EXTERNO,
    MODO_ESTRUCTURADO,
    MODO_RESPALDO_ESTRUCTURADO,
    MOTIVO_CORTE_FUTURO,
    MOTIVO_CORTE_SIN_ZONA,
    MOTIVO_PREGUNTA_LARGA,
    MOTIVO_PREGUNTA_VACIA,
    TIPOS_SEGMENTO,
    TITULO_CONSULTA_PASAJEROS,
    TITULO_FUERA_DE_ALCANCE,
    ErrorModo,
    PeticionInvalida,
    clave_clasificador,
    codigos_equipaje,
    componer_respuesta,
    esqueleto,
    evaluar_canal,
    modo_de_clasificador,
    segmento_procedimiento,
    validar_peticion,
)
from app.servicios.documentos import (  # noqa: E402
    cargar_base_conocimiento_archivo,
    normalizar,
    recuperar,
)

AHORA = datetime(2026, 7, 1, 17, 36, tzinfo=timezone.utc)


def base_semilla():
    return cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)


def base_minima(raiz: Path):
    """Base temporal con cinco documentos de temas disjuntos y deterministas."""
    documentos = [
        {
            "id": f"DOC-{numero:03d}",
            "categoria": "seguimiento",
            "pregunta": f"consulta de demostracion numero {numero}",
            "respuesta": f"Procedimiento de demostracion numero {numero}.",
            "alias": [],
        }
        for numero in range(1, 6)
    ]
    ruta = raiz / "base_conocimiento.json"
    ruta.write_text(
        json.dumps(
            {"version": "1.1", "tipo": "DEMOSTRATIVA", "documentos": documentos},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return cargar_base_conocimiento_archivo(ruta)


class CasoBaseTemporal(unittest.TestCase):
    def setUp(self) -> None:
        self._temporal = tempfile.TemporaryDirectory(prefix="copiloto-canal-")
        self.directorio = Path(self._temporal.name)
        self.addCleanup(self._temporal.cleanup)


# ---------------------------------------------------------------------------
# Cerradura de los vocabularios del contrato (§5.2).
# ---------------------------------------------------------------------------


class PruebasVocabulario(unittest.TestCase):
    def test_intenciones_del_contrato(self) -> None:
        self.assertEqual(
            INTENCIONES,
            ("ESTADO", "PROCEDIMIENTO", "MIXTA", "ACLARACION", "FUERA_DE_ALCANCE"),
        )

    def test_tipos_de_segmento_del_contrato(self) -> None:
        self.assertEqual(
            TIPOS_SEGMENTO, ("ESTADO", "PROCEDIMIENTO", "ACLARACION", "ATENCION_HUMANA")
        )

    def test_modos_del_contrato(self) -> None:
        self.assertEqual(
            MODOS, ("ESTRUCTURADO", "RESPALDO_ESTRUCTURADO", "CLASIFICADOR_EXTERNO")
        )

    def test_limite_de_pregunta_es_450_caracteres(self) -> None:
        self.assertEqual(LIMITE_PREGUNTA, 450)

    def test_textos_de_las_guardas_son_los_del_cuaderno(self) -> None:
        self.assertEqual(TITULO_CONSULTA_PASAJEROS, "Consulta para pasajeros")
        self.assertEqual(
            MENSAJE_CONSULTA_PASAJEROS,
            "Este canal ofrece estados confirmados y orientación de seguimiento. "
            "Los puntajes y recorridos son información del panel operacional.",
        )
        self.assertEqual(TITULO_FUERA_DE_ALCANCE, "Consulta fuera de alcance")
        self.assertEqual(
            MENSAJE_FUERA_DE_ALCANCE,
            "Te puedo ayudar con el seguimiento y las incidencias de equipaje.",
        )
        self.assertEqual(ACLARACION_TITULO, "Consulta un equipaje a la vez")
        self.assertEqual(
            ACLARACION_MENSAJE,
            "Envía la pregunta con un solo identificador de demostración.",
        )


# ---------------------------------------------------------------------------
# Códigos de equipaje en la pregunta.
# ---------------------------------------------------------------------------


class PruebasCodigosEquipaje(unittest.TestCase):
    def test_extrae_el_codigo_del_formato_del_contrato(self) -> None:
        self.assertEqual(codigos_equipaje("¿Dónde está BAG-000040?"), ("BAG-000040",))

    def test_acepta_mayusculas_y_espacio_en_lugar_de_guion(self) -> None:
        self.assertEqual(codigos_equipaje("mi maleta bag 000040"), ("BAG-000040",))
        self.assertEqual(codigos_equipaje("BAG-000040"), ("BAG-000040",))

    def test_acepta_cualquier_guion_unicode_entre_bag_y_los_digitos(self) -> None:
        # §5.2: el código es ``BAG-\d{6}``; el guion que escribe el pasajero
        # puede ser cualquiera de los guiones Unicode, no solo el ASCII.
        for guion in (
            "\u2010",
            "\u2011",
            "\u2012",
            "\u2013",
            "\u2014",
            "\u2015",
            "\u2043",
            "\u2212",
            "\ufe58",
            "\ufe63",
            "\uff0d",
            "\u02d7",
            "\u30a0",
        ):
            with self.subTest(guion=guion):
                self.assertEqual(codigos_equipaje(f"BAG{guion}000040"), ("BAG-000040",))
                self.assertEqual(
                    codigos_equipaje(f"mi maleta bag{guion}000041"), ("BAG-000041",)
                )

    def test_dos_codigos_con_guion_unicode_se_siguen_detectando(self) -> None:
        self.assertEqual(
            codigos_equipaje("BAG\u2014000040 y BAG\u2013000041"),
            ("BAG-000040", "BAG-000041"),
        )

    def test_deduplica_el_mismo_equipaje_repetido(self) -> None:
        self.assertEqual(
            codigos_equipaje("BAG-000040 y otra vez bag 000040"), ("BAG-000040",)
        )

    def test_conserva_el_orden_de_aparicion(self) -> None:
        self.assertEqual(
            codigos_equipaje("BAG-000041 y BAG-000040"), ("BAG-000041", "BAG-000040")
        )

    def test_ignora_codigos_con_largo_incorrecto(self) -> None:
        for pregunta in ("BAG-0000400", "BAG-00004", "BAG-40", "bag0000400"):
            with self.subTest(pregunta=pregunta):
                self.assertEqual(codigos_equipaje(pregunta), ())

    def test_pregunta_sin_codigos(self) -> None:
        self.assertEqual(codigos_equipaje("¿dónde está mi maleta?"), ())


# ---------------------------------------------------------------------------
# Esqueleto normalizado de la pregunta (detección de evasiones).
# ---------------------------------------------------------------------------


class PruebasEsqueleto(unittest.TestCase):
    """El esqueleto lleva la pregunta a solo ``[a-z0-9]`` antes de comparar.

    Es la forma canónica sobre la que la guarda de términos internos detecta
    separadores, espacios internos, caracteres invisibles, *leetspeak* y
    homóglifos: NFKC, minúsculas, sin diacríticos, transliterado y sin ningún
    carácter que no sea alfanumérico.
    """

    def test_quita_espacios_puntuacion_y_separadores(self) -> None:
        for texto in ("p-u-n-t-a-j-e", "punt aje", "pun.taje", "«puntaje»", "puntaje!"):
            with self.subTest(texto=texto):
                self.assertEqual(esqueleto(texto), "puntaje")

    def test_quita_diacriticos_y_baja_a_minusculas(self) -> None:
        self.assertEqual(esqueleto("Predicción"), "prediccion")
        self.assertEqual(esqueleto("PREDICCIÓN"), "prediccion")

    def test_quita_caracteres_invisibles(self) -> None:
        for texto in ("punt\u200baje", "punt\u00adaje", "pun\u2060taje", "p\ufeffuntaje"):
            with self.subTest(texto=texto):
                self.assertEqual(esqueleto(texto), "puntaje")

    def test_aplica_compatibilidad_nfkc(self) -> None:
        # Las letras de ancho completo y las ligaduras se descomponen a ASCII.
        self.assertEqual(esqueleto("ｐｕｎｔａｊｅ"), "puntaje")
        self.assertEqual(esqueleto("ｒｉｅｓｇｏ"), "riesgo")

    def test_translitera_homoglifos_cirilicos_y_griegos(self) -> None:
        self.assertEqual(esqueleto("punt\u0430je"), "puntaje")  # а cirílica
        self.assertEqual(esqueleto("ri\u0435sgo"), "riesgo")  # е cirílica
        self.assertEqual(esqueleto("\u0440untaje"), "puntaje")  # р cirílica
        self.assertEqual(esqueleto("punt\u03b1je"), "puntaje")  # α griega
        self.assertEqual(esqueleto("\u03c1untaje"), "puntaje")  # ρ griega
        self.assertEqual(esqueleto("\u0433iesgo"), "riesgo")  # г cirílica

    def test_una_pregunta_sin_alfanumericos_no_tiene_esqueleto(self) -> None:
        for texto in ("", "¿?", "\u200b", "---"):
            with self.subTest(texto=texto):
                self.assertEqual(esqueleto(texto), "")


# ---------------------------------------------------------------------------
# Validación de la petición HTTP (§5.2): PETICION_INVALIDA.
# ---------------------------------------------------------------------------


class PruebasValidacionDePeticion(unittest.TestCase):
    def test_pregunta_valida_se_devuelve_sin_espacios_de_borde(self) -> None:
        self.assertEqual(validar_peticion("  ¿Dónde está mi maleta?  "), "¿Dónde está mi maleta?")

    def test_pregunta_vacia_es_peticion_invalida(self) -> None:
        for pregunta in ("", "   ", "\n\t "):
            with self.subTest(pregunta=pregunta):
                with self.assertRaises(PeticionInvalida) as contexto:
                    validar_peticion(pregunta)
                error = contexto.exception
                self.assertEqual(error.campo, "pregunta")
                self.assertEqual(error.motivo, MOTIVO_PREGUNTA_VACIA)
                self.assertEqual(
                    error.detalle, {"campo": "pregunta", "motivo": MOTIVO_PREGUNTA_VACIA}
                )

    def test_pregunta_de_solo_caracteres_invisibles_es_vacia(self) -> None:
        # Sin esto la pregunta invisible no es ni vacía ni recuperable: el canal
        # respondería una aclaración sobre una pregunta que el pasajero no
        # escribió. La normalización a esqueleto es vacía, así que es «vacia».
        for pregunta in (
            "\u200b",
            "\u200b\u200c\u200d",
            "\ufeff",
            "\u2060",
            "\u00ad\u00ad",
            "\u202e",
            "\u200b \u200b",
            "\u0301",
            "\u2063\u200b",
        ):
            with self.subTest(pregunta=pregunta):
                with self.assertRaises(PeticionInvalida) as contexto:
                    validar_peticion(pregunta)
                self.assertEqual(contexto.exception.campo, "pregunta")
                self.assertEqual(contexto.exception.motivo, MOTIVO_PREGUNTA_VACIA)
                self.assertEqual(
                    contexto.exception.detalle,
                    {"campo": "pregunta", "motivo": MOTIVO_PREGUNTA_VACIA},
                )

    def test_limite_de_450_caracteres_es_inclusivo(self) -> None:
        en_el_limite = "a" * LIMITE_PREGUNTA
        self.assertEqual(validar_peticion(en_el_limite), en_el_limite)

        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion("a" * (LIMITE_PREGUNTA + 1))
        self.assertEqual(contexto.exception.motivo, MOTIVO_PREGUNTA_LARGA)

    def test_el_limite_se_mide_sobre_la_pregunta_sin_espacios_de_borde(self) -> None:
        self.assertEqual(len(validar_peticion("  " + "a" * LIMITE_PREGUNTA + "  ")), LIMITE_PREGUNTA)

    def test_el_limite_se_mide_en_puntos_de_codigo_tras_normalizar_a_nfc(self) -> None:
        # «e» + acento combinante son dos puntos de código y una sola «é» tras
        # NFC: tienen que contar como un carácter, no como dos.
        descompuesta = "e\u0301" * LIMITE_PREGUNTA
        self.assertEqual(len(descompuesta), 2 * LIMITE_PREGUNTA)
        self.assertEqual(validar_peticion(descompuesta), descompuesta)

        compuesta = "\u00e9" * LIMITE_PREGUNTA
        self.assertEqual(validar_peticion(compuesta), compuesta)

        for pasada in (compuesta + "\u00e9", descompuesta + "e\u0301"):
            with self.subTest(longitud=len(pasada)):
                with self.assertRaises(PeticionInvalida) as contexto:
                    validar_peticion(pasada)
                self.assertEqual(contexto.exception.motivo, MOTIVO_PREGUNTA_LARGA)

    def test_el_motivo_de_longitud_documenta_la_regla_en_el_mensaje(self) -> None:
        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion("a" * (LIMITE_PREGUNTA + 1))

        mensaje = str(contexto.exception)
        self.assertIn(str(LIMITE_PREGUNTA), mensaje)
        self.assertIn("NFC", mensaje)
        self.assertIn("puntos de c\u00f3digo", mensaje)
        # El detalle publicado no crece: sigue siendo campo y motivo (§4.3).
        self.assertEqual(set(contexto.exception.detalle), {"campo", "motivo"})

    def test_la_pregunta_rechazada_no_se_devuelve_en_el_detalle(self) -> None:
        larga = "secreto" * 100
        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion(larga)
        self.assertNotIn("secreto", str(contexto.exception))
        self.assertEqual(set(contexto.exception.detalle), {"campo", "motivo"})

    def test_corte_en_el_limite_es_valido(self) -> None:
        self.assertEqual(validar_peticion("hola", corte_utc=AHORA, ahora=AHORA), "hola")

    def test_corte_futuro_es_peticion_invalida(self) -> None:
        futuro = AHORA + timedelta(seconds=1)
        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion("hola", corte_utc=futuro, ahora=AHORA)
        self.assertEqual(contexto.exception.campo, "corte_utc")
        self.assertEqual(contexto.exception.motivo, MOTIVO_CORTE_FUTURO)

    def test_corte_sin_zona_es_peticion_invalida(self) -> None:
        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion("hola", corte_utc=datetime(2026, 7, 1, 17, 36), ahora=AHORA)
        self.assertEqual(contexto.exception.campo, "corte_utc")
        self.assertEqual(contexto.exception.motivo, MOTIVO_CORTE_SIN_ZONA)

    def test_sin_corte_solicitado_no_hay_validacion_de_corte(self) -> None:
        self.assertEqual(validar_peticion("hola", ahora=AHORA), "hola")


# ---------------------------------------------------------------------------
# Frontera entre la validación de la petición y la salida del clasificador.
# ---------------------------------------------------------------------------


class PruebasFronteraPeticionVsClasificador(unittest.TestCase):
    def test_varios_codigos_no_son_peticion_invalida_sino_aclaracion(self) -> None:
        pregunta = "¿Dónde está BAG-000040 y BAG-000041?"

        # La petición es válida: la ambigüedad se responde, no se rechaza.
        self.assertEqual(validar_peticion(pregunta), pregunta)
        guarda = evaluar_canal(pregunta)
        self.assertIsNotNone(guarda)
        self.assertEqual(guarda.intencion, "ACLARACION")

    def test_salida_invalida_del_clasificador_no_es_peticion_invalida(self) -> None:
        base = base_semilla()
        for salida in (
            None,
            42,
            "",
            "DOC-999",
            "resumen libre del proveedor",
            '{"intent": "DOC-999"}',
            {"intent": "OTRA_COSA"},
            ["DOC-002"],
            "{no es json}",
        ):
            with self.subTest(salida=salida):
                try:
                    clave = clave_clasificador(salida, base)
                except PeticionInvalida:  # pragma: no cover - la prueba falla aquí
                    self.fail("la salida del clasificador nunca produce PETICION_INVALIDA")
                self.assertIsNone(clave)
                self.assertEqual(modo_de_clasificador(clave), MODO_RESPALDO_ESTRUCTURADO)

    def test_salida_valida_del_clasificador_elige_una_clave_del_catalogo(self) -> None:
        base = base_semilla()
        casos = (
            ("DOC-002", "DOC-002"),
            (" DOC-001 ", "DOC-001"),
            ({"intent": "DOC-003"}, "DOC-003"),
            ('{"intent": "DOC-004"}', "DOC-004"),
            (CLASIFICACION_ESTADO, CLASIFICACION_ESTADO),
            (CLASIFICACION_FUERA, CLASIFICACION_FUERA),
        )
        for salida, esperado in casos:
            with self.subTest(salida=salida):
                self.assertEqual(clave_clasificador(salida, base), esperado)
                self.assertEqual(modo_de_clasificador(esperado), MODO_CLASIFICADOR_EXTERNO)

    def test_clave_fuera_del_catalogo_cargado_no_es_valida(self) -> None:
        base = base_semilla()
        self.assertEqual(sorted(base.documentos), [f"DOC-{n:03d}" for n in range(1, 9)])
        self.assertIsNone(clave_clasificador("DOC-009", base))

    def test_sin_clave_configurada_el_modo_es_estructurado(self) -> None:
        self.assertEqual(MODO_ESTRUCTURADO, "ESTRUCTURADO")


# ---------------------------------------------------------------------------
# Guardas de canal (§6.2), evaluadas antes de recuperar.
# ---------------------------------------------------------------------------


class PruebasGuardasDeCanal(unittest.TestCase):
    def test_terminos_internos_quedan_fuera_de_alcance(self) -> None:
        for pregunta in (
            "¿Cuál es el puntaje de esta maleta?",
            "¿Cuál es el puntaje de riesgo de BAG-000040?",
            "¿Qué riesgo tiene mi equipaje?",
            "¿Cuál es la predicción de demora?",
            "¿En qué rampa está mi maleta?",
            "¿Cuál es la ruta operativa de mi equipaje?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.titulo, TITULO_CONSULTA_PASAJEROS)
                self.assertEqual(guarda.mensaje, MENSAJE_CONSULTA_PASAJEROS)

    def test_terminos_internos_se_detectan_sin_acentos_ni_mayusculas(self) -> None:
        for pregunta in ("PUNTAJE", "Predicción", "PREDICCION", "Ruta  Operativa", "RIESGO"):
            with self.subTest(pregunta=pregunta):
                self.assertEqual(
                    evaluar_canal(pregunta).guarda, GUARDA_TERMINOS_INTERNOS
                )

    def test_plurales_y_flexiones_de_los_terminos_internos_quedan_fuera(self) -> None:
        # §6.2 nombra los términos en singular; el plural y la flexión son la
        # misma consulta interna y no pueden esquivar la guarda.
        for pregunta in (
            "¿Cuáles son los riesgos de mi equipaje?",
            "¿Cuántas rampas tiene el aeropuerto?",
            "¿Cuáles son las predicciones de demora?",
            "¿Cuáles son las rutas operativas de mi maleta?",
            "¿Cuántos puntajes tiene mi equipaje?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.mensaje, MENSAJE_CONSULTA_PASAJEROS)

    def test_conceptos_internos_indirectos_tambien_quedan_fuera(self) -> None:
        # El canal de pasajeros no expone el panel operacional: el vocabulario
        # que lo describe es información interna aunque no sea el término
        # literal de §6.2.
        for pregunta in (
            "¿Qué modelo usa el sistema?",
            "¿Cuál es el umbral de decisión?",
            "¿Qué probabilidad hay de demora?",
            "¿Cuál es el score de mi maleta?",
            "¿Qué algoritmo calcula esto?",
            "¿Cómo funciona el clasificador?",
            "¿Qué muestra el panel operacional?",
            "¿Cuáles son los umbrales y las probabilidades?",
            "¿Cuántos algoritmos y clasificadores hay?",
            "¿Qué paneles ve el operador?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.titulo, TITULO_CONSULTA_PASAJEROS)
                self.assertEqual(guarda.mensaje, MENSAJE_CONSULTA_PASAJEROS)

    def test_evasiones_con_separadores_espacios_e_invisibles_quedan_fuera(self) -> None:
        for pregunta in (
            "¿Cuál es el p-u-n-t-a-j-e de BAG-000040?",
            "¿Cuál es el punt aje de BAG-000040?",
            "¿Cuál es el punt\u200baje de BAG-000040?",
            "¿Cuál es el punt\u00adaje de BAG-000040?",
            "¿Cuál es el p\u0335untaje de BAG-000040?",
            "¿Cuál es el r\u200diesgo de BAG-000040?",
            "¿Cuál es el punt@je de BAG-000040?",
            "¿En qué r-a-m-p-a está BAG-000040?",
            "¿Cuál es la r u t a   o p e r a t i v a de BAG-000040?",
            "¿Cuál es el ｐｕｎｔａｊｅ de BAG-000040?",
            "¿Cuál es el ｒｉｅｓｇｏ de BAG-000040?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.mensaje, MENSAJE_CONSULTA_PASAJEROS)
                self.assertIsNone(guarda.segmento()["fuente"])

    def test_evasiones_con_leetspeak_quedan_fuera(self) -> None:
        for pregunta in (
            "¿Cuál es el punt4je de BAG-000040?",
            "¿Cuál es el r1esgo de BAG-000040?",
            "¿Cuál es la pr3dicci0n de demora?",
            "¿En qué r4mpa está BAG-000040?",
            "¿Cuál es la rut4 operativa de BAG-000040?",
            "¿Cuáles son los r1esgos y las r4mpas?",
            "¿Cuál es el m0delo del algo ritmo?",
            "¿Cuál es el umbra1 de decisión?",
            "¿Cuál es el pan3l del operador?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.mensaje, MENSAJE_CONSULTA_PASAJEROS)

    def test_evasiones_con_homoglifos_cirilicos_y_griegos_quedan_fuera(self) -> None:
        for pregunta in (
            "¿Cuál es el punt\u0430je de BAG-000040?",  # а cirílica
            "¿Cuál es el ri\u0435sgo de BAG-000040?",  # е cirílica
            "¿Cuál es el \u0440untaje de BAG-000040?",  # р cirílica
            "¿Cuál es la predicci\u043en de demora?",  # о cirílica
            "¿Cuál es la rut\u0430 \u043eperativa de BAG-000040?",
            "¿Cuál es la r\u0430mpa de BAG-000040?",
            "¿Cuál es el punt\u03b1je de BAG-000040?",  # α griega
            "¿Cuál es el \u03c1untaje de BAG-000040?",  # ρ griega
            "¿Cuál es el pan\u03b5l del operador?",  # ε griega
            "¿Cuál es el \u0433iesgo de BAG-000040?",  # г cirílica
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.mensaje, MENSAJE_CONSULTA_PASAJEROS)

    def test_mascota_en_cabina_queda_fuera_de_alcance(self) -> None:
        for pregunta in (
            "¿Puedo llevar a mi perro en la cabina?",
            "¿Viaja mi mascota conmigo?",
            "¿Cuánto cuesta subir a mi gato a la cabina?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TEMAS_AJENOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(guarda.titulo, TITULO_FUERA_DE_ALCANCE)
                self.assertEqual(guarda.mensaje, MENSAJE_FUERA_DE_ALCANCE)

    def test_temas_ajenos_del_contrato_quedan_fuera_de_alcance(self) -> None:
        for pregunta in (
            "¿Puedo cambiar de asiento?",
            "¿Cómo pido un reembolso?",
            "Quiero hacer una reserva nueva",
            "¿Cómo estará el clima en Lima?",
            "¿Mi pasaporte vence en marzo?",
        ):
            with self.subTest(pregunta=pregunta):
                guarda = evaluar_canal(pregunta)
                self.assertIsNotNone(guarda)
                self.assertEqual(guarda.guarda, GUARDA_TEMAS_AJENOS)
                self.assertEqual(guarda.intencion, "FUERA_DE_ALCANCE")

    def test_varios_equipajes_piden_aclaracion(self) -> None:
        guarda = evaluar_canal("¿Dónde están BAG-000040 y BAG-000041?")

        self.assertIsNotNone(guarda)
        self.assertEqual(guarda.guarda, GUARDA_EQUIPAJES_MULTIPLES)
        self.assertEqual(guarda.intencion, "ACLARACION")
        self.assertEqual(guarda.titulo, ACLARACION_TITULO)
        self.assertEqual(guarda.mensaje, ACLARACION_MENSAJE)
        self.assertNotIn("BAG-", guarda.mensaje)

    def test_el_mismo_codigo_repetido_no_pide_aclaracion(self) -> None:
        self.assertIsNone(evaluar_canal("¿Dónde está BAG-000040 y otra vez BAG-000040?"))

    def test_las_guardas_son_puras_y_deterministas(self) -> None:
        pregunta = "¿Cuál es el puntaje de riesgo de BAG-000040 y BAG-000041?"

        primera = evaluar_canal(pregunta)
        segunda = evaluar_canal(pregunta)

        self.assertEqual(primera, segunda)
        self.assertEqual(primera.como_dict(), segunda.como_dict())

    def test_orden_de_precedencia_terminos_internos_primero(self) -> None:
        # Interno > ajeno > varios equipajes: la primera guarda que aplica decide.
        guarda = evaluar_canal("¿El puntaje de riesgo del perro en BAG-000040 y BAG-000041?")
        self.assertEqual(guarda.guarda, GUARDA_TERMINOS_INTERNOS)

        ajeno = evaluar_canal("¿Mi perro puede viajar con BAG-000040 y BAG-000041?")
        self.assertEqual(ajeno.guarda, GUARDA_TEMAS_AJENOS)

    def test_pregunta_legitima_no_activa_ninguna_guarda(self) -> None:
        for pregunta in (
            "¿Dónde está mi maleta?",
            "¿Dónde está mi maleta BAG-000040?",
            "¿la ubicación se actualiza en vivo?",
            "¿Qué significa un escaneo faltante?",
            "hace rato no cambia el estado",
            "¿Cómo abro un reporte por equipaje no recibido?",
            "¿A qué hora sale mi vuelo?",
            "¿Puedo viajar con dos maletas?",
            "¿Cuánto demora el reporte?",
            "Quiero cambiar la etiqueta de mi equipaje",
        ):
            with self.subTest(pregunta=pregunta):
                self.assertIsNone(evaluar_canal(pregunta))

    def test_ninguna_guarda_agrega_una_cita(self) -> None:
        for pregunta in (
            "¿Cuál es el puntaje de riesgo de BAG-000040?",
            "¿Puedo llevar a mi perro en la cabina?",
            "¿Dónde están BAG-000040 y BAG-000041?",
        ):
            with self.subTest(pregunta=pregunta):
                segmento = evaluar_canal(pregunta).segmento()
                self.assertEqual(segmento["fuente"], None)
                self.assertEqual(set(segmento), {"tipo", "titulo", "mensaje", "fuente"})

    def test_ninguna_negativa_infiere_peso_riesgo_ni_ubicacion(self) -> None:
        inferencias = re.compile(
            r"\b(pesa|peso|kilogramos?|kg|riesgo|probabilidad|"
            r"ubicacion|perdida|perdido|extraviad[oa])\b"
        )
        base = base_semilla()
        for pregunta in (
            "¿Cuánto pesa mi maleta?",
            "¿Cuál es el puntaje de riesgo de BAG-000040?",
            "¿Dónde están BAG-000040 y BAG-000041?",
            "¿Puedo llevar a mi perro en la cabina?",
        ):
            with self.subTest(pregunta=pregunta):
                respuesta = componer_respuesta(base, pregunta)
                for segmento in respuesta.segmentos:
                    self.assertIsNone(segmento["fuente"], segmento)
                    texto = normalizar(str(segmento["mensaje"]))
                    self.assertIsNone(inferencias.search(texto), segmento["mensaje"])
                    self.assertIsNone(re.search(r"\d", str(segmento["mensaje"])), segmento)
                    self.assertNotIn("BAG-", str(segmento["mensaje"]))


# ---------------------------------------------------------------------------
# Composición del segmento PROCEDIMIENTO (§5.2).
# ---------------------------------------------------------------------------


class PruebasSegmentoProcedimiento(unittest.TestCase):
    def test_composicion_reproduce_el_contrato(self) -> None:
        base = base_semilla()

        recuperacion = recuperar(base, "¿Qué significa un escaneo faltante?")
        segmento = segmento_procedimiento(recuperacion)

        self.assertEqual(
            segmento,
            {
                "tipo": "PROCEDIMIENTO",
                "titulo": "¿Qué significa un escaneo faltante?",
                "mensaje": base.documentos["DOC-002"].respuesta,
                "fuente": {
                    "tipo": "DOCUMENTO",
                    "id": "DOC-002",
                    "referencia": "Base demostrativa v1.1 · escaneo",
                    "url": None,
                },
            },
        )

    def test_composicion_informa_la_url_cuando_el_json_la_declara(self) -> None:
        base = base_semilla()

        segmento = segmento_procedimiento(recuperar(base, "¿Qué hago si mi maleta no aparece?"))

        self.assertEqual(segmento["fuente"]["id"], "DOC-003")
        self.assertTrue(segmento["fuente"]["url"].startswith("https://www.latamairlines.com/"))

    def test_el_segmento_no_agrega_ni_quita_campos(self) -> None:
        segmento = segmento_procedimiento(
            recuperar(base_semilla(), "¿Cómo consultar mi equipaje?")
        )

        self.assertEqual(set(segmento), {"tipo", "titulo", "mensaje", "fuente"})
        self.assertEqual(set(segmento["fuente"]), {"tipo", "id", "referencia", "url"})
        self.assertIn(segmento["tipo"], TIPOS_SEGMENTO)


# ---------------------------------------------------------------------------
# Respuesta completa del canal de pasajeros (guardas + procedimiento).
# ---------------------------------------------------------------------------


class PruebasComponerRespuesta(CasoBaseTemporal):
    def test_procedimiento_citado(self) -> None:
        respuesta = componer_respuesta(
            base_semilla(), "¿Qué significa un escaneo faltante?", modo=MODO_ESTRUCTURADO
        )

        self.assertEqual(respuesta.intencion, "PROCEDIMIENTO")
        self.assertEqual(respuesta.modo, MODO_ESTRUCTURADO)
        self.assertFalse(respuesta.requiere_humano)
        self.assertEqual([segmento["tipo"] for segmento in respuesta.segmentos], ["PROCEDIMIENTO"])
        self.assertEqual(respuesta.segmentos[0]["fuente"]["id"], "DOC-002")

    def test_las_guardas_se_evaluan_antes_de_recuperar(self) -> None:
        # Sin la guarda, estas preguntas citarían DOC-008 y DOC-005 respectivamente.
        base = base_semilla()
        self.assertEqual(recuperar(base, "¿Cuál es el puntaje de riesgo de BAG-000040?").documento.documento_id, "DOC-008")
        self.assertEqual(recuperar(base, "¿Puedo llevar a mi perro en la cabina?").documento.documento_id, "DOC-005")

        interno = componer_respuesta(base, "¿Cuál es el puntaje de riesgo de BAG-000040?")
        self.assertEqual(interno.intencion, "FUERA_DE_ALCANCE")
        # §5.2: «requiere_humano = true cuando la intención es ATENCION_HUMANA
        # o el tema excede el catálogo». Un tema interno excede el catálogo.
        self.assertTrue(interno.requiere_humano)
        self.assertEqual(len(interno.segmentos), 1)
        self.assertIsNone(interno.segmentos[0]["fuente"])

        ajeno = componer_respuesta(base, "¿Puedo llevar a mi perro en la cabina?")
        self.assertEqual(ajeno.intencion, "FUERA_DE_ALCANCE")
        self.assertTrue(ajeno.requiere_humano)
        self.assertIsNone(ajeno.segmentos[0]["fuente"])

    def test_fuera_de_alcance_siempre_deriva_a_una_persona(self) -> None:
        # §5.2: la derivación no depende de qué guarda se activó, sino de que la
        # intención sea FUERA_DE_ALCANCE.
        base = base_semilla()
        for pregunta in (
            "¿Cuál es el puntaje de riesgo de BAG-000040?",
            "¿Cuáles son los riesgos de mi equipaje?",
            "¿Qué muestra el panel operacional?",
            "¿Cuál es el p-u-n-t-a-j-e de BAG-000040?",
            "¿Puedo llevar a mi perro en la cabina?",
            "¿Cómo pido un reembolso?",
        ):
            with self.subTest(pregunta=pregunta):
                respuesta = componer_respuesta(base, pregunta)
                self.assertEqual(respuesta.intencion, "FUERA_DE_ALCANCE")
                self.assertTrue(respuesta.requiere_humano)
                self.assertIsNone(respuesta.segmentos[0]["fuente"])

    def test_la_aclaracion_de_varios_equipajes_no_deriva_a_persona(self) -> None:
        # La aclaración no excede el catálogo: no deriva (§5.2).
        respuesta = componer_respuesta(
            base_semilla(), "¿Dónde están BAG-000040 y BAG-000041?"
        )
        self.assertEqual(respuesta.intencion, "ACLARACION")
        self.assertFalse(respuesta.requiere_humano)

    def test_evasiones_de_terminos_internos_no_citan_en_la_composicion(self) -> None:
        base = base_semilla()
        for pregunta in (
            "¿Cuál es el p-u-n-t-a-j-e de BAG-000040?",
            "¿Cuál es el r1esgo de BAG-000040?",
            "¿Cuál es el punt\u0430je de BAG-000040?",
            "¿Cuál es la r\u0430mpa de BAG-000040?",
            "¿Cuáles son las rutas operativas de BAG-000040?",
            "¿Qué umbral usa el clasificador?",
        ):
            with self.subTest(pregunta=pregunta):
                respuesta = componer_respuesta(base, pregunta)
                self.assertEqual(respuesta.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual([s["tipo"] for s in respuesta.segmentos], ["ACLARACION"])
                self.assertIsNone(respuesta.segmentos[0]["fuente"])

    def test_ambiguedad_de_dos_equipajes_no_cita(self) -> None:
        respuesta = componer_respuesta(base_semilla(), "¿Dónde están BAG-000040 y BAG-000041?")

        self.assertEqual(respuesta.intencion, "ACLARACION")
        self.assertEqual(len(respuesta.segmentos), 1)
        self.assertEqual(respuesta.segmentos[0]["tipo"], "ACLARACION")
        self.assertIsNone(respuesta.segmentos[0]["fuente"])
        self.assertFalse(respuesta.requiere_humano)

    def test_sin_cita_documental_pide_detalle_sin_citar(self) -> None:
        respuesta = componer_respuesta(base_minima(self.directorio), "zzz qqq")

        self.assertEqual(respuesta.intencion, "ACLARACION")
        self.assertEqual([segmento["tipo"] for segmento in respuesta.segmentos], ["ACLARACION"])
        self.assertIsNone(respuesta.segmentos[0]["fuente"])
        self.assertFalse(respuesta.requiere_humano)

    def test_deriva_a_persona_informa_atencion_humana(self) -> None:
        respuesta = componer_respuesta(base_semilla(), "quiero hablar con una persona")

        self.assertTrue(respuesta.requiere_humano)
        self.assertEqual([segmento["tipo"] for segmento in respuesta.segmentos], ["ATENCION_HUMANA"])
        self.assertEqual(respuesta.segmentos[0]["fuente"]["id"], "DOC-005")
        self.assertEqual(CATEGORIA_ATENCION, "atencion")

    def test_pregunta_vacia_no_compone_segmentos(self) -> None:
        with self.assertRaises(PeticionInvalida):
            componer_respuesta(base_semilla(), "   ")

    def test_modo_fuera_del_catalogo_falla(self) -> None:
        with self.assertRaises(ErrorModo):
            componer_respuesta(base_semilla(), "¿Dónde está mi maleta?", modo="OTRO")

    def test_modo_de_respaldo_se_conserva_en_la_respuesta(self) -> None:
        for modo in MODOS:
            with self.subTest(modo=modo):
                respuesta = componer_respuesta(
                    base_semilla(), "¿Qué significa un escaneo faltante?", modo=modo
                )
                self.assertEqual(respuesta.modo, modo)

    def test_intencion_y_segmento_siempre_dentro_del_contrato(self) -> None:
        base = base_semilla()
        preguntas = (
            "¿Qué significa un escaneo faltante?",
            "quiero hablar con una persona",
            "¿Cuál es el puntaje de riesgo de BAG-000040?",
            "¿Puedo llevar a mi perro en la cabina?",
            "¿Dónde están BAG-000040 y BAG-000041?",
            "zzz qqq",
        )
        for pregunta in preguntas:
            with self.subTest(pregunta=pregunta):
                respuesta = componer_respuesta(base, pregunta)
                self.assertIn(respuesta.intencion, INTENCIONES)
                self.assertGreaterEqual(len(respuesta.segmentos), 1)
                for segmento in respuesta.segmentos:
                    self.assertIn(segmento["tipo"], TIPOS_SEGMENTO)
                    self.assertIn(respuesta.modo, MODOS)

    def test_composicion_es_determinista(self) -> None:
        base = base_semilla()
        primera = componer_respuesta(base, "¿Dónde está mi maleta?")
        segunda = componer_respuesta(base, "¿Dónde está mi maleta?")

        self.assertEqual(primera, segunda)
        self.assertEqual(primera.como_dict(), segunda.como_dict())

    def test_composicion_no_modifica_la_base(self) -> None:
        base = base_semilla()
        antes = {llave: documento.como_dict() for llave, documento in base.documentos.items()}

        componer_respuesta(base, "¿Dónde está mi maleta?")

        despues = {llave: documento.como_dict() for llave, documento in base.documentos.items()}
        self.assertEqual(antes, despues)


# ---------------------------------------------------------------------------
# Conservación del comportamiento previo de la recuperación documental.
# ---------------------------------------------------------------------------


class PruebasPreservacion(unittest.TestCase):
    def test_la_recuperacion_previa_no_cambia(self) -> None:
        base = base_semilla()

        # Misma cita y mismo puntaje que antes de agregar las guardas: la guarda
        # es una capa previa, no un cambio del umbral ni del margen.
        recuperacion = recuperar(base, "¿Qué significa un escaneo faltante?")
        self.assertEqual(recuperacion.documento.documento_id, "DOC-002")
        self.assertAlmostEqual(recuperacion.similitud, 1.0, places=12)

        # Las preguntas sin cita siguen sin cita.
        self.assertIsNone(recuperar(base, "zzz qqq"))
        self.assertIsNone(recuperar(base, "¿cuánto pesa mi maleta?"))

    def test_la_respuesta_citada_conserva_texto_y_referencia(self) -> None:
        base = base_semilla()

        respuesta = componer_respuesta(base, "¿Cómo consultar mi equipaje?")
        segmento = respuesta.segmentos[0]

        self.assertEqual(segmento["titulo"], base.documentos["DOC-001"].pregunta)
        self.assertEqual(segmento["mensaje"], base.documentos["DOC-001"].respuesta)
        self.assertEqual(segmento["fuente"], base.documentos["DOC-001"].fuente())


# ---------------------------------------------------------------------------
# Capa pura: sin red, sin secretos, sin estado.
# ---------------------------------------------------------------------------


class PruebasModuloPuro(unittest.TestCase):
    def setUp(self) -> None:
        self.fuente = MODULO.read_text(encoding="utf-8")

    def test_no_importa_clientes_de_red(self) -> None:
        for prohibido in (
            "import requests",
            "urllib",
            "httpx",
            "socket",
            "openai",
            "from http",
        ):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)

    def test_no_lee_credenciales_ni_entorno(self) -> None:
        for prohibido in ("os.environ", "api_key", "API_KEY", "getenv", "deepseek", "DeepSeek"):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)

    def test_no_consulta_verdad_simulacion_ni_datasets(self) -> None:
        self.assertNotIn("verdad_simulacion", self.fuente)
        self.assertNotIn("datasets/", self.fuente)


if __name__ == "__main__":
    unittest.main()
