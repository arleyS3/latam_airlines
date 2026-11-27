#!/usr/bin/env python3
"""Pruebas de comportamiento de la proyección de estado de equipaje (T11 · S3).

Cubren la capa **pura** de ``AGENT.md`` §5.1/§9 sobre registros ya autorizados
(no hay autenticación, base de datos, caché ni HTTP en esta unidad):

- ``EstadoEquipaje`` con los nombres de campo, el orden y el formato del
  contrato (§4.1 ejemplo, §9 tipos, §2 fechas ISO-8601 UTC con ``Z`` y
  precisión de segundos);
- solo lecturas ``resultado_lectura = CONFIRMADO`` (§2 y §5.1);
- corte **inclusivo**: un evento exactamente en ``corte_utc`` es visible y uno
  posterior no;
- ``ultimo_escaneo`` es el **mismo** evento que el último de ``historial``:
  ``historial`` va en orden ascendente y se acota a los 20 eventos confirmados
  más recientes hasta el corte (los más antiguos se recortan, nunca los
  recientes);
- desempate determinista con el mismo instante: ``(fecha_hora_utc, evento_id)``,
  así que el resultado no depende del orden de entrada y el último evento
  elegido es el mismo en cada ejecución;
- sin lecturas al corte no hay afirmación de pérdida (``AGENT.md`` §2): nulos y
  ninguna clave ni texto que afirme pérdida;
- la incidencia se informa solo si ``fecha_reporte_utc <= corte`` y su
  ``estado_incidencia`` es el **ya derivado** por ``public.incidencia_visible``
  (022_rls §6): la proyección no pide ni publica ``fecha_resolucion_utc`` y no
  lo vuelve a derivar;
- los registros ya autorizados se consumen tal cual: un evento o una incidencia
  de otro equipaje es un error explícito, no un estado parcial silencioso.

Los casos históricos usan la proyección **commiteada** de T09
(``api/pruebas/paridad/fixtures.json``: ``referencia_historica`` como entrada y
``proyeccion_api.equipajes`` como salida esperada) y solo la leen. Los casos de
volumen, empate al segundo y ausencia de lecturas son sintéticos.

Ejecución::

    python3 -m unittest discover -s api/pruebas/estado -v
"""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

FIXTURES = Path(__file__).resolve().parents[1] / "paridad" / "fixtures.json"
MODULO = RAIZ_API / "app" / "servicios" / "estado.py"

#: Nombres, orden y forma del contrato (``AGENT.md`` §4.1 y §9).
CLAVES_ESTADO = [
    "equipaje_id",
    "vuelo_id",
    "corte_utc",
    "ultimo_escaneo",
    "historial",
    "incidencia",
]
CLAVES_ESCANEO = [
    "evento_id",
    "tipo_evento",
    "nodo_id",
    "aeropuerto",
    "fecha_hora_utc",
    "tecnologia",
]
CLAVES_INCIDENCIA = [
    "incidencia_id",
    "tipo_incidencia",
    "estado_incidencia",
    "fecha_reporte_utc",
]

#: Textos que afirmarían pérdida; el canal de pasajeros nunca los emite (§2).
AFIRMACIONES_DE_PERDIDA = ("perdida", "perdido", "pérdida", "extraviad", "PERDIDO")

#: Dependencias que esta capa pura no puede importar.
DEPENDENCIAS_PROHIBIDAS = (
    "psycopg",
    "fastapi",
    "starlette",
    "jwt",
    "httpx",
    "requests",
    "supabase",
    "from public",
    "select ",
    "insert ",
)


def _fixtures() -> dict:
    with FIXTURES.open(encoding="utf-8") as archivo:
        return json.load(archivo)


def _instante(texto: str) -> datetime:
    return datetime.fromisoformat(texto).astimezone(timezone.utc)


def _evento(
    evento_id: str,
    momento: datetime,
    *,
    equipaje_id: str = "BAG-000040",
    vuelo_id: str = "VUE-0001",
    resultado_lectura: str = "CONFIRMADO",
    tipo_evento: str = "CHECKIN",
    nodo_id: str = "SCL01",
    aeropuerto: str = "SCL",
    tecnologia: str = "QR",
):
    """Construye un ``EventoEscaneo`` de entrada con la forma de la tabla."""
    from app.servicios.estado import EventoEscaneo

    return EventoEscaneo(
        evento_id=evento_id,
        equipaje_id=equipaje_id,
        vuelo_id=vuelo_id,
        nodo_id=nodo_id,
        aeropuerto=aeropuerto,
        tipo_evento=tipo_evento,
        fecha_hora_utc=momento,
        tecnologia=tecnologia,
        resultado_lectura=resultado_lectura,
    )


