#!/usr/bin/env python3
"""Pruebas de comportamiento del detalle de alerta de rampa (T08 · S7).

Cubren la capa **pura** de ``AGENT.md`` §5.4/§6.1: compone el ``datos`` de
``GET /api/v1/rampa/alertas/{id}`` a partir de un registro de alerta **ya
autorizado** y de un grafo A* **inyectado** (``app/servicios/centinela.py``).
No hay SQL, HTTP, autenticación, caché, inferencia ni dependencias nuevas.

Reglas verificadas:

- las claves y el orden del contrato (§5.4, §9 ``AlertaDetalle``):
  ``alerta_id``…``nodo_objetivo``, ``ruta``, ``riesgo``,
  ``confirmacion_requerida``;
- la ruta es la del Centinela (A*), no un cálculo paralelo: la semilla real
  ``ALT-00011`` (``LIM03`` → ``LIM06``) conserva **4.286 minutos y 3 pasos**
  con los valores ya fijados por los fixtures de paridad commiteados de T09
  (``api/pruebas/paridad/fixtures.json``), que aquí solo se leen;
- el caso documentado de cruce de aeropuerto (``SCL02`` → ``LIM06``) devuelve
  ``ruta: null`` con el aviso ``SIN_RUTA_INTERNA``, y el mismo resultado se
  obtiene cuando no hay camino en el grafo;
- el texto de verificación operativa es el de §5.4, literal, con
  ``nivel = atencion``; ningún aviso ni ``riesgo`` afirma pérdida, ubicación ni
  responsabilidad de la maleta (§2);
- ``riesgo`` publica **solo** la variante ``disponible: false`` con su
  ``motivo`` (sin SVM ni inferencia: esa es ``T16``);
- ``confirmacion_requerida`` es ``true`` en ambas variantes de ``ruta``;
- el registro ya autorizado se valida contra los catálogos de §2/§5.4 y sus
  formatos de identificador; un nodo fuera del grafo es un error explícito.

Los casos históricos salen de la semilla real y de los fixtures commiteados; el
caso sin camino y los de validación son sintéticos, con un grafo de juguete en
un directorio temporal del sistema (nunca dentro del árbol de trabajo).

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/rampa -v
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
DIR_DATOS = RAIZ_REPO / "datasets" / "busqueda"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

FIXTURES = Path(__file__).resolve().parents[1] / "paridad" / "fixtures.json"
MODULO = RAIZ_API / "app" / "servicios" / "rampa.py"

from app.servicios import centinela  # noqa: E402
from app.servicios.rampa import (  # noqa: E402
    AVISO_DESTINO_DE_VERIFICACION,
    AVISO_SIN_RUTA_INTERNA,
    CONFIRMACION_REQUERIDA,
    MENSAJE_DESTINO_DE_VERIFICACION,
    MENSAJE_SIN_RUTA_INTERNA,
    NIVEL_ATENCION,
    RIESGO_NO_DISPONIBLE_MOTIVO,
    AlertaAutorizada,
    DetalleAlerta,
    ErrorDetalle,
    componer_detalle,
    componer_motivo,
    minutos_enteros,
)

#: Nombres y orden del contrato (``AGENT.md`` §5.4 y §9 ``AlertaDetalle``).
CLAVES_DETALLE = [
    "alerta_id",
    "aeropuerto",
    "tipo_alerta",
    "prioridad",
    "estado_alerta",
    "fecha_alerta_utc",
    "equipaje_id",
    "vuelo_id",
    "ultimo_nodo_confirmado",
    "nodo_objetivo",
    "ruta",
    "riesgo",
    "confirmacion_requerida",
    "motivo",
    "antiguedad_min",
]

#: Claves del objeto ``motivo`` del detalle, en su orden.
CLAVES_MOTIVO = ["texto", "referencia_utc", "minutos"]

#: Catálogos, identificadores y conceptos internos que el texto operativo nunca
#: publica (debe explicarse con horas y zonas, no con nombres del enum ni SQL).
TOKENS_INTERNOS = (
    "CARGA_SIN_ESCANEO",
    "ENTREGA_NO_CONFIRMADA",
    "REVISION_MANUAL",
    "PENDIENTE_REVISION",
    "ALT-",
    "BAG-",
    "VUE-",
    "EVT-",
    "evento_id",
    "nodo_id",
    "alerta_id",
    "fecha_alerta_utc",
    "fecha_checkin_utc",
    "timestamptz",
    "select ",
    "SCL",
    "LIM",
)

#: Nombres y orden de ``avisos[]`` (§4.2).
CLAVES_AVISO = ["codigo", "nivel", "mensaje"]

#: Textos que afirmarían pérdida o ubicación no confirmada (§2).
AFIRMACIONES_PROHIBIDAS = (
    "pérdida",
    "perdida",
    "perdido",
    "extraviad",
    "robad",
    "se encuentra en",
    "está en el nodo",
)

#: Claves de la variante ``disponible: true`` que esta unidad no publica (T16).
CLAVES_SVM = ("puntaje", "umbral", "supera_umbral", "modelo")

#: Dependencias que esta capa pura no puede importar (ni SQL embebido).
DEPENDENCIAS_PROHIBIDAS = (
    "psycopg",
    "fastapi",
    "starlette",
    "jwt",
    "httpx",
    "requests",
    "supabase",
    "select ",
    "insert ",
)

CABECERA_NODOS = ("nodo_id", "aeropuerto", "nombre_zona", "x_m", "y_m")
CABECERA_CONEXIONES = (
    "conexion_id",
    "nodo_origen",
    "nodo_destino",
    "distancia_m",
    "tiempo_min",
    "disponible",
)


def _fixtures() -> dict:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def _alerta_de_semilla(alerta_id: str = "ALT-00011") -> dict:
    """Fila real de ``datasets/agentes/alertas.csv`` según los fixtures de T09."""
    for fila in _fixtures()["referencia_historica"]["alertas"]:
        if fila["alerta_id"] == alerta_id:
            return fila
    raise AssertionError(f"El fixture no registra {alerta_id}.")


def _esperado_de_ruta(origen: str, destino: str) -> dict | None:
    """Ruta esperada ya fijada por los fixtures de paridad commiteados."""
    for caso in _fixtures()["proyeccion_api"]["rutas"]:
        if caso["origen"] == origen and caso["destino"] == destino:
            return caso["esperado"]
    raise AssertionError(f"El fixture no fija la ruta {origen} → {destino}.")


def _registro(fila: dict) -> AlertaAutorizada:
    """Convierte la fila del fixture en el registro ya autorizado de esta capa."""
    return AlertaAutorizada(
        alerta_id=fila["alerta_id"],
        aeropuerto=fila["aeropuerto"],
        tipo_alerta=fila["tipo_alerta"],
        prioridad=fila["prioridad"],
        estado_alerta=fila["estado_alerta"],
        fecha_alerta_utc=datetime.fromisoformat(fila["fecha_alerta_utc"]),
        equipaje_id=fila["equipaje_id"],
        vuelo_id=fila["vuelo_id"],
        ultimo_nodo_confirmado=fila["ultimo_nodo_confirmado"],
        nodo_objetivo=fila["nodo_objetivo"],
    )


def _alerta(**cambios: object) -> AlertaAutorizada:
    """Registro válido mínimo; cada prueba cambia solo el campo que examina."""
    datos: dict[str, object] = {
        "alerta_id": "ALT-00011",
        "aeropuerto": "LIM",
        "tipo_alerta": "ENTREGA_NO_CONFIRMADA",
        "prioridad": "ALTA",
        "estado_alerta": "PENDIENTE_REVISION",
        "fecha_alerta_utc": datetime.fromisoformat("2026-09-10T04:00:00+00:00"),
        "equipaje_id": "BAG-007547",
        "vuelo_id": "VUE-0152",
        "ultimo_nodo_confirmado": "LIM03",
        "nodo_objetivo": "LIM06",
    }
    datos.update(cambios)
    return AlertaAutorizada(**datos)  # type: ignore[arg-type]


def _codigos(detalle: DetalleAlerta) -> list[str]:
    return [aviso["codigo"] for aviso in detalle.como_avisos()]


class _GrafoDeJuguete(unittest.TestCase):
    """Grafo A* sintético en un directorio temporal del sistema."""

    def setUp(self) -> None:
        self.directorio = Path(tempfile.mkdtemp(prefix="rampa-detalle-"))
        self.addCleanup(shutil.rmtree, self.directorio, ignore_errors=True)

    def grafo(self, nodos, conexiones) -> centinela.Grafo:
        for nombre, cabecera, filas in (
            ("nodos.csv", CABECERA_NODOS, nodos),
            ("conexiones.csv", CABECERA_CONEXIONES, conexiones),
        ):
            with (self.directorio / nombre).open(
                "w", encoding="utf-8", newline=""
            ) as archivo:
                archivo.write(",".join(cabecera) + "\n")
                for fila in filas:
                    archivo.write(",".join(str(campo) for campo in fila) + "\n")
        return centinela.cargar_grafo(self.directorio)


class PruebasDetalleDeSemilla(unittest.TestCase):
    """``ALT-00011`` real: conserva la paridad que ya fijaron los fixtures."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = centinela.cargar_grafo(DIR_DATOS)
        cls.fila = _alerta_de_semilla()
        cls.detalle = componer_detalle(_registro(cls.fila), cls.grafo)
        cls.datos = cls.detalle.como_dict()

    def test_claves_y_orden_del_contrato(self) -> None:
        self.assertEqual(list(self.datos), CLAVES_DETALLE)

    def test_conserva_los_campos_publicados_del_registro(self) -> None:
        # La fecha se compara en su propio test: aquí viaja en el formato de §4.2.
        for campo in [
            clave for clave in CLAVES_DETALLE[:10] if clave != "fecha_alerta_utc"
        ]:
            with self.subTest(campo=campo):
                self.assertEqual(self.datos[campo], self.fila[campo])

    def test_fecha_de_alerta_en_el_formato_del_contrato(self) -> None:
        self.assertEqual(self.datos["fecha_alerta_utc"], "2026-09-10T04:00:00Z")

    def test_ruta_conserva_los_4_286_minutos_y_3_pasos_de_la_semilla(self) -> None:
        esperado = _esperado_de_ruta("LIM03", "LIM06")
        self.assertIsNotNone(esperado)
        self.assertEqual(self.datos["ruta"], esperado)
        self.assertEqual(self.datos["ruta"]["minutos"], 4.286)
        self.assertEqual(
            [paso["nodo_id"] for paso in self.datos["ruta"]["pasos"]],
            ["LIM03", "LIM04", "LIM06"],
        )

    def test_fija_tambien_los_demas_casos_documentados_de_paridad(self) -> None:
        for origen, destino, aeropuerto in (
            ("SCL02", "SCL06", "SCL"),
            ("LIM01", "LIM06", "LIM"),
        ):
            with self.subTest(origen=origen, destino=destino):
                detalle = componer_detalle(
                    _alerta(
                        aeropuerto=aeropuerto,
                        ultimo_nodo_confirmado=origen,
                        nodo_objetivo=destino,
                    ),
                    self.grafo,
                )
                self.assertEqual(
                    detalle.como_dict()["ruta"], _esperado_de_ruta(origen, destino)
                )

    def test_la_ruta_es_la_del_centinela(self) -> None:
        self.assertIsInstance(self.detalle.ruta, centinela.Ruta)
        self.assertEqual(self.detalle.ruta.algoritmo, centinela.ALGORITMO)

    def test_no_hay_aviso_de_sin_ruta(self) -> None:
        self.assertEqual(_codigos(self.detalle), [AVISO_DESTINO_DE_VERIFICACION])


