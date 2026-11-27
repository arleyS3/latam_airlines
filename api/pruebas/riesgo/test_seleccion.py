#!/usr/bin/env python3
"""Pruebas de comportamiento de la variante ``riesgo`` del Centinela (T16 · S7-S8).

Cubren la capa **pura** de ``AGENT.md`` §6.1/§5.4: selección y serialización del
puntaje SVM opcional a partir de un registro de puntaje **persistido** que
inyecta el llamador (o ``None``). No hay SQL, HTTP, autenticación, caché,
inferencia, lectura de ``datasets/`` ni dependencias nuevas.

Reglas verificadas:

- **Disponibilidad exacta**: ``disponible: true`` solo si el registro existe,
  coincide en el par exacto ``equipaje_id`` + ``vuelo_id``, declara el modelo de
  procedencia, tiene margen y umbral finitos, trae ``corte_utc`` y
  ``disponible_desde`` con zona horaria **UTC evidenciada**, y ambos son
  ``<= fecha_alerta_utc``; además el puntaje no puede estar disponible antes del
  corte de sus propias predictivas (``disponible_desde >= corte_utc``).
- **Comparaciones inclusivas**: un corte, una disponibilidad o un margen
  exactamente iguales al límite siguen siendo válidos (``<=`` y ``>=``).
- **Degradación segura**: ausencia, incoherencia o falta de evidencia producen
  la variante ``disponible: false`` con el ``motivo`` del contrato y **ningún**
  detalle de puntaje; nunca una excepción, nunca un instante inventado.
- **Canal**: la forma disponible solo se publica al rol ``operador`` después de
  que el llamador resolvió el acceso; ``pasajero``, ``presentador`` y cualquier
  rol desconocido no reciben la clave ``riesgo`` (``None``), ni siquiera cuando
  el puntaje sería elegible (``AGENT.md`` §8).
- **Serialización**: los seis nombres y el orden de §5.4, ``corte_utc`` en
  ISO-8601 UTC con ``Z`` y precisión de segundos (§4.2) mediante la función ya
  existente de ``app/servicios/estado.py``; el ``motivo`` no disponible se
  reutiliza de ``app/servicios/rampa.py``.

Todos los casos son **sintéticos** (ningún archivo de ``datasets/``, ninguna
predicción por fila).

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/riesgo -v
"""

from __future__ import annotations

import json
import math
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

MODULO = RAIZ_API / "app" / "servicios" / "riesgo.py"

from app.servicios import estado, rampa  # noqa: E402
from app.servicios.riesgo import (  # noqa: E402
    CAUSA_ALERTA_NO_EVIDENCIADA,
    CAUSA_CORTE_NO_EVIDENCIADO,
    CAUSA_CORTE_POSTERIOR_ALERTA,
    CAUSA_DISPONIBLE_ANTES_DEL_CORTE,
    CAUSA_DISPONIBLE_DESPUES_ALERTA,
    CAUSA_DISPONIBLE_DESDE_NO_EVIDENCIADO,
    CAUSA_EQUIPAJE_DISTINTO,
    CAUSA_MODELO_NO_VERIFICADO,
    CAUSA_PUNTAJE_NO_FINITO,
    CAUSA_SIN_REGISTRO,
    CAUSA_UMBRAL_NO_FINITO,
    CAUSA_VUELO_DISTINTO,
    CAUSAS,
    CLAVES_RIESGO_DISPONIBLE,
    MODELO_ESPERADO,
    PuntajePersistido,
    RiesgoDisponible,
    puede_ver_puntaje,
    seleccionar_riesgo,
)

#: Instante de alerta de referencia (sintético), en UTC.
ALERTA = datetime(2026, 7, 1, 17, 36, tzinfo=timezone.utc)

#: Nombres y orden de §5.4 para la variante disponible.
CLAVES_ESPERADAS = [
    "disponible",
    "puntaje",
    "umbral",
    "supera_umbral",
    "modelo",
    "corte_utc",
]

#: Claves de puntaje que la variante no disponible **no** puede publicar.
CLAVES_DE_PUNTAJE = ("puntaje", "umbral", "supera_umbral", "modelo")