def _equipaje(equipaje_id: str = "BAG-000040", vuelo_id: str = "VUE-0001"):
    from app.servicios.estado import EquipajeAutorizado

    return EquipajeAutorizado(equipaje_id=equipaje_id, vuelo_id=vuelo_id)


def _incidencia(
    *,
    incidencia_id: str = "INC-00251",
    equipaje_id: str = "BAG-007547",
    vuelo_id: str = "VUE-0152",
    fecha_reporte_utc: str = "2026-09-10T04:00:00+00:00",
    tipo_incidencia: str = "NO_ENTREGADO_EN_PLAZO",
    estado_incidencia: str = "EN_INVESTIGACION",
):
    """Construye una fila ya derivada, como la publica ``incidencia_visible``."""
    from app.servicios.estado import IncidenciaVisible

    return IncidenciaVisible(
        incidencia_id=incidencia_id,
        equipaje_id=equipaje_id,
        vuelo_id=vuelo_id,
        fecha_reporte_utc=_instante(fecha_reporte_utc),
        tipo_incidencia=tipo_incidencia,
        estado_incidencia=estado_incidencia,
    )


def _incidencia_visible(crudo: dict, corte: datetime):
    """Deriva la fila de ``incidencia_visible`` al corte (regla de 002_rls §6).

    Replica en la prueba la regla de la vista para *construir la entrada*: el
    estado se adelanta solo desde la resolución (borde inclusivo) y la fecha de
    resolución no viaja a esta capa.
    """
    resolucion = crudo.get("fecha_resolucion_utc")
    estado = (
        "RESUELTA"
        if resolucion and _instante(resolucion) <= corte
        else "EN_INVESTIGACION"
    )
    return _incidencia(
        incidencia_id=crudo["incidencia_id"],
        equipaje_id=crudo["equipaje_id"],
        vuelo_id=crudo["vuelo_id"],
        fecha_reporte_utc=crudo["fecha_reporte_utc"],
        tipo_incidencia=crudo["tipo_incidencia"],
        estado_incidencia=estado,
    )


def _entradas_historicas(codigo: str, corte: datetime):
    """Entradas ya autorizadas del equipaje al corte, desde los fixtures de T09."""
    referencia = _fixtures()["referencia_historica"]
    eventos = [
        _evento(
            crudo["evento_id"],
            _instante(crudo["fecha_hora_utc"]),
            equipaje_id=crudo["equipaje_id"],
            vuelo_id=crudo["vuelo_id"],
            resultado_lectura=crudo["resultado_lectura"],
            tipo_evento=crudo["tipo_evento"],
            nodo_id=crudo["nodo_id"],
            aeropuerto=crudo["aeropuerto"],
            tecnologia=crudo["tecnologia"],
        )
        for crudo in referencia["eventos_escaneo"].get(codigo, [])
    ]
    incidencias = [
        _incidencia_visible(crudo, corte)
        for crudo in referencia["incidencias"]
        if crudo["equipaje_id"] == codigo
    ]
    return eventos, incidencias