class PruebasAvisoDeVerificacion(unittest.TestCase):
    """Texto operativo literal de §5.4 y avisos en la forma de §4.2."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = centinela.cargar_grafo(DIR_DATOS)
        cls.detalle = componer_detalle(_registro(_alerta_de_semilla()), cls.grafo)

    def test_texto_literal_de_verificacion_operativa(self) -> None:
        [aviso] = self.detalle.como_avisos()
        self.assertEqual(
            aviso,
            {
                "codigo": "DESTINO_DE_VERIFICACION",
                "nivel": "atencion",
                "mensaje": (
                    "El último paso es un destino de verificación; la "
                    "confirmación corresponde al personal de rampa."
                ),
            },
        )
        self.assertEqual(list(aviso), CLAVES_AVISO)

    def test_el_aviso_no_afirma_perdida_ni_ubicacion(self) -> None:
        for aviso in self.detalle.como_avisos():
            for prohibido in AFIRMACIONES_PROHIBIDAS:
                with self.subTest(prohibido=prohibido):
                    self.assertNotIn(prohibido, aviso["mensaje"].lower())
        for prohibido in AFIRMACIONES_PROHIBIDAS:
            with self.subTest(riesgo=prohibido):
                self.assertNotIn(prohibido, RIESGO_NO_DISPONIBLE_MOTIVO.lower())


class PruebasCruceDeAeropuerto(unittest.TestCase):
    """Caso documentado ``SCL02`` → ``LIM06``: ``ruta: null`` con aviso."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = centinela.cargar_grafo(DIR_DATOS)
        cls.detalle = componer_detalle(
            _alerta(
                aeropuerto="SCL",
                ultimo_nodo_confirmado="SCL02",
                nodo_objetivo="LIM06",
            ),
            cls.grafo,
        )
        cls.datos = cls.detalle.como_dict()

    def test_el_fixture_fija_el_cruce_sin_ruta(self) -> None:
        self.assertIsNone(_esperado_de_ruta("SCL02", "LIM06"))
        self.assertIsNone(self.datos["ruta"])
        self.assertIn("ruta", self.datos)

    def test_aviso_sin_ruta_interna_con_nivel_de_atencion(self) -> None:
        [aviso] = self.detalle.como_avisos()
        self.assertEqual(list(aviso), CLAVES_AVISO)
        self.assertEqual(aviso["codigo"], AVISO_SIN_RUTA_INTERNA)
        self.assertEqual(aviso["codigo"], "SIN_RUTA_INTERNA")
        self.assertEqual(aviso["nivel"], NIVEL_ATENCION)
        self.assertEqual(aviso["mensaje"], MENSAJE_SIN_RUTA_INTERNA)

    def test_el_aviso_de_cruce_es_seguro(self) -> None:
        [aviso] = self.detalle.como_avisos()
        for prohibido in AFIRMACIONES_PROHIBIDAS:
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, aviso["mensaje"].lower())
        self.assertIn("verificación", aviso["mensaje"])
        self.assertIn("personal de rampa", aviso["mensaje"])

    def test_el_resto_del_detalle_sigue_publicandose(self) -> None:
        self.assertEqual(self.datos["ultimo_nodo_confirmado"], "SCL02")
        self.assertEqual(self.datos["nodo_objetivo"], "LIM06")
        self.assertEqual(self.datos["equipaje_id"], "BAG-007547")
        self.assertFalse(self.datos["riesgo"]["disponible"])
        self.assertIs(self.datos["confirmacion_requerida"], True)


