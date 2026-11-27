#!/usr/bin/env python3
"""Pruebas de comportamiento del panel agregado (T33 · S7/S3).

Cubren las dos funciones **puras** de ``app/servicios/panel.py``:

- ``resumen_decisiones``: agregados de decisiones humanas ya autorizadas.
- ``vigilancia_modelo``: matriz de confusión y métricas del lote en vigilancia.

Reglas verificadas (las que la unidad declara):

- Entradas vacías producen conteos en cero, tasas y promedios en ``null`` y un
  umbral en ``null``; nunca una tasa inventada con denominador cero.
- Un ejemplo balanceado produce tasas exactas (``2/3`` de confirmación y
  ``2/3`` de precisión/recall), promedios y ``p90`` exactos.
- Se rechazan minutos negativos, decisiones fuera del catálogo y entradas de
  vigilancia incoherentes (``nan``/``inf``, booleanos como número, umbral
  múltiple) con un error **tipado** propio.
- El resultado no depende del orden de las filas: barajar las entradas produce
  el mismo ``como_dict`` **y el mismo orden de claves**.
- Ninguna clave de la salida —ni anidada— es un identificador de equipaje,
  alerta, vuelo o evento: el panel publica agregados y conteos, nunca un
  puntaje por fila.

Todas las entradas son sintéticas: no hay SQL, HTTP, base viva, ``datasets/``
ni dependencias nuevas.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/panel -v
"""

from __future__ import annotations

import json
import math
import random
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios.panel import (  # noqa: E402
    DECISIONES,
    ErrorPanel,
    ParVigilancia,
    RegistroDecision,
    ResumenDecisiones,
    VigilanciaModelo,
    resumen_decisiones,
    vigilancia_modelo,
)

#: Etiqueta del modelo de procedencia (§6.1).
MODELO = "SVM-RBF-C0.1"

#: Patrón de identificadores que el panel **no** puede publicar como clave.
_PATRON_IDENTIFICADOR = re.compile(r"^(BAG|ALT|VUE|EVT|INC|CAS)-")


def _registro(
    decision: str,
    tipo_alerta: str,
    aeropuerto: str,
    minutos: float,
    decidido_en: datetime | None = None,
) -> RegistroDecision:
    return RegistroDecision(
        decision=decision,
        tipo_alerta=tipo_alerta,
        aeropuerto=aeropuerto,
        minutos_hasta_decision=minutos,
        decidido_en=decidido_en,
    )


def _par(
    puntaje: float | None,
    incidencia_final: bool | None,
    *,
    umbral: float = 0.0,
    disponible: bool = True,
) -> ParVigilancia:
    return ParVigilancia(
        puntaje=puntaje,
        umbral=umbral,
        incidencia_final=incidencia_final,
        disponible=disponible,
    )


def _claves(valor: object) -> list[str]:
    """Todas las claves de un ``como_dict``, incluidas las anidadas."""
    encontradas: list[str] = []
    if isinstance(valor, dict):
        for clave, anidado in valor.items():
            encontradas.append(str(clave))
            encontradas.extend(_claves(anidado))
    elif isinstance(valor, (list, tuple)):
        for elemento in valor:
            encontradas.extend(_claves(elemento))
    return encontradas


class ResumenDecisionesVacioTest(unittest.TestCase):
    def test_sin_registros_produce_ceros_y_tasas_nulas(self) -> None:
        resumen = resumen_decisiones([])
        self.assertEqual(
            resumen.como_dict(),
            {
                "total": 0,
                "por_decision": {
                    "CONFIRMADA": 0,
                    "RECHAZADA": 0,
                    "ESCALADA": 0,
                },
                "por_regla": {},
                "tasa_confirmacion": None,
                "minutos_promedio": None,
                "minutos_p90": None,
                "pendientes": 0,
                "aeropuerto": None,
                "desde_utc": None,
            },
        )

    def test_solo_escaladas_no_inventan_tasa_de_confirmacion(self) -> None:
        resumen = resumen_decisiones(
            [_registro("ESCALADA", "CARGA_SIN_ESCANEO", "SCL", 5)]
        )
        datos = resumen.como_dict()
        self.assertIsNone(datos["tasa_confirmacion"])
        self.assertEqual(datos["pendientes"], 1)
        self.assertEqual(datos["minutos_promedio"], 5.0)
        self.assertEqual(datos["minutos_p90"], 5.0)


class ResumenDecisionesBalanceadoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.registros = [
            _registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "SCL", 2),
            _registro("CONFIRMADA", "ENTREGA_NO_CONFIRMADA", "SCL", 4),
            _registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "LIM", 6),
            _registro("CONFIRMADA", "ENTREGA_NO_CONFIRMADA", "LIM", 8),
            _registro("RECHAZADA", "CARGA_SIN_ESCANEO", "SCL", 10),
            _registro("RECHAZADA", "ENTREGA_NO_CONFIRMADA", "LIM", 12),
            _registro("ESCALADA", "CARGA_SIN_ESCANEO", "SCL", 14),
        ]

    def test_totales_tasa_promedio_p90_y_pendientes_exactos(self) -> None:
        datos = resumen_decisiones(self.registros).como_dict()
        self.assertEqual(datos["total"], 7)
        self.assertEqual(
            datos["por_decision"],
            {"CONFIRMADA": 4, "RECHAZADA": 2, "ESCALADA": 1},
        )
        self.assertEqual(
            datos["por_regla"],
            {"CARGA_SIN_ESCANEO": 4, "ENTREGA_NO_CONFIRMADA": 3},
        )
        self.assertAlmostEqual(datos["tasa_confirmacion"], 4 / 6)
        self.assertEqual(datos["minutos_promedio"], 8.0)
        self.assertEqual(datos["minutos_p90"], 14.0)
        self.assertEqual(datos["pendientes"], 1)

    def test_filtro_por_aeropuerto(self) -> None:
        datos = resumen_decisiones(self.registros, aeropuerto="LIM").como_dict()
        self.assertEqual(datos["aeropuerto"], "LIM")
        self.assertEqual(datos["total"], 3)
        self.assertEqual(
            datos["por_decision"],
            {"CONFIRMADA": 2, "RECHAZADA": 1, "ESCALADA": 0},
        )
        self.assertAlmostEqual(datos["tasa_confirmacion"], 2 / 3)

    def test_filtro_desde_utc_es_inclusivo(self) -> None:
        instantes = [
            datetime(2026, 7, 1, hour, tzinfo=timezone.utc) for hour in range(7)
        ]
        registros = [
            _registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "SCL", i, instante)
            for i, instante in enumerate(instantes)
        ]
        datos = resumen_decisiones(
            registros, desde_utc=datetime(2026, 7, 1, 5, tzinfo=timezone.utc)
        ).como_dict()
        self.assertEqual(datos["desde_utc"], "2026-07-01T05:00:00Z")
        self.assertEqual(datos["total"], 2)
        self.assertEqual(datos["por_decision"]["CONFIRMADA"], 2)


class ResumenDecisionesRechazoTest(unittest.TestCase):
    def test_minutos_negativos_son_un_error_tipado(self) -> None:
        with self.assertRaises(ErrorPanel):
            resumen_decisiones(
                [_registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "SCL", -1)]
            )

    def test_decision_desconocida_es_un_error_tipado(self) -> None:
        self.assertNotIn("PENDIENTE", DECISIONES)
        with self.assertRaises(ErrorPanel):
            resumen_decisiones(
                [_registro("PENDIENTE", "CARGA_SIN_ESCANEO", "SCL", 1)]
            )

    def test_minutos_booleanos_o_texto_son_un_error_tipado(self) -> None:
        for minutos in (True, "3", None, math.inf, math.nan):
            with self.subTest(minutos=minutos):
                with self.assertRaises(ErrorPanel):
                    resumen_decisiones(
                        [
                            RegistroDecision(
                                decision="CONFIRMADA",
                                tipo_alerta="CARGA_SIN_ESCANEO",
                                aeropuerto="SCL",
                                minutos_hasta_decision=minutos,
                            )
                        ]
                    )

    def test_aeropuerto_desconocido_es_un_error_tipado(self) -> None:
        with self.assertRaises(ErrorPanel):
            resumen_decisiones(self._registros(), aeropuerto="BOG")

    def test_desde_utc_sin_zona_es_un_error_tipado(self) -> None:
        with self.assertRaises(ErrorPanel):
            resumen_decisiones(
                self._registros(), desde_utc=datetime(2026, 7, 1, 5)
            )

    def test_filtrar_por_desde_sin_instante_en_el_registro_es_un_error(self) -> None:
        with self.assertRaises(ErrorPanel):
            resumen_decisiones(
                self._registros(),
                desde_utc=datetime(2026, 7, 1, 5, tzinfo=timezone.utc),
            )

    @staticmethod
    def _registros() -> list[RegistroDecision]:
        return [_registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "SCL", 1)]


