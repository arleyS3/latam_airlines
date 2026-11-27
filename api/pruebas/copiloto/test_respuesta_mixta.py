#!/usr/bin/env python3
"""Pruebas de la respuesta mixta del Copiloto (T12 · S8 · ``AGENT.md`` §5.2/§6.2).

Cubren la capa **pura** que ensambla, en un solo sobre, el segmento ``ESTADO``
—construido a partir de un ``EstadoEquipaje`` **ya autorizado y ya proyectado**
al corte— con el segmento documental ``PROCEDIMIENTO``/``ATENCION_HUMANA`` que
devuelve la recuperación TF-IDF existente, sin tocar las guardas de canal de
§6.2:

- reutiliza las guardas de canal y la recuperación documental ya probadas: una
  pregunta bloqueada no cita y no agrega ``ESTADO``; la negativa segura viaja
  **sin fuente**; las evasiones de los términos internos —separadores, espacios
  internos, caracteres invisibles, *leetspeak*, homóglifos y plurales— y los
  conceptos internos indirectos (``modelo``, ``umbral``, ``probabilidad``,
  ``score``, ``algoritmo``, ``clasificador``, ``panel``) también se rechazan;
- ``requiere_humano`` es ``true`` con ``intencion`` ``FUERA_DE_ALCANCE`` (§5.2:
  «requiere_humano = true cuando la intención es ATENCION_HUMANA o el tema excede
  el catálogo»), tanto si el tema es interno como si es ajeno;
- orden de segmentos: ``ESTADO`` primero y después ``PROCEDIMIENTO`` o
  ``ATENCION_HUMANA``, solo cuando la recuperación aporta una cita defendible;
- ``intencion`` ``ESTADO``, ``PROCEDIMIENTO`` o ``MIXTA`` según los segmentos, y
  ``requiere_humano`` solo con la derivación a persona;
- sin lecturas al corte ⇒ título «Actualización pendiente» y mensaje que **no**
  afirma pérdida (§6.2); sin lectura no hay fuente que citar;
- nunca se cita un escaneo posterior al corte;
- el caso histórico ``BAG-000040`` al corte ``2026-07-01T17:36:00Z`` se toma de
  ``api/pruebas/paridad/fixtures.json`` (proyección commiteada de T09) y su
  segmento ``ESTADO`` reproduce **literalmente** el ejemplo de §5.2, con el
  ``nombre_zona`` real de ``datasets/busqueda/nodos.csv``; la cita documental usa
  el texto real de ``datasets/agentes/base_conocimiento.json``, nunca un texto
  fabricado por la prueba;
- el segmento ``ESTADO`` habla en lenguaje corriente: nombra la zona por su
  ``nombre_zona`` y traduce el tipo de evento (§5.2), y nunca publica el
  ``nodo_id``, el código del equipaje ni el código interno del evento;
- sin catálogo de zonas a mano la frase degrada a ciudad e instante, jamás al
  identificador del nodo (§2: nada que el pasajero no pueda entender);
- ``con_zonas`` fija ese segmento con el catálogo que la transacción del
  repositorio leyó: no recompone los demás segmentos ni cambia las claves de
  ``datos``;
- frontera pública de §5.2: dos códigos ``BAG-`` **distintos** ⇒
  ``PETICION_INVALIDA`` (el router la traduce a 400) con precedencia sobre la
  guarda ``ACLARACION`` de §6.2, que **no** se modifica; repetir el mismo código
  no es ambigüedad;
- un equipaje por consulta: si la petición o la pregunta señalan otro equipaje,
  la capa falla de forma explícita en vez de responder con el estado ajeno (no
  hay búsqueda implícita de un equipaje distinto);
- capa pura: sin red, sin credenciales, sin base de datos y sin estado mutable;
- conservación: sin ``EstadoEquipaje`` el resultado de la composición mixta es
  el de la composición documental previa (misma intención, segmentos, modo y
  ``requiere_humano``), y la proyección de estado de T11 no cambia.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/copiloto -v
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
BASE_CONOCIMIENTO = RAIZ_REPO / "datasets" / "agentes" / "base_conocimiento.json"
#: Catálogo de zonas de la semilla (solo lectura): ``nodo_id`` ⇒ ``nombre_zona``.
NODOS = RAIZ_REPO / "datasets" / "busqueda" / "nodos.csv"
FIXTURES = Path(__file__).resolve().parents[1] / "paridad" / "fixtures.json"
MODULO = RAIZ_API / "app" / "servicios" / "copiloto_estado.py"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios.copiloto import (  # noqa: E402  (import tras fijar sys.path)
    MODOS,
    LIMITE_PREGUNTA,
    ErrorModo,
    PeticionInvalida,
    componer_respuesta,
    evaluar_canal,
    validar_peticion,
)
from app.servicios.copiloto_estado import (  # noqa: E402
    CIUDADES_POR_AEROPUERTO,
    ETIQUETAS_POR_TIPO_EVENTO,
    MOTIVO_EQUIPAJES_MULTIPLES,
    TITULO_ACTUALIZACION_PENDIENTE,
    ErrorComposicion,
    componer_respuesta_mixta,
    con_zonas,
    segmento_estado,
    validar_peticion_publica,
)
from app.servicios.documentos import cargar_base_conocimiento_archivo, recuperar  # noqa: E402
from app.servicios.estado import EstadoEquipaje, Escaneo, Incidencia  # noqa: E402

AHORA = datetime(2026, 7, 1, 17, 36, tzinfo=timezone.utc)
CORTE_HISTORICO = "2026-07-01T17:36:00Z"

#: Afirmaciones de pérdida que el canal de pasajeros nunca emite (§2, §6.2).
AFIRMACIONES_DE_PERDIDA = ("perdida", "perdido", "pérdida", "extraviad")

#: Escaneo del caso histórico (fixtures.json · proyeccion_api.equipajes).
EVENTO_HISTORICO = "EVT-0000226"


def _fixtures() -> dict:
    with FIXTURES.open(encoding="utf-8") as archivo:
        return json.load(archivo)


def base_semilla():
    return cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)


def zonas_reales() -> dict[str, str]:
    """``nodo_id`` → ``nombre_zona`` de la semilla, sin BOM y en solo lectura."""
    with NODOS.open(encoding="utf-8-sig", newline="") as archivo:
        return {fila["nodo_id"]: fila["nombre_zona"] for fila in csv.DictReader(archivo)}


def base_minima(raiz: Path):
    """Base temporal con cinco documentos de temas disjuntos y deterministas.

    Sirve para el caso «solo estado»: ninguna de sus frases se parece a la
    pregunta, así que la recuperación no cita y el segmento documental no
    aparece.
    """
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


def _estado(crudo: dict) -> EstadoEquipaje:
    """Reconstruye el ``EstadoEquipaje`` ya proyectado desde el fixture de T09."""

    def escaneo(fila: dict) -> Escaneo:
        return Escaneo(
            evento_id=fila["evento_id"],
            tipo_evento=fila["tipo_evento"],
            nodo_id=fila["nodo_id"],
            aeropuerto=fila["aeropuerto"],
            fecha_hora_utc=fila["fecha_hora_utc"],
            tecnologia=fila["tecnologia"],
        )

    incidencia_cruda = crudo["incidencia"]
    return EstadoEquipaje(
        equipaje_id=crudo["equipaje_id"],
        vuelo_id=crudo["vuelo_id"],
        corte_utc=crudo["corte_utc"],
        ultimo_escaneo=escaneo(crudo["ultimo_escaneo"]) if crudo["ultimo_escaneo"] else None,
        historial=tuple(escaneo(fila) for fila in crudo["historial"]),
        incidencia=(
            Incidencia(
                incidencia_id=incidencia_cruda["incidencia_id"],
                tipo_incidencia=incidencia_cruda["tipo_incidencia"],
                estado_incidencia=incidencia_cruda["estado_incidencia"],
                fecha_reporte_utc=incidencia_cruda["fecha_reporte_utc"],
            )
            if incidencia_cruda
            else None
        ),
    )


def estado_historico() -> EstadoEquipaje:
    """``BAG-000040`` al corte ``2026-07-01T17:36:00Z``, tal como lo fijó T09."""
    equipajes = _fixtures()["proyeccion_api"]["equipajes"]
    for equipaje in equipajes:
        if equipaje["equipaje_id"] == "BAG-000040" and equipaje["corte_utc"] == CORTE_HISTORICO:
            return _estado(equipaje["esperado"])
    raise AssertionError("el fixture no trae BAG-000040 al corte documentado")


def estado_con_tipo(tipo_evento: str) -> EstadoEquipaje:
    """El caso histórico con una única lectura del ``tipo_evento`` pedido."""
    escaneo = Escaneo(
        evento_id=EVENTO_HISTORICO,
        tipo_evento=tipo_evento,
        nodo_id="SCL01",
        aeropuerto="SCL",
        fecha_hora_utc="2026-07-01T17:16:00Z",
        tecnologia="QR",
    )
    return EstadoEquipaje(
        equipaje_id="BAG-000040",
        vuelo_id="VUE-0001",
        corte_utc=CORTE_HISTORICO,
        ultimo_escaneo=escaneo,
        historial=(escaneo,),
        incidencia=None,
    )


def estado_sin_lecturas() -> EstadoEquipaje:
    """Proyección válida del mismo equipaje: todavía no hay lecturas al corte."""
    return EstadoEquipaje(
        equipaje_id="BAG-000040",
        vuelo_id="VUE-0001",
        corte_utc=CORTE_HISTORICO,
        ultimo_escaneo=None,
        historial=(),
        incidencia=None,
    )


def estado_posterior_al_corte() -> EstadoEquipaje:
    """Proyección inconsistente: cita un escaneo posterior al corte."""
    historico = estado_historico()
    return EstadoEquipaje(
        equipaje_id=historico.equipaje_id,
        vuelo_id=historico.vuelo_id,
        corte_utc="2026-07-01T17:10:00Z",
        ultimo_escaneo=historico.ultimo_escaneo,
        historial=historico.historial,
        incidencia=None,
    )


# ---------------------------------------------------------------------------
# Segmento ESTADO del caso histórico (§5.2).
# ---------------------------------------------------------------------------


class PruebasSegmentoEstado(unittest.TestCase):
    def test_reproduce_el_ejemplo_del_contrato(self) -> None:
        self.assertEqual(
            segmento_estado(estado_historico(), zonas_reales()),
            {
                "tipo": "ESTADO",
                "titulo": "Equipaje recibido",
                "mensaje": (
                    "Última lectura confirmada: check-in en Recepción, "
                    "Santiago, 01/07/2026 17:16 UTC."
                ),
                "fuente": {
                    "tipo": "ESCANEO",
                    "id": EVENTO_HISTORICO,
                    "referencia": "Check-in · Recepción",
                    "url": None,
                },
            },
        )

    def test_la_frase_no_publica_codigos_internos(self) -> None:
        segmento = segmento_estado(estado_historico(), zonas_reales())
        frase = f"{segmento['mensaje']} {segmento['fuente']['referencia']}"
        self.assertIn("Recepción", segmento["mensaje"])
        self.assertIn("Santiago", segmento["mensaje"])
        for codigo in ("SCL01", "CHECKIN", EVENTO_HISTORICO, "BAG-000040"):
            with self.subTest(codigo=codigo):
                self.assertNotIn(codigo, frase)
        # La trazabilidad del escaneo citado sigue viajando en ``fuente.id`` (§5.2).
        self.assertEqual(segmento["fuente"]["id"], EVENTO_HISTORICO)

    def test_traduce_cada_tipo_de_evento_a_lenguaje_corriente(self) -> None:
        esperado = {
            "CHECKIN": "check-in",
            "CLASIFICACION_ORIGEN": "clasificación en origen",
            "CARGA_CONFIRMADA": "carga en el avión",
            "DESCARGA_CONFIRMADA": "descarga",
            "CLASIFICACION_DESTINO": "clasificación en destino",
            "INGRESO_FAJA": "entrega en faja",
        }
        self.assertEqual(dict(ETIQUETAS_POR_TIPO_EVENTO), esperado)
        for tipo_evento, etiqueta in esperado.items():
            with self.subTest(tipo_evento=tipo_evento):
                segmento = segmento_estado(estado_con_tipo(tipo_evento), zonas_reales())
                self.assertEqual(
                    segmento["mensaje"],
                    f"Última lectura confirmada: {etiqueta} en Recepción, "
                    "Santiago, 01/07/2026 17:16 UTC.",
                )
                self.assertEqual(
                    segmento["fuente"]["referencia"],
                    f"{etiqueta.capitalize()} · Recepción",
                )

    def test_la_ciudad_acompana_al_aeropuerto_de_la_lectura(self) -> None:
        self.assertEqual(dict(CIUDADES_POR_AEROPUERTO), {"SCL": "Santiago", "LIM": "Lima"})
        escaneo = Escaneo(
            evento_id=EVENTO_HISTORICO,
            tipo_evento="INGRESO_FAJA",
            nodo_id="LIM06",
            aeropuerto="LIM",
            fecha_hora_utc="2026-07-01T17:16:00Z",
            tecnologia="BLE",
        )
        estado = EstadoEquipaje(
            equipaje_id="BAG-000040",
            vuelo_id="VUE-0001",
            corte_utc=CORTE_HISTORICO,
            ultimo_escaneo=escaneo,
            historial=(escaneo,),
            incidencia=None,
        )
        segmento = segmento_estado(estado, zonas_reales())
        self.assertEqual(
            segmento["mensaje"],
            "Última lectura confirmada: entrega en faja en Faja de entrega, "
            "Lima, 01/07/2026 17:16 UTC.",
        )

    def test_sin_catalogo_de_zonas_no_se_inventa_ni_se_filtra_el_nodo(self) -> None:
        segmento = segmento_estado(estado_historico())
        self.assertEqual(
            segmento["mensaje"],
            "Última lectura confirmada: check-in en Santiago, 01/07/2026 17:16 UTC.",
        )
        self.assertEqual(segmento["fuente"]["referencia"], "Check-in")
        self.assertNotIn("SCL01", json.dumps(segmento, ensure_ascii=False))

    def test_cita_solo_el_escaneo_visible_al_corte(self) -> None:
        estado = estado_historico()
        # El corte documentado deja un solo evento confirmado en el historial.
        self.assertEqual([evento.evento_id for evento in estado.historial], [EVENTO_HISTORICO])

        segmento = segmento_estado(estado)
        self.assertEqual(segmento["fuente"]["id"], EVENTO_HISTORICO)
        self.assertNotIn("EVT-0000227", json.dumps(segmento, ensure_ascii=False))

    def test_no_agrega_ni_quita_campos(self) -> None:
        segmento = segmento_estado(estado_historico())
        self.assertEqual(set(segmento), {"tipo", "titulo", "mensaje", "fuente"})
        self.assertEqual(set(segmento["fuente"]), {"tipo", "id", "referencia", "url"})

    def test_sin_lecturas_es_actualizacion_pendiente_sin_fuente(self) -> None:
        segmento = segmento_estado(estado_sin_lecturas())

        self.assertEqual(segmento["tipo"], "ESTADO")
        self.assertEqual(segmento["titulo"], TITULO_ACTUALIZACION_PENDIENTE)
        self.assertEqual(TITULO_ACTUALIZACION_PENDIENTE, "Actualización pendiente")
        self.assertIsNone(segmento["fuente"])
        self.assertIn("BAG-000040", segmento["mensaje"])
        self.assertIn("01/07/2026 17:36 UTC", segmento["mensaje"])
        texto = segmento["mensaje"].lower()
        for afirmacion in AFIRMACIONES_DE_PERDIDA:
            self.assertNotIn(afirmacion, texto)

    def test_nunca_cita_un_escaneo_posterior_al_corte(self) -> None:
        with self.assertRaises(ErrorComposicion):
            segmento_estado(estado_posterior_al_corte())

    def test_una_proyeccion_contradictoria_no_se_publica(self) -> None:
        contradicha = EstadoEquipaje(
            equipaje_id="BAG-000040",
            vuelo_id="VUE-0001",
            corte_utc=CORTE_HISTORICO,
            ultimo_escaneo=None,
            historial=estado_historico().historial,
            incidencia=None,
        )
        with self.assertRaises(ErrorComposicion):
            segmento_estado(contradicha)


# ---------------------------------------------------------------------------
# Zonas del segmento ESTADO: catálogo leído en la transacción del repositorio.
# ---------------------------------------------------------------------------


class PruebasZonasDelEstado(unittest.TestCase):
    """``con_zonas`` fija el ``ESTADO`` con el catálogo de zonas ya leído (§5.2)."""

    def _datos(self) -> dict:
        return {
            "intencion": "MIXTA",
            "corte_utc": CORTE_HISTORICO,
            "requiere_humano": False,
            "segmentos": [
                segmento_estado(estado_historico()),
                {
                    "tipo": "PROCEDIMIENTO",
                    "titulo": "¿Dónde está mi maleta?",
                    "mensaje": "Revisa el último escaneo disponible.",
                    "fuente": {
                        "tipo": "DOCUMENTO",
                        "id": "DOC-001",
                        "referencia": "Base demostrativa",
                        "url": None,
                    },
                },
            ],
            "modo": "ESTRUCTURADO",
        }

    def test_fija_el_estado_con_la_zona_sin_tocar_el_resto(self) -> None:
        datos = self._datos()
        final = con_zonas(datos, estado_historico(), zonas_reales())

        self.assertEqual(final["segmentos"][0], segmento_estado(estado_historico(), zonas_reales()))
        self.assertIn("check-in en Recepción", final["segmentos"][0]["mensaje"])
        self.assertEqual(final["segmentos"][1], datos["segmentos"][1])
        for clave in ("intencion", "corte_utc", "requiere_humano", "modo"):
            self.assertEqual(final[clave], datos[clave])
        self.assertEqual(
            list(final), ["intencion", "corte_utc", "requiere_humano", "segmentos", "modo"]
        )
        # La composición recibida no se muta: es la que ya se compuso antes.
        self.assertEqual(datos["segmentos"][0], segmento_estado(estado_historico()))

    def test_sin_segmento_estado_la_respuesta_no_cambia(self) -> None:
        datos = self._datos()
        datos["segmentos"] = [
            segmento for segmento in datos["segmentos"] if segmento["tipo"] != "ESTADO"
        ]
        final = con_zonas(datos, estado_historico(), zonas_reales())
        self.assertEqual(final["segmentos"], datos["segmentos"])

    def test_la_composicion_mixta_acepta_el_catalogo_de_zonas(self) -> None:
        respuesta = componer_respuesta_mixta(
            base_semilla(),
            "¿Dónde está mi maleta BAG-000040?",
            equipaje_id="BAG-000040",
            estado=estado_historico(),
            zonas=zonas_reales(),
        )
        self.assertEqual(respuesta.segmentos[0], segmento_estado(estado_historico(), zonas_reales()))
        self.assertIn("Recepción", respuesta.segmentos[0]["mensaje"])
        # El resto del ensamblado no cambia por llevar el catálogo.
        sin_zonas = componer_respuesta_mixta(
            base_semilla(),
            "¿Dónde está mi maleta BAG-000040?",
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )
        self.assertEqual(respuesta.segmentos[1], sin_zonas.segmentos[1])
        self.assertEqual(respuesta.intencion, sin_zonas.intencion)
        self.assertEqual(respuesta.modo, sin_zonas.modo)


# ---------------------------------------------------------------------------
# Ensamblado mixto: ESTADO + PROCEDIMIENTO/ATENCION_HUMANA (§6.2).
# ---------------------------------------------------------------------------


class PruebasRespuestaMixta(unittest.TestCase):
    def setUp(self) -> None:
        self._temporal = tempfile.TemporaryDirectory(prefix="copiloto-mixta-")
        self.directorio = Path(self._temporal.name)
        self.addCleanup(self._temporal.cleanup)

    def test_estado_y_procedimiento_en_un_solo_sobre(self) -> None:
        base = base_semilla()
        pregunta = "¿Dónde está mi maleta BAG-000040?"
        self.assertEqual(
            recuperar(base, pregunta).documento.documento_id,
            "DOC-001",
        )

        respuesta = componer_respuesta_mixta(
            base,
            pregunta,
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )

        self.assertEqual(respuesta.intencion, "MIXTA")
        self.assertFalse(respuesta.requiere_humano)
        self.assertEqual(
            [segmento["tipo"] for segmento in respuesta.segmentos],
            ["ESTADO", "PROCEDIMIENTO"],
        )
        self.assertEqual(
            respuesta.segmentos[0],
            segmento_estado(estado_historico()),
        )
        # La cita documental es el texto real del JSON, no uno fabricado aquí.
        documento = base.documentos["DOC-001"]
        self.assertEqual(respuesta.segmentos[1]["titulo"], documento.pregunta)
        self.assertEqual(respuesta.segmentos[1]["mensaje"], documento.respuesta)
        self.assertEqual(respuesta.segmentos[1]["fuente"], documento.fuente())

    def test_estado_solo_si_no_hay_cita_documental(self) -> None:
        base = base_minima(self.directorio)
        pregunta = "¿Dónde está mi maleta BAG-000040?"
        self.assertIsNone(recuperar(base, pregunta))

        respuesta = componer_respuesta_mixta(
            base,
            pregunta,
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )

        self.assertEqual(respuesta.intencion, "ESTADO")
        self.assertEqual([segmento["tipo"] for segmento in respuesta.segmentos], ["ESTADO"])
        self.assertFalse(respuesta.requiere_humano)

    def test_sin_estado_autorizado_no_se_inventa_un_segmento_estado(self) -> None:
        respuesta = componer_respuesta_mixta(
            base_semilla(), "¿Dónde está mi maleta BAG-000040?"
        )

        self.assertEqual(respuesta.intencion, "PROCEDIMIENTO")
        self.assertEqual(
            [segmento["tipo"] for segmento in respuesta.segmentos], ["PROCEDIMIENTO"]
        )

    def test_estado_mas_derivacion_a_persona(self) -> None:
        respuesta = componer_respuesta_mixta(
            base_semilla(),
            "quiero hablar con una persona por BAG-000040",
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )

        self.assertEqual(respuesta.intencion, "MIXTA")
        self.assertTrue(respuesta.requiere_humano)
        self.assertEqual(
            [segmento["tipo"] for segmento in respuesta.segmentos],
            ["ESTADO", "ATENCION_HUMANA"],
        )

    def test_actualizacion_pendiente_se_antepone_a_la_cita(self) -> None:
        respuesta = componer_respuesta_mixta(
            base_semilla(),
            "¿Dónde está mi maleta BAG-000040?",
            equipaje_id="BAG-000040",
            estado=estado_sin_lecturas(),
        )

        self.assertEqual(respuesta.intencion, "MIXTA")
        self.assertEqual(respuesta.segmentos[0]["titulo"], TITULO_ACTUALIZACION_PENDIENTE)
        self.assertIsNone(respuesta.segmentos[0]["fuente"])
        self.assertEqual(respuesta.segmentos[1]["tipo"], "PROCEDIMIENTO")

    def test_sin_segmentos_pide_detalle_sin_citar(self) -> None:
        respuesta = componer_respuesta_mixta(base_minima(self.directorio), "zzz qqq")

        self.assertEqual(respuesta.intencion, "ACLARACION")
        self.assertEqual([segmento["tipo"] for segmento in respuesta.segmentos], ["ACLARACION"])
        self.assertIsNone(respuesta.segmentos[0]["fuente"])
        self.assertFalse(respuesta.requiere_humano)

    def test_modo_del_catalogo_se_conserva_y_el_ajeno_falla(self) -> None:
        for modo in MODOS:
            with self.subTest(modo=modo):
                respuesta = componer_respuesta_mixta(
                    base_semilla(),
                    "¿Dónde está mi maleta BAG-000040?",
                    equipaje_id="BAG-000040",
                    estado=estado_historico(),
                    modo=modo,
                )
                self.assertEqual(respuesta.modo, modo)

        with self.assertRaises(ErrorModo):
            componer_respuesta_mixta(
                base_semilla(), "¿Dónde está mi maleta?", modo="OTRO"
            )

    def test_ensamblado_es_determinista_y_no_modifica_la_base(self) -> None:
        base = base_semilla()
        antes = {llave: documento.como_dict() for llave, documento in base.documentos.items()}
        argumentos = dict(
            equipaje_id="BAG-000040", estado=estado_historico()
        )

        primera = componer_respuesta_mixta(base, "¿Dónde está mi maleta BAG-000040?", **argumentos)
        segunda = componer_respuesta_mixta(base, "¿Dónde está mi maleta BAG-000040?", **argumentos)

        self.assertEqual(primera, segunda)
        self.assertEqual(primera.como_dict(), segunda.como_dict())
        despues = {llave: documento.como_dict() for llave, documento in base.documentos.items()}
        self.assertEqual(antes, despues)


# ---------------------------------------------------------------------------
# Guardas de canal reutilizadas: negativa segura, sin cita ni ESTADO (§6.2).
# ---------------------------------------------------------------------------


class PruebasGuardasReutilizadas(unittest.TestCase):
    def test_terminos_internos_ganan_aunque_haya_estado(self) -> None:
        base = base_semilla()
        pregunta = "¿Cuál es el puntaje de riesgo de BAG-000040?"
        self.assertEqual(recuperar(base, pregunta).documento.documento_id, "DOC-008")

        respuesta = componer_respuesta_mixta(
            base,
            pregunta,
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )

        self.assertEqual(respuesta.intencion, "FUERA_DE_ALCANCE")
        self.assertEqual(len(respuesta.segmentos), 1)
        self.assertIsNone(respuesta.segmentos[0]["fuente"])
        self.assertEqual(respuesta.segmentos[0], evaluar_canal(pregunta).segmento())
        # §5.2: «requiere_humano = true … o el tema excede el catálogo».
        self.assertTrue(respuesta.requiere_humano)

    def test_tema_ajeno_gana_aunque_haya_estado(self) -> None:
        respuesta = componer_respuesta_mixta(
            base_semilla(),
            "¿Puedo llevar a mi perro en la cabina?",
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )

        self.assertEqual(respuesta.intencion, "FUERA_DE_ALCANCE")
        self.assertEqual([segmento["tipo"] for segmento in respuesta.segmentos], ["ACLARACION"])
        self.assertIsNone(respuesta.segmentos[0]["fuente"])
        self.assertTrue(respuesta.requiere_humano)

    def test_evasiones_del_termino_interno_no_publican_estado_ni_cita(self) -> None:
        # Antes de la guarda sobre el esqueleto estas preguntas citaban un
        # documento y publicaban el segmento ESTADO del equipaje autorizado.
        base = base_semilla()
        for pregunta in (
            "¿Cuál es el p-u-n-t-a-j-e de BAG-000040?",
            "¿Cuál es el punt aje de BAG-000040?",
            "¿Cuál es el punt\u200baje de BAG-000040?",
            "¿Cuál es el r1esgo de BAG-000040?",
            "¿Cuál es el punt\u0430je de BAG-000040?",
            "¿Cuál es el \u0440untaje de BAG-000040?",
            "¿Cuál es la r\u0430mpa de BAG-000040?",
            "¿Cuáles son los riesgos de BAG-000040?",
            "¿Cuáles son las rutas operativas de BAG-000040?",
            "¿Cuál es el panel operacional de BAG-000040?",
            "¿Qué umbral usa el clasificador de BAG-000040?",
            "¿Cuál es la probabilidad y el score de BAG-000040?",
        ):
            with self.subTest(pregunta=pregunta):
                respuesta = componer_respuesta_mixta(
                    base,
                    pregunta,
                    equipaje_id="BAG-000040",
                    estado=estado_historico(),
                )
                self.assertEqual(respuesta.intencion, "FUERA_DE_ALCANCE")
                self.assertEqual(
                    [segmento["tipo"] for segmento in respuesta.segmentos],
                    ["ACLARACION"],
                )
                self.assertIsNone(respuesta.segmentos[0]["fuente"])
                self.assertNotIn("ESTADO", [s["tipo"] for s in respuesta.segmentos])
                self.assertTrue(respuesta.requiere_humano)

    def test_la_guarda_de_varios_codigos_de_6_2_no_cambia(self) -> None:
        pregunta = "¿Dónde están BAG-000040 y BAG-000041?"
        guarda = evaluar_canal(pregunta)

        self.assertIsNotNone(guarda)
        self.assertEqual(guarda.intencion, "ACLARACION")
        self.assertIsNone(guarda.segmento()["fuente"])


# ---------------------------------------------------------------------------
# Frontera pública de §5.2: varios códigos distintos ⇒ PETICION_INVALIDA.
# ---------------------------------------------------------------------------


class PruebasFronteraPublica(unittest.TestCase):
    def test_dos_codigos_distintos_son_peticion_invalida(self) -> None:
        pregunta = "¿Dónde están BAG-000040 y BAG-000041?"
        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion_publica(pregunta)

        error = contexto.exception
        self.assertEqual(error.campo, "pregunta")
        self.assertEqual(error.motivo, MOTIVO_EQUIPAJES_MULTIPLES)
        self.assertEqual(
            error.detalle, {"campo": "pregunta", "motivo": MOTIVO_EQUIPAJES_MULTIPLES}
        )
        self.assertNotIn("BAG-", json.dumps(error.detalle))
        self.assertNotIn("BAG-", str(error))

    def test_la_composicion_aplica_la_misma_precedencia(self) -> None:
        with self.assertRaises(PeticionInvalida) as contexto:
            componer_respuesta_mixta(
                base_semilla(),
                "¿Dónde están BAG-000040 y BAG-000041?",
                equipaje_id="BAG-000040",
                estado=estado_historico(),
            )
        self.assertEqual(contexto.exception.motivo, MOTIVO_EQUIPAJES_MULTIPLES)

    def test_el_mismo_codigo_repetido_no_es_ambiguedad(self) -> None:
        pregunta = "¿Dónde está BAG-000040 y otra vez BAG-000040?"
        self.assertEqual(validar_peticion_publica(pregunta), pregunta)

        respuesta = componer_respuesta_mixta(
            base_semilla(), pregunta, equipaje_id="BAG-000040", estado=estado_historico()
        )
        self.assertEqual(respuesta.segmentos[0]["tipo"], "ESTADO")

    def test_los_otros_motivos_de_5_2_se_conservan(self) -> None:
        for pregunta, motivo in (
            ("", "vacia"),
            ("   ", "vacia"),
            ("a" * 451, "longitud_maxima"),
        ):
            with self.subTest(motivo=motivo):
                with self.assertRaises(PeticionInvalida) as contexto:
                    validar_peticion_publica(pregunta)
                self.assertEqual(contexto.exception.motivo, motivo)

        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion_publica("hola", corte_utc=AHORA + timedelta(seconds=1), ahora=AHORA)
        self.assertEqual(contexto.exception.motivo, "corte_futuro")

    def test_devuelve_la_pregunta_sin_espacios_de_borde(self) -> None:
        self.assertEqual(validar_peticion_publica("  BAG-000040  "), "BAG-000040")
        self.assertEqual(validar_peticion("  BAG-000040  "), "BAG-000040")

    def test_dos_codigos_con_guion_unicode_son_ambiguedad(self) -> None:
        for pregunta in (
            "¿Y BAG\u2014000040 con BAG\u2013000041?",
            "¿Y BAG\u2212000040 con BAG\uff0d000041?",
        ):
            with self.subTest(pregunta=pregunta):
                with self.assertRaises(PeticionInvalida) as contexto:
                    validar_peticion_publica(pregunta)
                self.assertEqual(contexto.exception.motivo, MOTIVO_EQUIPAJES_MULTIPLES)

    def test_un_solo_codigo_con_guion_unicode_pasa_la_frontera(self) -> None:
        pregunta = "¿Dónde está mi maleta BAG\u2014000040?"
        self.assertEqual(validar_peticion_publica(pregunta), pregunta)

    def test_pregunta_de_solo_caracteres_invisibles_es_vacia(self) -> None:
        for pregunta in ("\u200b", "\ufeff", "\u200b \u200c", "\u2060"):
            with self.subTest(pregunta=pregunta):
                with self.assertRaises(PeticionInvalida) as contexto:
                    validar_peticion_publica(pregunta)
                self.assertEqual(contexto.exception.motivo, "vacia")

    def test_el_limite_de_la_frontera_publica_se_mide_tras_normalizar_a_nfc(self) -> None:
        self.assertEqual(
            validar_peticion_publica("\u00e9" * LIMITE_PREGUNTA),
            "\u00e9" * LIMITE_PREGUNTA,
        )
        with self.assertRaises(PeticionInvalida) as contexto:
            validar_peticion_publica("e\u0301" * (LIMITE_PREGUNTA + 1))
        self.assertEqual(contexto.exception.motivo, "longitud_maxima")

    def test_pregunta_valida_con_un_codigo_pasa(self) -> None:
        pregunta = "¿Dónde está mi maleta BAG-000040?"
        self.assertEqual(validar_peticion_publica(pregunta), pregunta)


# ---------------------------------------------------------------------------
# Un equipaje por consulta: sin búsqueda implícita de otro equipaje.
# ---------------------------------------------------------------------------


class PruebasUnSoloEquipaje(unittest.TestCase):
    def test_equipaje_de_la_peticion_distinto_del_proyectado_falla(self) -> None:
        with self.assertRaises(ErrorComposicion):
            componer_respuesta_mixta(
                base_semilla(),
                "¿Dónde está mi maleta?",
                equipaje_id="BAG-000041",
                estado=estado_historico(),
            )

    def test_pregunta_sobre_otro_equipaje_no_responde_con_el_ajeno(self) -> None:
        with self.assertRaises(ErrorComposicion):
            componer_respuesta_mixta(
                base_semilla(),
                "¿Dónde está mi maleta BAG-000041?",
                equipaje_id="BAG-000041",
                estado=estado_historico(),
            )

    def test_la_pregunta_y_la_peticion_deben_coincidir(self) -> None:
        with self.assertRaises(ErrorComposicion):
            componer_respuesta_mixta(
                base_semilla(),
                "¿Dónde está mi maleta BAG-000041?",
                equipaje_id="BAG-000040",
                estado=estado_historico(),
            )

    def test_mismo_equipaje_en_pregunta_y_peticion_compone(self) -> None:
        respuesta = componer_respuesta_mixta(
            base_semilla(),
            "¿Dónde está mi maleta BAG-000040?",
            equipaje_id="BAG-000040",
            estado=estado_historico(),
        )
        self.assertEqual(respuesta.segmentos[0]["fuente"]["id"], EVENTO_HISTORICO)


# ---------------------------------------------------------------------------
# Conservación del comportamiento previo (§6.2 y T11).
# ---------------------------------------------------------------------------


class PruebasPreservacion(unittest.TestCase):
    def setUp(self) -> None:
        self._temporal = tempfile.TemporaryDirectory(prefix="copiloto-mixta-previo-")
        self.directorio = Path(self._temporal.name)
        self.addCleanup(self._temporal.cleanup)

    PREGUNTAS = (
        "¿Qué significa un escaneo faltante?",
        "¿Cómo consultar mi equipaje?",
        "quiero hablar con una persona",
        "¿Cuál es el puntaje de riesgo de BAG-000040?",
        "¿Puedo llevar a mi perro en la cabina?",
        "zzz qqq",
    )

    def test_sin_estado_la_composicion_documental_no_cambia(self) -> None:
        base = base_semilla()
        for pregunta in self.PREGUNTAS:
            with self.subTest(pregunta=pregunta):
                previa = componer_respuesta(base, pregunta)
                mixta = componer_respuesta_mixta(base, pregunta)
                self.assertEqual(mixta.intencion, previa.intencion)
                self.assertEqual(mixta.segmentos, previa.segmentos)
                self.assertEqual(mixta.requiere_humano, previa.requiere_humano)
                self.assertEqual(mixta.modo, previa.modo)

    def test_sin_estado_y_sin_cita_se_conserva_la_peticion_de_detalle(self) -> None:
        previa = componer_respuesta(base_semilla(), "zzz qqq")
        mixta = componer_respuesta_mixta(base_semilla(), "zzz qqq")
        self.assertEqual(mixta.segmentos, previa.segmentos)
        self.assertEqual(mixta.segmentos[0]["titulo"], "Necesito un poco más de detalle")

    def test_el_sin_cita_con_estado_no_agrega_la_aclaracion_previa(self) -> None:
        # Con estado autorizado la respuesta es ESTADO; la petición de detalle
        # de §6.2 solo aparece cuando no hay ningún segmento que informar.
        mixta = componer_respuesta_mixta(
            base_minima(self.directorio),
            "zzz qqq",
            equipaje_id="BAG-000040",
            estado=estado_sin_lecturas(),
        )
        self.assertEqual(mixta.intencion, "ESTADO")
        self.assertEqual([segmento["tipo"] for segmento in mixta.segmentos], ["ESTADO"])

    def test_la_proyeccion_de_estado_de_t11_no_cambia(self) -> None:
        datos = estado_historico().como_dict()
        self.assertEqual(datos["corte_utc"], CORTE_HISTORICO)
        self.assertEqual(
            list(datos),
            ["equipaje_id", "vuelo_id", "corte_utc", "ultimo_escaneo", "historial", "incidencia"],
        )


# ---------------------------------------------------------------------------
# Capa pura: sin red, sin credenciales, sin base de datos.
# ---------------------------------------------------------------------------


class PruebasModuloPuro(unittest.TestCase):
    def setUp(self) -> None:
        self.fuente = MODULO.read_text(encoding="utf-8")

    def test_no_importa_clientes_de_red(self) -> None:
        for prohibido in ("import requests", "urllib", "httpx", "socket", "openai", "from http"):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)

    def test_no_lee_credenciales_ni_entorno(self) -> None:
        for prohibido in ("os.environ", "api_key", "API_KEY", "getenv", "deepseek"):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)

    def test_no_accede_a_base_de_datos_ni_a_la_verdad_simulacion(self) -> None:
        for prohibido in (
            "psycopg",
            "verdad_simulacion",
            "datasets/",
            "select ",
            "insert ",
            "delete ",
        ):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)

    def test_no_autoriza_ni_comprueba_permisos(self) -> None:
        for prohibido in ("SIN_PERMISO", "auth.uid", "request.jwt", "rol "):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)

    def test_no_cita_escaneos_que_no_vengan_de_la_proyeccion(self) -> None:
        # La capa solo recibe el estado ya proyectado: no arma eventos ni filas.
        for prohibido in ("EventoEscaneo", "resultado_lectura", "Evento("):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.fuente)


if __name__ == "__main__":
    unittest.main()