#: Dependencias prohibidas en esta capa pura (ni SQL, ni HTTP, ni inferencia).
DEPENDENCIAS_PROHIBIDAS = (
    "psycopg",
    "fastapi",
    "starlette",
    "jwt",
    "httpx",
    "requests",
    "supabase",
    "sklearn",
    "numpy",
    "pandas",
    "select ",
    "insert ",
)


def _alerta(**cambios: object) -> dict[str, object]:
    """Datos de la alerta que el llamador ya autorizó; solo cambia lo examinado."""
    datos: dict[str, object] = {
        "equipaje_id": "BAG-000123",
        "vuelo_id": "VUE-0042",
        "fecha_alerta_utc": ALERTA,
    }
    datos.update(cambios)
    return datos


def _registro(**cambios: object) -> PuntajePersistido:
    """Registro de puntaje persistido elegible por defecto (sintético)."""
    datos: dict[str, object] = {
        "equipaje_id": "BAG-000123",
        "vuelo_id": "VUE-0042",
        "puntaje": -0.4127,
        "umbral": -0.2381,
        "modelo": MODELO_ESPERADO,
        "corte_utc": ALERTA - timedelta(minutes=66),
        "disponible_desde": ALERTA - timedelta(minutes=51),
    }
    datos.update(cambios)
    return PuntajePersistido(**datos)  # type: ignore[arg-type]


def _como_dict(variante: object) -> dict[str, object]:
    assert variante is not None
    return variante.como_dict()  # type: ignore[attr-defined]