class VigilanciaVaciaTest(unittest.TestCase):
    def test_sin_pares_los_conteos_son_cero_y_las_tasas_nulas(self) -> None:
        self.assertEqual(
            vigilancia_modelo([]).como_dict(),
            {
                "casos": 0,
                "con_puntaje": 0,
                "evaluados": 0,
                "verdaderos_positivos": 0,
                "falsos_positivos": 0,
                "verdaderos_negativos": 0,
                "falsos_negativos": 0,
                "excluidos": {"sin_puntaje": 0, "sin_desenlace": 0},
                "precision": None,
                "recall": None,
                "umbral": None,
                "modelo": MODELO,
            },
        )


class VigilanciaBalanceadaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.pares = [
            _par(0.5, True),  # verdadero positivo
            _par(0.2, True),  # verdadero positivo
            _par(0.1, False),  # falso positivo
            _par(-0.5, True),  # falso negativo
            _par(-0.2, False),  # verdadero negativo
            _par(-0.1, False),  # verdadero negativo
            _par(None, True),  # sin puntaje
            _par(0.3, None),  # sin desenlace
            _par(0.3, True, disponible=False),  # no disponible al corte
        ]

    def test_matriz_metricas_y_exclusiones_exactas(self) -> None:
        datos = vigilancia_modelo(self.pares).como_dict()
        self.assertEqual(datos["casos"], 9)
        self.assertEqual(datos["con_puntaje"], 7)
        self.assertEqual(datos["evaluados"], 6)
        self.assertEqual(datos["verdaderos_positivos"], 2)
        self.assertEqual(datos["falsos_positivos"], 1)
        self.assertEqual(datos["verdaderos_negativos"], 2)
        self.assertEqual(datos["falsos_negativos"], 1)
        self.assertEqual(
            datos["excluidos"], {"sin_puntaje": 2, "sin_desenlace": 1}
        )
        self.assertAlmostEqual(datos["precision"], 2 / 3)
        self.assertAlmostEqual(datos["recall"], 2 / 3)
        self.assertEqual(datos["umbral"], 0.0)
        self.assertEqual(datos["modelo"], MODELO)
        # La aritmética del panel cuadra sin doble conteo.
        self.assertEqual(
            datos["casos"],
            datos["con_puntaje"] + datos["excluidos"]["sin_puntaje"],
        )
        self.assertEqual(
            datos["con_puntaje"],
            datos["evaluados"] + datos["excluidos"]["sin_desenlace"],
        )

    def test_sin_positivos_predichos_la_precision_es_nula(self) -> None:
        pares = [_par(-0.1, False), _par(-0.2, True)]
        datos = vigilancia_modelo(pares).como_dict()
        self.assertIsNone(datos["precision"])
        self.assertEqual(datos["recall"], 0.0)

    def test_sin_positivos_reales_el_recall_es_nulo(self) -> None:
        pares = [_par(0.1, False), _par(-0.2, False)]
        datos = vigilancia_modelo(pares).como_dict()
        self.assertEqual(datos["precision"], 0.0)
        self.assertIsNone(datos["recall"])

    def test_el_umbral_es_inclusivo(self) -> None:
        # ``puntaje == umbral`` supera el umbral, igual que en ``riesgo.py``.
        datos = vigilancia_modelo([_par(0.0, True)]).como_dict()
        self.assertEqual(datos["verdaderos_positivos"], 1)