class ProyeccionHistorica(unittest.TestCase):
    """La salida coincide exactamente con la proyección fijada en T09."""

    def test_reproduce_las_seis_proyecciones_fijadas(self):
        from app.servicios.estado import proyectar_estado

        casos = _fixtures()["proyeccion_api"]["equipajes"]
        self.assertEqual(len(casos), 6, "fixtures de T09 incompletos")
        for caso in casos:
            with self.subTest(equipaje=caso["equipaje_id"], corte=caso["corte_utc"]):
                corte = _instante(caso["corte_utc"])
                eventos, incidencias = _entradas_historicas(
                    caso["equipaje_id"], corte
                )
                equipaje = _equipaje(caso["equipaje_id"], caso["esperado"]["vuelo_id"])
                estado = proyectar_estado(equipaje, corte, eventos, incidencias)
                self.assertEqual(estado.como_dict(), caso["esperado"])

    def test_fechas_del_contrato_en_utc_con_z_y_segundos(self):
        from app.servicios.estado import proyectar_estado

        caso = _fixtures()["proyeccion_api"]["equipajes"][0]
        corte = _instante(caso["corte_utc"])
        eventos, incidencias = _entradas_historicas(caso["equipaje_id"], corte)
        estado = proyectar_estado(_equipaje(), corte, eventos, incidencias)

        self.assertEqual(estado.como_dict()["corte_utc"], "2026-07-01T17:36:00Z")
        for escaneo in estado.como_dict()["historial"]:
            fecha = escaneo["fecha_hora_utc"]
            self.assertTrue(fecha.endswith("Z"), fecha)
            self.assertNotIn("+00:00", fecha)
            self.assertEqual(len(fecha), len("2026-07-01T17:16:00Z"))

    def test_conserva_nombres_y_orden_de_campo_del_contrato(self):
        from app.servicios.estado import proyectar_estado

        caso = [
            caso
            for caso in _fixtures()["proyeccion_api"]["equipajes"]
            if caso["esperado"]["incidencia"] is not None
        ][0]
        corte = _instante(caso["corte_utc"])
        eventos, incidencias = _entradas_historicas(caso["equipaje_id"], corte)
        equipaje = _equipaje(caso["equipaje_id"], caso["esperado"]["vuelo_id"])
        datos = proyectar_estado(equipaje, corte, eventos, incidencias).como_dict()

        self.assertEqual(list(datos), CLAVES_ESTADO)
        self.assertEqual(list(datos["ultimo_escaneo"]), CLAVES_ESCANEO)
        self.assertEqual(list(datos["historial"][0]), CLAVES_ESCANEO)
        self.assertEqual(list(datos["incidencia"]), CLAVES_INCIDENCIA)

    def test_incidencia_visible_al_corte_del_reporte_y_no_antes(self):
        from app.servicios.estado import proyectar_estado

        antes = _instante("2026-09-10T03:59:59Z")
        reporte = _instante("2026-09-10T04:00:00Z")
        resolucion = _instante("2026-09-10T05:52:00Z")
        equipaje = _equipaje("BAG-007547", "VUE-0152")
        eventos, _ = _entradas_historicas("BAG-007547", resolucion)
        referencia = _fixtures()["referencia_historica"]["incidencias"][0]

        al_antes = proyectar_estado(
            equipaje, antes, eventos, [_incidencia_visible(referencia, antes)]
        )
        self.assertIsNone(al_antes.incidencia)

        en_reporte = proyectar_estado(
            equipaje, reporte, eventos, [_incidencia_visible(referencia, reporte)]
        )
        self.assertEqual(en_reporte.como_dict()["incidencia"]["estado_incidencia"],
                         "EN_INVESTIGACION")
        self.assertEqual(
            list(en_reporte.como_dict()["incidencia"]), CLAVES_INCIDENCIA
        )
        self.assertNotIn("fecha_resolucion_utc", en_reporte.como_dict()["incidencia"])

        en_resolucion = proyectar_estado(
            equipaje,
            resolucion,
            eventos,
            [_incidencia_visible(referencia, resolucion)],
        )
        self.assertEqual(
            en_resolucion.como_dict()["incidencia"]["estado_incidencia"], "RESUELTA"
        )

    def test_no_rederiva_el_estado_derivado_por_la_vista(self):
        from app.servicios.estado import proyectar_estado

        corte = _instante("2026-09-10T04:00:00Z")
        equipaje = _equipaje("BAG-007547", "VUE-0152")
        eventos, _ = _entradas_historicas("BAG-007547", corte)
        derivada = _incidencia(estado_incidencia="RESUELTA")

        estado = proyectar_estado(equipaje, corte, eventos, [derivada])
        self.assertEqual(
            estado.como_dict()["incidencia"]["estado_incidencia"], "RESUELTA"
        )

    def test_el_equipaje_documentado_publica_un_solo_escaneo(self):
        from app.servicios.estado import proyectar_estado

        corte = _instante("2026-07-01T17:36:00Z")
        eventos, incidencias = _entradas_historicas("BAG-000040", corte)
        datos = proyectar_estado(
            _equipaje(), corte, eventos, incidencias
        ).como_dict()

        self.assertEqual(
            [escaneo["evento_id"] for escaneo in datos["historial"]],
            ["EVT-0000226"],
        )
        self.assertEqual(datos["ultimo_escaneo"], datos["historial"][-1])
        self.assertIsNone(datos["incidencia"])