class PruebasVarianteDisponible(unittest.TestCase):
    """Registro elegible para un operador: forma exacta de §5.4."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.variante = seleccionar_riesgo(
            _registro(), rol="operador", **_alerta()  # type: ignore[arg-type]
        )
        cls.datos = _como_dict(cls.variante)

    def test_devuelve_la_variante_disponible(self) -> None:
        self.assertIsInstance(self.variante, RiesgoDisponible)
        self.assertIs(self.datos["disponible"], True)
        self.assertIs(self.variante.disponible, True)

    def test_claves_y_orden_del_contrato(self) -> None:
        self.assertEqual(list(self.datos), CLAVES_ESPERADAS)
        self.assertEqual(list(self.datos), list(CLAVES_RIESGO_DISPONIBLE))

    def test_conserva_el_margen_y_el_umbral_persistidos(self) -> None:
        self.assertEqual(self.datos["puntaje"], -0.4127)
        self.assertEqual(self.datos["umbral"], -0.2381)
        self.assertEqual(self.datos["modelo"], MODELO_ESPERADO)
        self.assertEqual(MODELO_ESPERADO, "SVM-RBF-C0.1")

    def test_supera_umbral_informa_y_no_decide(self) -> None:
        self.assertIs(self.datos["supera_umbral"], False)
        self.assertNotIn("decision", self.datos)

    def test_corte_en_el_formato_del_contrato(self) -> None:
        self.assertEqual(self.datos["corte_utc"], "2026-07-01T16:30:00Z")
        self.assertEqual(
            self.datos["corte_utc"],
            estado.formatear_utc(_registro().corte_utc),  # type: ignore[arg-type]
        )

    def test_no_publica_motivo_ni_otros_campos(self) -> None:
        self.assertNotIn("motivo", self.datos)
        self.assertNotIn("disponible_desde", self.datos)
        self.assertEqual(len(self.datos), 6)

    def test_serializa_a_json_sin_conversiones_extra(self) -> None:
        texto = json.dumps(self.datos, ensure_ascii=False)
        self.assertEqual(json.loads(texto), self.datos)

    def test_es_determinista(self) -> None:
        otra = seleccionar_riesgo(
            _registro(), rol="operador", **_alerta()  # type: ignore[arg-type]
        )
        self.assertEqual(_como_dict(otra), self.datos)

    def test_no_modifica_el_registro_de_entrada(self) -> None:
        registro = _registro()
        seleccionar_riesgo(registro, rol="operador", **_alerta())  # type: ignore[arg-type]
        self.assertEqual(registro, _registro())


class PruebasUmbralInclusivo(unittest.TestCase):
    """``supera_umbral`` compara de forma inclusiva (``>=``)."""

    def test_margen_igual_al_umbral_supera(self) -> None:
        datos = _como_dict(
            seleccionar_riesgo(
                _registro(puntaje=-0.2381, umbral=-0.2381),
                rol="operador",
                **_alerta(),  # type: ignore[arg-type]
            )
        )
        self.assertIs(datos["supera_umbral"], True)

    def test_margen_por_debajo_del_umbral_no_supera(self) -> None:
        datos = _como_dict(
            seleccionar_riesgo(
                _registro(puntaje=-0.2382),
                rol="operador",
                **_alerta(),  # type: ignore[arg-type]
            )
        )
        self.assertIs(datos["supera_umbral"], False)


class PruebasInstantesInclusivos(unittest.TestCase):
    """Corte y disponibilidad comparan ``<=``/``>=`` sin margen de tolerancia."""

    def _variante(self, **cambios: object) -> object:
        return seleccionar_riesgo(
            _registro(**cambios), rol="operador", **_alerta()  # type: ignore[arg-type]
        )

    def test_corte_igual_al_instante_de_alerta_sigue_disponible(self) -> None:
        datos = _como_dict(self._variante(corte_utc=ALERTA, disponible_desde=ALERTA))
        self.assertIs(datos["disponible"], True)
        self.assertEqual(datos["corte_utc"], "2026-07-01T17:36:00Z")

    def test_disponibilidad_igual_al_instante_de_alerta_sigue_disponible(self) -> None:
        datos = _como_dict(self._variante(disponible_desde=ALERTA))
        self.assertIs(datos["disponible"], True)

    def test_disponibilidad_igual_al_corte_de_predictivas_sigue_disponible(self) -> None:
        corte = ALERTA - timedelta(minutes=60)
        datos = _como_dict(self._variante(corte_utc=corte, disponible_desde=corte))
        self.assertIs(datos["disponible"], True)

    def test_compara_en_utc_aunque_el_instante_llegue_en_otra_zona(self) -> None:
        # -05:00 con el mismo instante absoluto: la comparación es por instante.
        datos = _como_dict(
            self._variante(
                corte_utc=(ALERTA - timedelta(minutes=66)).astimezone(
                    timezone(timedelta(hours=-5))
                )
            )
        )
        self.assertIs(datos["disponible"], True)
        self.assertEqual(datos["corte_utc"], "2026-07-01T16:30:00Z")


class PruebasVarianteNoDisponible(unittest.TestCase):
    """Todo lo demás degrada con el ``motivo`` del contrato y sin puntaje."""

    def _verificar(self, variante: object, causa: str) -> None:
        self.assertIsNotNone(variante)
        assert variante is not None
        self.assertIsInstance(variante, rampa.RiesgoNoDisponible)
        self.assertNotIsInstance(variante, RiesgoDisponible)
        datos = _como_dict(variante)
        self.assertEqual(
            datos,
            {
                "disponible": False,
                "motivo": rampa.RIESGO_NO_DISPONIBLE_MOTIVO,
            },
        )
        self.assertEqual(list(datos), ["disponible", "motivo"])
        self.assertEqual(
            datos["motivo"],
            "La predicción no estaba disponible al corte de la alerta.",
        )
        self.assertEqual(variante.causa, causa)  # type: ignore[attr-defined]
        self.assertIn(causa, CAUSAS)
        for clave in CLAVES_DE_PUNTAJE:
            with self.subTest(clave=clave):
                self.assertNotIn(clave, datos)

    def _seleccion(self, registro: object, **alerta: object) -> object:
        return seleccionar_riesgo(
            registro,  # type: ignore[arg-type]
            rol="operador",
            **_alerta(**alerta),  # type: ignore[arg-type]
        )

    def test_sin_registro(self) -> None:
        self._verificar(self._seleccion(None), CAUSA_SIN_REGISTRO)

    def test_equipaje_distinto(self) -> None:
        self._verificar(
            self._seleccion(_registro(equipaje_id="BAG-000124")),
            CAUSA_EQUIPAJE_DISTINTO,
        )

    def test_vuelo_distinto(self) -> None:
        self._verificar(
            self._seleccion(_registro(vuelo_id="VUE-0043")), CAUSA_VUELO_DISTINTO
        )

    def test_el_par_exacto_no_admite_otra_maleta_ni_otro_vuelo(self) -> None:
        alerta = {"equipaje_id": "BAG-000124", "vuelo_id": "VUE-0043"}
        self._verificar(
            self._seleccion(_registro(), **alerta), CAUSA_EQUIPAJE_DISTINTO
        )

    def test_modelo_de_procedencia_distinto(self) -> None:
        for modelo in ("SVM-RBF-C1.0", "SVM-LINEAL", "svm-rbf-c0.1", "", None, 1):
            with self.subTest(modelo=modelo):
                self._verificar(
                    self._seleccion(_registro(modelo=modelo)),
                    CAUSA_MODELO_NO_VERIFICADO,
                )

    def test_margen_no_finito(self) -> None:
        for puntaje in (math.nan, math.inf, -math.inf, None, "0.5", True):
            with self.subTest(puntaje=puntaje):
                self._verificar(
                    self._seleccion(_registro(puntaje=puntaje)),
                    CAUSA_PUNTAJE_NO_FINITO,
                )

    def test_umbral_no_finito(self) -> None:
        for umbral in (math.nan, math.inf, -math.inf, None, "0.5", False):
            with self.subTest(umbral=umbral):
                self._verificar(
                    self._seleccion(_registro(umbral=umbral)),
                    CAUSA_UMBRAL_NO_FINITO,
                )

    def test_corte_sin_zona_horaria(self) -> None:
        for corte in (datetime(2026, 7, 1, 16, 30), None, "2026-07-01T16:30:00Z"):
            with self.subTest(corte=corte):
                self._verificar(
                    self._seleccion(_registro(corte_utc=corte)),
                    CAUSA_CORTE_NO_EVIDENCIADO,
                )

    def test_disponible_desde_sin_evidencia(self) -> None:
        for disponible in (None, datetime(2026, 7, 1, 16, 45), "2026-07-01T16:45:00Z"):
            with self.subTest(disponible_desde=disponible):
                self._verificar(
                    self._seleccion(_registro(disponible_desde=disponible)),
                    CAUSA_DISPONIBLE_DESDE_NO_EVIDENCIADO,
                )

    def test_corte_posterior_al_instante_de_alerta(self) -> None:
        self._verificar(
            self._seleccion(_registro(corte_utc=ALERTA + timedelta(seconds=1))),
            CAUSA_CORTE_POSTERIOR_ALERTA,
        )

    def test_disponibilidad_posterior_al_instante_de_alerta(self) -> None:
        self._verificar(
            self._seleccion(
                _registro(disponible_desde=ALERTA + timedelta(seconds=1))
            ),
            CAUSA_DISPONIBLE_DESPUES_ALERTA,
        )

    def test_disponibilidad_anterior_al_corte_de_predictivas(self) -> None:
        corte = ALERTA - timedelta(minutes=30)
        self._verificar(
            self._seleccion(
                _registro(
                    corte_utc=corte,
                    disponible_desde=corte - timedelta(seconds=1),
                )
            ),
            CAUSA_DISPONIBLE_ANTES_DEL_CORTE,
        )

    def test_instante_de_alerta_sin_evidencia(self) -> None:
        for alerta in (datetime(2026, 7, 1, 17, 36), None, "2026-07-01T17:36:00Z"):
            with self.subTest(fecha_alerta_utc=alerta):
                self._verificar(
                    self._seleccion(_registro(), fecha_alerta_utc=alerta),
                    CAUSA_ALERTA_NO_EVIDENCIADA,
                )


class PruebasCanalPorRol(unittest.TestCase):
    """Solo el operador recibe la forma disponible, y tras el chequeo del llamador."""

    def test_el_operador_recibe_la_variante_elegible(self) -> None:
        variante = seleccionar_riesgo(
            _registro(), rol="operador", **_alerta()  # type: ignore[arg-type]
        )
        self.assertIsInstance(variante, RiesgoDisponible)
        self.assertIs(puede_ver_puntaje("operador"), True)

    def test_el_operador_recibe_la_variante_no_disponible_si_no_es_elegible(self) -> None:
        variante = seleccionar_riesgo(
            None, rol="operador", **_alerta()  # type: ignore[arg-type]
        )
        self.assertIsInstance(variante, rampa.RiesgoNoDisponible)

    def test_pasajero_y_presentador_no_reciben_la_clave(self) -> None:
        for rol in ("pasajero", "presentador"):
            with self.subTest(rol=rol):
                self.assertIsNone(
                    seleccionar_riesgo(
                        _registro(), rol=rol, **_alerta()  # type: ignore[arg-type]
                    )
                )
                self.assertIs(puede_ver_puntaje(rol), False)

    def test_roles_desconocidos_se_cierran(self) -> None:
        for rol in ("admin", "", "OPERADOR  ", None, 1):
            with self.subTest(rol=rol):
                self.assertIsNone(
                    seleccionar_riesgo(
                        _registro(), rol=rol, **_alerta()  # type: ignore[arg-type]
                    )
                )
                self.assertIs(puede_ver_puntaje(rol), False)

    def test_ningun_rol_sin_permiso_recibe_detalle_de_puntaje(self) -> None:
        for rol in ("pasajero", "presentador", "desconocido"):
            with self.subTest(rol=rol):
                variante = seleccionar_riesgo(
                    _registro(), rol=rol, **_alerta()  # type: ignore[arg-type]
                )
                self.assertIsNone(variante)
                self.assertFalse(json.dumps(variante) != "null")


class PruebasCapaPura(unittest.TestCase):
    """Sin SQL, HTTP, auth, inferencia ni lectura de datos crudos."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.codigo = MODULO.read_text(encoding="utf-8")

    def test_no_importa_base_de_datos_http_ni_modelos(self) -> None:
        minusculas = self.codigo.lower()
        for dependencia in DEPENDENCIAS_PROHIBIDAS:
            with self.subTest(dependencia=dependencia):
                self.assertNotIn(dependencia, minusculas, dependencia)

    def test_no_lee_datos_crudos_ni_predice_por_fila(self) -> None:
        for prohibido in (
            "datasets",
            "ml_features",
            "csv",
            "decision_function",
            "predict",
            "verdad_simulacion",
        ):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.codigo.lower())

    def test_reutiliza_las_piezas_ya_publicadas(self) -> None:
        self.assertIn("from app.servicios.estado import formatear_utc", self.codigo)
        self.assertIn("from app.servicios.rampa import", self.codigo)
        self.assertIn("RiesgoNoDisponible", self.codigo)
        self.assertIn("RIESGO_NO_DISPONIBLE_MOTIVO", self.codigo)

    def test_declara_el_modelo_de_procedencia(self) -> None:
        self.assertIn('MODELO_ESPERADO = "SVM-RBF-C0.1"', self.codigo)