class VigilanciaRechazoTest(unittest.TestCase):
    def test_puntaje_no_finito_o_booleano_es_un_error_tipado(self) -> None:
        for puntaje in (math.nan, math.inf, -math.inf, True):
            with self.subTest(puntaje=puntaje):
                with self.assertRaises(ErrorPanel):
                    vigilancia_modelo(
                        [
                            ParVigilancia(
                                puntaje=puntaje,  # type: ignore[arg-type]
                                umbral=0.0,
                                incidencia_final=True,
                                disponible=True,
                            )
                        ]
                    )

    def test_umbral_no_finito_es_un_error_tipado(self) -> None:
        for umbral in (math.nan, math.inf, False):
            with self.subTest(umbral=umbral):
                with self.assertRaises(ErrorPanel):
                    vigilancia_modelo(
                        [
                            ParVigilancia(
                                puntaje=0.1,
                                umbral=umbral,  # type: ignore[arg-type]
                                incidencia_final=True,
                                disponible=True,
                            )
                        ]
                    )

    def test_desenlace_no_booleano_es_un_error_tipado(self) -> None:
        with self.assertRaises(ErrorPanel):
            vigilancia_modelo(
                [
                    ParVigilancia(
                        puntaje=0.1,
                        umbral=0.0,
                        incidencia_final="si",  # type: ignore[arg-type]
                        disponible=True,
                    )
                ]
            )

    def test_disponible_no_booleano_es_un_error_tipado(self) -> None:
        with self.assertRaises(ErrorPanel):
            vigilancia_modelo(
                [
                    ParVigilancia(
                        puntaje=0.1,
                        umbral=0.0,
                        incidencia_final=True,
                        disponible="si",  # type: ignore[arg-type]
                    )
                ]
            )

    def test_umbrales_distintos_en_el_mismo_lote_son_un_error_tipado(self) -> None:
        with self.assertRaises(ErrorPanel):
            vigilancia_modelo([_par(0.1, True), _par(0.1, True, umbral=0.2)])


class OrdenIndependienteTest(unittest.TestCase):
    def test_barajar_las_decisiones_no_cambia_la_salida(self) -> None:
        registros = [
            _registro("CONFIRMADA", "ENTREGA_NO_CONFIRMADA", "LIM", 3),
            _registro("RECHAZADA", "CARGA_SIN_ESCANEO", "SCL", 1),
            _registro("ESCALADA", "ENTREGA_NO_CONFIRMADA", "SCL", 9),
            _registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "LIM", 5),
            _registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "SCL", 7),
        ]
        esperado = json.dumps(resumen_decisiones(registros).como_dict())
        for semilla in range(5):
            barajados = list(registros)
            random.Random(semilla).shuffle(barajados)
            with self.subTest(semilla=semilla):
                self.assertEqual(
                    json.dumps(resumen_decisiones(barajados).como_dict()), esperado
                )

    def test_barajar_los_pares_no_cambia_la_salida(self) -> None:
        pares = [
            _par(0.5, True),
            _par(0.1, False),
            _par(-0.5, True),
            _par(-0.1, False),
            _par(None, True),
            _par(0.3, None),
        ]
        esperado = json.dumps(vigilancia_modelo(pares).como_dict())
        for semilla in range(5):
            barajados = list(pares)
            random.Random(semilla).shuffle(barajados)
            with self.subTest(semilla=semilla):
                self.assertEqual(
                    json.dumps(vigilancia_modelo(barajados).como_dict()), esperado
                )


class SinIdentificadoresTest(unittest.TestCase):
    def test_ninguna_clave_del_resumen_es_un_identificador(self) -> None:
        resumen = resumen_decisiones(
            [
                _registro("CONFIRMADA", "CARGA_SIN_ESCANEO", "SCL", 1),
                _registro("RECHAZADA", "ENTREGA_NO_CONFIRMADA", "LIM", 2),
            ]
        )
        claves = _claves(resumen.como_dict())
        self.assertTrue(claves)
        for clave in claves:
            with self.subTest(clave=clave):
                self.assertIsNone(_PATRON_IDENTIFICADOR.match(clave))

    def test_ninguna_clave_de_vigilancia_es_un_identificador_ni_un_puntaje(
        self,
    ) -> None:
        datos = vigilancia_modelo([_par(0.5, True), _par(-0.5, False)]).como_dict()
        claves = _claves(datos)
        self.assertTrue(claves)
        for clave in claves:
            with self.subTest(clave=clave):
                self.assertIsNone(_PATRON_IDENTIFICADOR.match(clave))
        # El umbral es el de la política, no un puntaje por fila.
        self.assertNotIn("puntaje", claves)
        self.assertNotIn("pares", json.dumps(datos))


class TipoDeRetornoTest(unittest.TestCase):
    def test_las_salidas_son_dataclases_con_como_dict(self) -> None:
        self.assertIsInstance(resumen_decisiones([]), ResumenDecisiones)
        self.assertIsInstance(vigilancia_modelo([]), VigilanciaModelo)
        for salida in (resumen_decisiones([]), vigilancia_modelo([])):
            with self.subTest(salida=type(salida).__name__):
                self.assertIsInstance(salida.como_dict(), dict)


if __name__ == "__main__":
    unittest.main()