class PruebasSinCamino(_GrafoDeJuguete):
    """Sin camino en el mismo aeropuerto: misma variante nula y aviso."""

    def test_grafo_sin_camino_devuelve_ruta_nula_y_aviso(self) -> None:
        grafo = self.grafo(
            nodos=[
                ("A1", "SCL", "Zona A", 0, 0),
                ("A2", "SCL", "Zona B", 100, 0),
                ("A3", "SCL", "Zona C", 200, 0),
            ],
            conexiones=[("C1", "A1", "A2", 100.0, 1.0, True)],
        )
        detalle = componer_detalle(
            _alerta(
                aeropuerto="SCL",
                ultimo_nodo_confirmado="A1",
                nodo_objetivo="A3",
            ),
            grafo,
        )
        datos = detalle.como_dict()
        self.assertIsNone(datos["ruta"])
        self.assertEqual(_codigos(detalle), [AVISO_SIN_RUTA_INTERNA])
        self.assertIs(datos["confirmacion_requerida"], True)
        for prohibido in AFIRMACIONES_PROHIBIDAS:
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, datos["riesgo"]["motivo"].lower())

    def test_un_nodo_fuera_del_grafo_es_un_error_explicito(self) -> None:
        grafo = self.grafo(
            nodos=[("A1", "SCL", "Zona A", 0, 0)],
            conexiones=[],
        )
        with self.assertRaises(centinela.NodoDesconocido):
            componer_detalle(
                _alerta(
                    aeropuerto="SCL",
                    ultimo_nodo_confirmado="A1",
                    nodo_objetivo="SCL06",
                ),
                grafo,
            )