class VolumenYDesempate(unittest.TestCase):
    """Recorte a 20, corte inclusivo y empate determinista al segundo."""

    def test_conserva_los_20_confirmados_mas_recientes(self):
        from app.servicios.estado import LIMITE_HISTORIAL, proyectar_estado

        self.assertEqual(LIMITE_HISTORIAL, 20)
        eventos = [
            _evento(
                f"EVT-{numero:07d}",
                datetime(2026, 7, 1, 12, numero, tzinfo=timezone.utc),
            )
            for numero in range(1, 26)
        ]
        corte = datetime(2026, 7, 2, tzinfo=timezone.utc)
        estado = proyectar_estado(_equipaje(), corte, eventos)

        self.assertEqual(len(estado.historial), LIMITE_HISTORIAL)
        self.assertEqual(
            [escaneo.evento_id for escaneo in estado.historial],
            [f"EVT-{numero:07d}" for numero in range(6, 26)],
        )
        self.assertIs(estado.ultimo_escaneo, estado.historial[-1])
        self.assertEqual(
            estado.como_dict()["ultimo_escaneo"]["evento_id"], "EVT-0000025"
        )

    def test_el_corte_es_inclusivo_y_recorta_antes_de_limitar(self):
        from app.servicios.estado import proyectar_estado

        eventos = [
            _evento(
                f"EVT-{numero:07d}",
                datetime(2026, 7, 1, 12, numero, tzinfo=timezone.utc),
            )
            for numero in range(1, 31)
        ]
        corte = datetime(2026, 7, 1, 12, 25, tzinfo=timezone.utc)
        estado = proyectar_estado(_equipaje(), corte, eventos)

        self.assertEqual(
            [escaneo.evento_id for escaneo in estado.historial],
            [f"EVT-{numero:07d}" for numero in range(6, 26)],
        )
        self.assertEqual(estado.como_dict()["ultimo_escaneo"]["evento_id"],
                         "EVT-0000025")
        self.assertEqual(
            estado.como_dict()["ultimo_escaneo"]["fecha_hora_utc"],
            "2026-07-01T12:25:00Z",
        )

    def test_empate_al_segundo_usa_evento_id_y_es_estable(self):
        from app.servicios.estado import proyectar_estado

        momento = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        desordenados = [
            _evento("EVT-0000102", momento),
            _evento("EVT-0000100", momento),
            _evento("EVT-0000101", momento),
        ]
        corte = datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc)

        primero = proyectar_estado(_equipaje(), corte, desordenados)
        segundo = proyectar_estado(
            _equipaje(), corte, list(reversed(desordenados))
        )

        self.assertEqual(
            [escaneo.evento_id for escaneo in primero.historial],
            ["EVT-0000100", "EVT-0000101", "EVT-0000102"],
        )
        self.assertEqual(primero.como_dict(), segundo.como_dict())
        self.assertEqual(
            primero.como_dict()["ultimo_escaneo"]["evento_id"], "EVT-0000102"
        )
        self.assertIs(primero.ultimo_escaneo, primero.historial[-1])

    def test_descarta_lecturas_no_confirmadas(self):
        from app.servicios.estado import proyectar_estado

        corte = datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc)
        eventos = [
            _evento("EVT-0000200", datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc)),
            _evento(
                "EVT-0000201",
                datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc),
                resultado_lectura="NO_LEIDO",
            ),
        ]
        estado = proyectar_estado(_equipaje(), corte, eventos)

        self.assertEqual(
            [escaneo.evento_id for escaneo in estado.historial], ["EVT-0000200"]
        )
        self.assertEqual(
            estado.como_dict()["ultimo_escaneo"]["evento_id"], "EVT-0000200"
        )

    def test_orden_de_entrada_no_altera_el_estado(self):
        from app.servicios.estado import proyectar_estado

        eventos = [
            _evento(
                f"EVT-{numero:07d}",
                datetime(2026, 7, 1, 12, numero // 3, tzinfo=timezone.utc),
            )
            for numero in range(1, 26)
        ]
        corte = datetime(2026, 7, 2, tzinfo=timezone.utc)

        directo = proyectar_estado(_equipaje(), corte, eventos).como_dict()
        invertido = proyectar_estado(
            _equipaje(), corte, list(reversed(eventos))
        ).como_dict()
        self.assertEqual(directo, invertido)


class SinLecturasAlCorte(unittest.TestCase):
    """Ausencia de escaneo no es pérdida: solo ``null`` y una lista vacía."""

    def test_sin_eventos_no_afirma_perdida(self):
        from app.servicios.estado import proyectar_estado

        corte = datetime(2026, 7, 1, 17, 15, 59, tzinfo=timezone.utc)
        estado = proyectar_estado(
            _equipaje(),
            corte,
            [
                _evento(
                    "EVT-0000226", datetime(2026, 7, 1, 17, 16, tzinfo=timezone.utc)
                )
            ],
        )
        datos = estado.como_dict()

        self.assertIsNone(datos["ultimo_escaneo"])
        self.assertEqual(datos["historial"], [])
        self.assertIsNone(datos["incidencia"])
        self.assertEqual(list(datos), CLAVES_ESTADO)

        serializado = json.dumps(datos, ensure_ascii=False).lower()
        for afirmacion in AFIRMACIONES_DE_PERDIDA:
            self.assertNotIn(afirmacion.lower(), serializado)

    def test_sin_entradas_en_absoluto(self):
        from app.servicios.estado import proyectar_estado

        corte = datetime(2026, 7, 1, 17, 36, tzinfo=timezone.utc)
        datos = proyectar_estado(_equipaje(), corte, []).como_dict()

        self.assertEqual(
            datos,
            {
                "equipaje_id": "BAG-000040",
                "vuelo_id": "VUE-0001",
                "corte_utc": "2026-07-01T17:36:00Z",
                "ultimo_escaneo": None,
                "historial": [],
                "incidencia": None,
            },
        )


class EntradasYaAutorizadas(unittest.TestCase):
    """La capa pura consume proyecciones ya derivadas y falla ante mezclas."""

    def test_no_acepta_la_fecha_de_resolucion_privada(self):
        from app.servicios.estado import IncidenciaVisible

        with self.assertRaises(TypeError):
            IncidenciaVisible(
                incidencia_id="INC-00251",
                equipaje_id="BAG-007547",
                vuelo_id="VUE-0152",
                fecha_reporte_utc=_instante("2026-09-10T04:00:00Z"),
                tipo_incidencia="NO_ENTREGADO_EN_PLAZO",
                estado_incidencia="EN_INVESTIGACION",
                fecha_resolucion_utc=_instante("2026-09-10T05:52:00Z"),
            )

    def test_estado_derivado_fuera_de_catalogo_falla(self):
        from app.servicios.estado import ErrorProyeccion

        with self.assertRaises(ErrorProyeccion):
            _incidencia(estado_incidencia="EN_REVISION")

    def test_evento_de_otro_equipaje_falla(self):
        from app.servicios.estado import ErrorProyeccion, proyectar_estado

        corte = datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc)
        ajeno = _evento(
            "EVT-0000300",
            datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc),
            equipaje_id="BAG-000041",
        )
        with self.assertRaises(ErrorProyeccion):
            proyectar_estado(_equipaje(), corte, [ajeno])

    def test_incidencia_de_otro_equipaje_falla(self):
        from app.servicios.estado import ErrorProyeccion, proyectar_estado

        corte = _instante("2026-09-10T04:00:00Z")
        ajena = _incidencia(equipaje_id="BAG-000040", vuelo_id="VUE-0001")
        with self.assertRaises(ErrorProyeccion):
            proyectar_estado(
                _equipaje("BAG-007547", "VUE-0152"), corte, [], [ajena]
            )

    def test_corte_sin_zona_falla(self):
        from app.servicios.estado import ErrorProyeccion, proyectar_estado

        with self.assertRaises(ErrorProyeccion):
            proyectar_estado(
                _equipaje(), datetime(2026, 7, 1, 17, 36), []
            )

    def test_no_importa_base_de_datos_http_ni_auth(self):
        codigo = MODULO.read_text(encoding="utf-8").lower()
        for dependencia in DEPENDENCIAS_PROHIBIDAS:
            self.assertNotIn(dependencia, codigo, dependencia)


if __name__ == "__main__":
    unittest.main()