class PruebasConservacion(unittest.TestCase):
    """Comportamiento previo del código compartido que esta unidad reutiliza."""

    def test_la_variante_no_disponible_de_rampa_no_cambio(self) -> None:
        self.assertEqual(
            rampa.RIESGO_NO_DISPONIBLE.como_dict(),
            {
                "disponible": False,
                "motivo": "La predicción no estaba disponible al corte de la alerta.",
            },
        )
        self.assertEqual(
            rampa.DetalleAlerta(
                alerta=rampa.AlertaAutorizada(
                    alerta_id="ALT-00011",
                    aeropuerto="LIM",
                    tipo_alerta="ENTREGA_NO_CONFIRMADA",
                    prioridad="ALTA",
                    estado_alerta="PENDIENTE_REVISION",
                    fecha_alerta_utc=datetime(2026, 9, 10, 4, 0, tzinfo=timezone.utc),
                    equipaje_id="BAG-007547",
                    vuelo_id="VUE-0152",
                    ultimo_nodo_confirmado="LIM03",
                    nodo_objetivo="LIM06",
                ),
                ruta=None,
                avisos=(),
            ).como_dict()["riesgo"],
            rampa.RIESGO_NO_DISPONIBLE.como_dict(),
        )

    def test_el_formato_utc_compartido_no_cambio(self) -> None:
        self.assertEqual(
            estado.formatear_utc(
                datetime(2026, 7, 1, 16, 30, 59, 999999, tzinfo=timezone.utc)
            ),
            "2026-07-01T16:30:59Z",
        )
        with self.assertRaises(estado.ErrorProyeccion):
            estado.formatear_utc(datetime(2026, 7, 1, 16, 30))


if __name__ == "__main__":
    unittest.main()