class PruebasRiesgoYConfirmacion(unittest.TestCase):
    """Variante ``disponible: false`` y confirmación obligatoria del operador."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = centinela.cargar_grafo(DIR_DATOS)
        cls.datos = componer_detalle(
            _registro(_alerta_de_semilla()), cls.grafo
        ).como_dict()

    def test_riesgo_solo_publica_la_variante_no_disponible(self) -> None:
        self.assertEqual(
            self.datos["riesgo"],
            {
                "disponible": False,
                "motivo": (
                    "La predicción no estaba disponible al corte de la alerta."
                ),
            },
        )
        self.assertEqual(list(self.datos["riesgo"]), ["disponible", "motivo"])

    def test_no_hay_puntaje_ni_inferencia_svm(self) -> None:
        for clave in CLAVES_SVM:
            with self.subTest(clave=clave):
                self.assertNotIn(clave, self.datos["riesgo"])

    def test_confirmacion_requerida_es_verdadera(self) -> None:
        self.assertIs(self.datos["confirmacion_requerida"], True)
        self.assertIs(CONFIRMACION_REQUERIDA, True)


class PruebasMotivoYAntiguedad(unittest.TestCase):
    """``motivo`` operativo y ``antiguedad_min`` del detalle (T32 · S3).

    El texto se explica con horas y zonas: nunca con nombres de catálogo,
    identificadores ni conceptos SQL, y un tipo desconocido degrada a una frase
    neutral que no inventa significado.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.grafo = centinela.cargar_grafo(DIR_DATOS)

    def test_el_motivo_publica_las_tres_claves_del_contrato(self) -> None:
        datos = componer_detalle(_registro(_alerta_de_semilla()), self.grafo).como_dict()
        self.assertEqual(list(datos["motivo"]), CLAVES_MOTIVO)
        self.assertEqual(list(datos)[-2:], ["motivo", "antiguedad_min"])

    def test_carga_sin_escaneo_se_explica_con_las_dos_horas_utc(self) -> None:
        alerta = _alerta(
            alerta_id="ALT-00001",
            aeropuerto="SCL",
            tipo_alerta="CARGA_SIN_ESCANEO",
            equipaje_id="BAG-006806",
            vuelo_id="VUE-0137",
            ultimo_nodo_confirmado="SCL02",
            nodo_objetivo="SCL06",
            fecha_alerta_utc=datetime.fromisoformat("2026-09-02T10:32:00+00:00"),
            fecha_checkin_utc=datetime.fromisoformat("2026-09-02T07:59:00+00:00"),
        )
        motivo = componer_detalle(alerta, self.grafo).como_dict()["motivo"]
        self.assertEqual(
            motivo["texto"],
            "Facturada a las 07:59 UTC y sin lectura de carga a las 10:32 UTC.",
        )
        self.assertEqual(motivo["referencia_utc"], "2026-09-02T07:59:00Z")
        self.assertEqual(motivo["minutos"], 153)
        self.assertIsInstance(motivo["minutos"], int)

    def test_entrega_no_confirmada_usa_la_ultima_zona_confirmada(self) -> None:
        alerta = _alerta(
            fecha_checkin_utc=datetime.fromisoformat("2026-09-09T21:36:00+00:00"),
            ultima_lectura_utc=datetime.fromisoformat("2026-09-10T02:46:00+00:00"),
            ultima_lectura_zona="Clasificación llegada",
        )
        motivo = componer_detalle(alerta, self.grafo).como_dict()["motivo"]
        self.assertEqual(
            motivo["texto"],
            "Última lectura confirmada en Clasificación llegada a las 02:46 UTC "
            "y sin confirmación de entrega a las 04:00 UTC.",
        )
        self.assertEqual(motivo["referencia_utc"], "2026-09-10T02:46:00Z")
        self.assertEqual(motivo["minutos"], 74)

    def test_los_dos_motivos_no_publican_tokens_internos(self) -> None:
        motivos = (
            componer_motivo(
                "CARGA_SIN_ESCANEO",
                datetime.fromisoformat("2026-09-02T10:32:00+00:00"),
                fecha_checkin_utc=datetime.fromisoformat("2026-09-02T07:59:00+00:00"),
            ),
            componer_motivo(
                "ENTREGA_NO_CONFIRMADA",
                datetime.fromisoformat("2026-09-10T04:00:00+00:00"),
                ultima_lectura_utc=datetime.fromisoformat("2026-09-10T02:46:00+00:00"),
                ultima_lectura_zona="Clasificación llegada",
            ),
        )
        for motivo in motivos:
            for token in TOKENS_INTERNOS:
                with self.subTest(texto=motivo.texto, token=token):
                    self.assertNotIn(token, motivo.texto)
            with self.subTest(texto=motivo.texto):
                self.assertIn(" UTC", motivo.texto)
                self.assertTrue(motivo.texto.endswith("."))

    def test_un_tipo_desconocido_degrada_a_una_frase_neutral(self) -> None:
        motivo = componer_motivo(
            "REVISION_MANUAL",
            datetime.fromisoformat("2026-09-10T04:00:00+00:00"),
            fecha_checkin_utc=datetime.fromisoformat("2026-09-09T21:36:00+00:00"),
            ultima_lectura_utc=datetime.fromisoformat("2026-09-10T02:46:00+00:00"),
            ultima_lectura_zona="Clasificación llegada",
        )
        self.assertEqual(
            motivo.texto,
            "Alerta registrada a las 04:00 UTC; la revisión corresponde al "
            "personal de rampa.",
        )
        self.assertEqual(motivo.referencia_utc, datetime.fromisoformat(
            "2026-09-10T04:00:00+00:00"
        ))
        self.assertEqual(motivo.minutos, 0)
        self.assertEqual(motivo.como_dict()["referencia_utc"], "2026-09-10T04:00:00Z")
        for token in TOKENS_INTERNOS:
            with self.subTest(token=token):
                self.assertNotIn(token, motivo.texto)

    def test_sin_la_referencia_necesaria_el_motivo_es_neutral(self) -> None:
        alerta = _alerta()  # ENTREGA_NO_CONFIRMADA sin última lectura conocida
        motivo = componer_detalle(alerta, self.grafo).como_dict()["motivo"]
        self.assertEqual(
            motivo["texto"],
            "Alerta registrada a las 04:00 UTC; la revisión corresponde al "
            "personal de rampa.",
        )
        self.assertEqual(motivo["referencia_utc"], "2026-09-10T04:00:00Z")
        self.assertEqual(motivo["minutos"], 0)

    def test_minutos_enteros_nunca_son_negativos(self) -> None:
        desde = datetime.fromisoformat("2026-09-10T04:00:00+00:00")
        self.assertEqual(minutos_enteros(desde, desde), 0)
        self.assertEqual(
            minutos_enteros(desde, desde + timedelta(seconds=59)), 0
        )
        self.assertEqual(
            minutos_enteros(desde, desde + timedelta(minutes=125, seconds=59)), 125
        )
        self.assertEqual(
            minutos_enteros(desde, desde - timedelta(minutes=5)), 0
        )

    def test_antiguedad_es_cero_sin_corte_y_crece_con_el_corte(self) -> None:
        sin_corte = componer_detalle(_alerta(), self.grafo).como_dict()
        self.assertEqual(sin_corte["antiguedad_min"], 0)
        for minutos in (1, 90, 1440):
            with self.subTest(minutos=minutos):
                datos = componer_detalle(
                    _alerta(
                        corte_utc=datetime.fromisoformat(
                            "2026-09-10T04:00:00+00:00"
                        )
                        + timedelta(minutes=minutos, seconds=59)
                    ),
                    self.grafo,
                ).como_dict()
                self.assertEqual(datos["antiguedad_min"], minutos)

    def test_un_corte_anterior_a_la_alerta_no_produce_antiguedad_negativa(self) -> None:
        datos = componer_detalle(
            _alerta(
                corte_utc=datetime.fromisoformat("2026-09-10T03:00:00+00:00")
            ),
            self.grafo,
        ).como_dict()
        self.assertEqual(datos["antiguedad_min"], 0)


class PruebasRegistroAutorizado(unittest.TestCase):
    """El registro ya autorizado se valida; nada se publica a medias."""

    def test_catalogos_y_formatos_invalidos(self) -> None:
        invalidos = {
            "alerta_id": "ALT-11",
            "aeropuerto": "BOG",
            "tipo_alerta": "REVISION_MANUAL",
            "prioridad": "URGENTE",
            "estado_alerta": "CERRADA",
            "equipaje_id": "007547",
            "vuelo_id": "VU-152",
            "fecha_alerta_utc": datetime(2026, 9, 10, 4, 0),
            "ultimo_nodo_confirmado": "",
            "nodo_objetivo": "   ",
        }
        for campo, valor in invalidos.items():
            with self.subTest(campo=campo):
                with self.assertRaises(ErrorDetalle) as contexto:
                    _alerta(**{campo: valor})
                self.assertIn(campo, str(contexto.exception))

    def test_fecha_naive_se_rechaza_antes_de_componer(self) -> None:
        with self.assertRaises(ErrorDetalle):
            componer_detalle(
                _alerta(fecha_alerta_utc=datetime(2026, 9, 10, 4, 0)),
                centinela.cargar_grafo(DIR_DATOS),
            )

    def test_acepta_identificadores_del_generador_vivo(self) -> None:
        alerta = _alerta(
            alerta_id="ALT-9261127140002",
            equipaje_id="BAG-9261127183031",
            vuelo_id="VUE-92611271830",
        )
        self.assertEqual(alerta.alerta_id, "ALT-9261127140002")
        self.assertEqual(alerta.equipaje_id, "BAG-9261127183031")
        self.assertEqual(alerta.vuelo_id, "VUE-92611271830")


class PruebasCapaPura(unittest.TestCase):
    """Capa pura: sin SQL, sin HTTP, sin auth y sin dependencias nuevas."""

    def test_no_importa_base_de_datos_http_ni_auth(self) -> None:
        codigo = MODULO.read_text(encoding="utf-8").lower()
        for dependencia in DEPENDENCIAS_PROHIBIDAS:
            with self.subTest(dependencia=dependencia):
                self.assertNotIn(dependencia, codigo, dependencia)

    def test_reutiliza_el_centinela_en_lugar_de_recalcular_rutas(self) -> None:
        codigo = MODULO.read_text(encoding="utf-8")
        self.assertIn("from app.servicios.centinela import", codigo)
        for algoritmo in ("def _astar", "def buscar_ruta", "heapq"):
            with self.subTest(algoritmo=algoritmo):
                self.assertNotIn(algoritmo, codigo)


if __name__ == "__main__":
    unittest.main()
