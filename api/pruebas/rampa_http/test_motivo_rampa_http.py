#!/usr/bin/env python3
"""Pruebas HTTP del ``motivo`` y la ``antiguedad_min`` del detalle (T32 · S3).

Ejercitan ``GET /api/v1/rampa/alertas/{id}`` con la app **real** de
``app.main``, la verificación JWT commiteada y un Postgres 16 desechable
cargado con las filas de solo lectura de ``datasets/`` (``soporte.preparar``).

Reglas que fija esta suite, todas verificables desde HTTP:

- las **dos reglas** del motivo producen una frase con las horas humanas en UTC
  —``CARGA_SIN_ESCANEO`` desde la facturación y ``ENTREGA_NO_CONFIRMADA`` desde
  la última lectura confirmada con su ``nombre_zona``— más ``referencia_utc`` en
  ISO con ``Z`` y los minutos transcurridos hasta la alerta;
- el texto **no** publica tokens internos: ni catálogos de ``tipo_alerta``, ni
  identificadores (``ALT-``, ``BAG-``, ``VUE-``, ``EVT-``), ni ``nodo_id``, ni
  nombres de columna o de tabla;
- ``antiguedad_min`` es ``0`` para una alerta recién emitida y crece con el
  corte efectivo de la petición: la alerta de hace 30 minutos vale 30 y la de
  hace 90 vale 90, sin negativos;
- ``presentador`` sigue recibiendo el detalle **sin** ``riesgo`` (§8) y ahora
  con el mismo ``motivo`` y la misma ``antiguedad_min`` que el operador.

Un tipo de alerta **desconocido** no se puede almacenar (``003_alerta.sql``
restringe ``tipo_alerta`` al catálogo de §2), así que su degradación neutral se
fija en la capa pura (``pruebas/rampa/test_detalle.py``); aquí se comprueba la
degradación que sí puede ocurrir con datos reales: una alerta sin la referencia
que su frase necesita responde la frase neutral.

Ejecución (necesita Docker local con la imagen y las dependencias del servicio;
no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/rampa_http -v
"""

from __future__ import annotations

import os
import sys
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import soporte  # noqa: E402  (el directorio de la prueba está en sys.path)

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )

# -- vocabulario del escenario ---------------------------------------------

OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"
RUTA_DETALLE = "/api/v1/rampa/alertas/{alerta_id}"
RECURSO_DETALLE = "rampa.alerta"

#: Alertas de la semilla con las dos reglas del motivo.
ALERTA_CARGA = "ALT-00001"  # SCL, CARGA_SIN_ESCANEO
ALERTA_ENTREGA = "ALT-00011"  # LIM, ENTREGA_NO_CONFIRMADA

#: Alertas sintéticas del contenedor: recién emitida, de 30 y de 90 minutos.
ALERTA_RECIEN = "ALT-00041"
ALERTA_MEDIA_HORA = "ALT-00042"
ALERTA_NOVENTA = "ALT-00043"
#: Alerta sintética **anterior a toda lectura** de su equipaje: sin referencia
#: para la frase de su tipo, el motivo degrada a la frase neutral.
ALERTA_SIN_REFERENCIA = "ALT-00044"

#: Tokens que el texto operativo nunca publica (catálogos, ids y SQL).
TOKENS_INTERNOS = (
    "CARGA_SIN_ESCANEO",
    "ENTREGA_NO_CONFIRMADA",
    "PENDIENTE_REVISION",
    "ALT-",
    "BAG-",
    "VUE-",
    "EVT-",
    "evento_id",
    "nodo_id",
    "fecha_alerta_utc",
    "fecha_checkin_utc",
    "timestamptz",
    "select ",
    "SCL",
    "LIM",
)

#: Claves del objeto ``motivo``, en su orden (T32 · S3).
CLAVES_MOTIVO = ["texto", "referencia_utc", "minutos"]


def _instante(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def _iso(momento: datetime) -> str:
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _hora(momento: datetime) -> str:
    return momento.astimezone(timezone.utc).strftime("%H:%M")


def _fila(alerta_id: str) -> dict[str, str]:
    return next(fila for fila in soporte.ALERTAS if fila["alerta_id"] == alerta_id)


def _equipaje(equipaje_id: str) -> dict[str, str]:
    return next(
        fila for fila in soporte.EQUIPAJES if fila["equipaje_id"] == equipaje_id
    )


def _nombre_zona(nodo_id: str) -> str:
    return next(
        fila["nombre_zona"] for fila in soporte.NODOS if fila["nodo_id"] == nodo_id
    )


def _ultima_lectura(equipaje_id: str, alerta: datetime) -> dict[str, str]:
    """Última lectura confirmada anterior o igual a la alerta (T32)."""

    previas = [
        fila
        for fila in soporte.EVENTOS
        if fila["equipaje_id"] == equipaje_id
        and _instante(fila["fecha_hora_utc"]) <= alerta
    ]
    return max(
        previas, key=lambda fila: (_instante(fila["fecha_hora_utc"]), fila["evento_id"])
    )


def _sql_alertas_sinteticas() -> str:
    """Casos y alertas de 0, 30 y 90 minutos de antigüedad, en una transacción.

    ``now()`` es estable dentro de la transacción y se trunca a segundos, así
    que el caso y su alerta comparten el mismo instante exacto y la antigüedad
    observada no depende de fracciones. La alerta parte de un equipaje y un par
    de nodos reales del escenario (``BAG-007547``, ``LIM03`` → ``LIM06``).
    """

    sentencias = ["begin;"]
    for alerta_id, caso_id, minutos in (
        (ALERTA_RECIEN, "CAS-00041", 0),
        (ALERTA_MEDIA_HORA, "CAS-00042", 30),
        (ALERTA_NOVENTA, "CAS-00043", 90),
    ):
        instante = (
            "date_trunc('second', now())"
            f" - interval '{minutos} minutes'"
        )
        sentencias.append(
            "insert into public.caso_busqueda (caso_id, equipaje_id, vuelo_id, "
            "fecha_alerta_utc, aeropuerto, tipo_alerta, ultimo_nodo_confirmado, "
            "nodo_objetivo, estado_caso) values "
            f"('{caso_id}', 'BAG-007547', 'VUE-0152', {instante}, 'LIM', "
            "'ENTREGA_NO_CONFIRMADA', 'LIM03', 'LIM06', 'EN_INVESTIGACION');"
        )
        sentencias.append(
            "insert into public.alerta (alerta_id, caso_id, equipaje_id, vuelo_id, "
            "fecha_alerta_utc, aeropuerto, tipo_alerta, ultimo_nodo_confirmado, "
            "nodo_objetivo, prioridad, estado_alerta, origen_alerta) values "
            f"('{alerta_id}', '{caso_id}', 'BAG-007547', 'VUE-0152', {instante}, "
            "'LIM', 'ENTREGA_NO_CONFIRMADA', 'LIM03', 'LIM06', 'MEDIA', "
            "'PENDIENTE_REVISION', 'REGLA_SIMULADA');"
        )
    # Sin lectura previa: la frase de ``ENTREGA_NO_CONFIRMADA`` no tiene
    # referencia y el detalle debe degradar al texto neutral.
    sentencias.append(
        "insert into public.caso_busqueda (caso_id, equipaje_id, vuelo_id, "
        "fecha_alerta_utc, aeropuerto, tipo_alerta, ultimo_nodo_confirmado, "
        "nodo_objetivo, estado_caso) values "
        "('CAS-00044', 'BAG-007547', 'VUE-0152', '2026-09-09T20:00:00+00:00', "
        "'LIM', 'ENTREGA_NO_CONFIRMADA', 'LIM03', 'LIM06', 'EN_INVESTIGACION');"
    )
    sentencias.append(
        "insert into public.alerta (alerta_id, caso_id, equipaje_id, vuelo_id, "
        "fecha_alerta_utc, aeropuerto, tipo_alerta, ultimo_nodo_confirmado, "
        "nodo_objetivo, prioridad, estado_alerta, origen_alerta) values "
        f"('{ALERTA_SIN_REFERENCIA}', 'CAS-00044', 'BAG-007547', 'VUE-0152', "
        "'2026-09-09T20:00:00+00:00', 'LIM', 'ENTREGA_NO_CONFIRMADA', 'LIM03', "
        "'LIM06', 'MEDIA', 'PENDIENTE_REVISION', 'REGLA_SIMULADA');"
    )
    sentencias.append("commit;")
    return "\n".join(sentencias)


# -- fixtures del escenario -------------------------------------------------

_PG: "soporte.PostgresLocal | None" = None
_ERROR_ARRANQUE: str | None = None
CLAVES: Any = None


def setUpModule() -> None:  # noqa: N802 (API de unittest)
    global _PG, _ERROR_ARRANQUE, CLAVES
    if TestClient is None:  # pragma: no cover - sin dependencias
        raise unittest.SkipTest(MOTIVO_OMISION)
    CLAVES = soporte.autenticacion.Claves()
    pg = soporte.PostgresLocal()
    try:
        pg.iniciar()
    except unittest.SkipTest:
        raise
    except Exception as error:  # noqa: BLE001 (se reporta como fallo del módulo)
        _ERROR_ARRANQUE = str(error)
        return
    try:
        soporte.preparar(pg)
        creadas = pg.psql(_sql_alertas_sinteticas())
        if creadas.codigo != 0:
            raise RuntimeError(
                f"las alertas sintéticas no se cargaron: {creadas.error.strip()}"
            )
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


class BaseMotivo(unittest.TestCase):
    """Cliente HTTP real por prueba, con su propio pool y su ``DATABASE_URL``."""

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.dsn = _PG.dsn()

    @contextmanager
    def cliente(self) -> Iterator[Any]:
        previo = os.environ.get("DATABASE_URL")
        try:
            os.environ["DATABASE_URL"] = self.dsn
            app = soporte.crear_app(CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo

    def url_detalle(self, alerta_id: str) -> str:
        return RUTA_DETALLE.format(alerta_id=alerta_id)

    def operador(self, aeropuerto: str = "LIM") -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=OPERADOR, rol="operador", aeropuerto=aeropuerto)
        )

    def presentador(self) -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=PRESENTADOR, rol="presentador")
        )

    def detalle(self, cliente: Any, alerta_id: str, cabecera: dict[str, str]) -> Any:
        return cliente.get(self.url_detalle(alerta_id), headers=cabecera)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class MotivoOperativo(BaseMotivo):
    """Cada regla explica la alerta con sus propias horas y sin tokens internos."""

    def test_carga_sin_escaneo_se_explica_desde_la_facturacion(self) -> None:
        fila = _fila(ALERTA_CARGA)
        alerta = _instante(fila["fecha_alerta_utc"])
        checkin = _instante(_equipaje(fila["equipaje_id"])["fecha_checkin_utc"])

        with self.cliente() as cliente:
            respuesta = self.detalle(cliente, ALERTA_CARGA, self.operador("SCL"))

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        motivo = respuesta.json()["datos"]["motivo"]
        self.assertEqual(list(motivo), CLAVES_MOTIVO)
        self.assertEqual(
            motivo["texto"],
            f"Facturada a las {_hora(checkin)} UTC y sin lectura de carga a las "
            f"{_hora(alerta)} UTC.",
        )
        self.assertEqual(motivo["referencia_utc"], _iso(checkin))
        self.assertEqual(
            motivo["minutos"], int((alerta - checkin).total_seconds() // 60)
        )
        self.assertIsInstance(motivo["minutos"], int)

    def test_entrega_no_confirmada_usa_la_ultima_zona_confirmada(self) -> None:
        fila = _fila(ALERTA_ENTREGA)
        alerta = _instante(fila["fecha_alerta_utc"])
        lectura = _ultima_lectura(fila["equipaje_id"], alerta)
        instante = _instante(lectura["fecha_hora_utc"])

        with self.cliente() as cliente:
            respuesta = self.detalle(cliente, ALERTA_ENTREGA, self.operador())

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        motivo = respuesta.json()["datos"]["motivo"]
        self.assertEqual(list(motivo), CLAVES_MOTIVO)
        zona = _nombre_zona(lectura["nodo_id"])
        self.assertEqual(
            motivo["texto"],
            f"Última lectura confirmada en {zona} a las {_hora(instante)} UTC y "
            f"sin confirmación de entrega a las {_hora(alerta)} UTC.",
        )
        self.assertEqual(motivo["referencia_utc"], _iso(instante))
        self.assertEqual(
            motivo["minutos"], int((alerta - instante).total_seconds() // 60)
        )
        # La zona viaja por su nombre; el ``nodo_id`` no se publica.
        self.assertNotIn(lectura["nodo_id"], motivo["texto"])
        self.assertIn(zona, motivo["texto"])

    def test_los_dos_motivos_no_publican_tokens_internos(self) -> None:
        with self.cliente() as cliente:
            respuestas = {
                ALERTA_CARGA: self.detalle(cliente, ALERTA_CARGA, self.operador("SCL")),
                ALERTA_ENTREGA: self.detalle(cliente, ALERTA_ENTREGA, self.operador()),
            }

        for alerta_id, respuesta in respuestas.items():
            self.assertEqual(respuesta.status_code, 200, respuesta.text)
            motivo = respuesta.json()["datos"]["motivo"]
            for token in TOKENS_INTERNOS:
                with self.subTest(alerta=alerta_id, token=token):
                    self.assertNotIn(token, motivo["texto"])
            with self.subTest(alerta=alerta_id):
                self.assertIn("UTC", motivo["texto"])
                self.assertRegex(
                    motivo["referencia_utc"],
                    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
                )

    def test_sin_referencia_el_motivo_degrada_a_la_frase_neutral(self) -> None:
        with self.cliente() as cliente:
            respuesta = self.detalle(cliente, ALERTA_SIN_REFERENCIA, self.operador())

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        motivo = respuesta.json()["datos"]["motivo"]
        self.assertEqual(list(motivo), CLAVES_MOTIVO)
        self.assertEqual(
            motivo["texto"],
            "Alerta registrada a las 20:00 UTC; la revisión corresponde al "
            "personal de rampa.",
        )
        self.assertEqual(motivo["referencia_utc"], "2026-09-09T20:00:00Z")
        self.assertEqual(motivo["minutos"], 0)
        for token in TOKENS_INTERNOS:
            with self.subTest(token=token):
                self.assertNotIn(token, motivo["texto"])


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AntiguedadDelCorte(BaseMotivo):
    """``antiguedad_min``: cero en una alerta recién emitida y crece con el corte."""

    def _antiguedad(self, alerta_id: str) -> int:
        with self.cliente() as cliente:
            respuesta = self.detalle(cliente, alerta_id, self.operador())
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        antiguedad = respuesta.json()["datos"]["antiguedad_min"]
        self.assertIsInstance(antiguedad, int)
        self.assertNotIsInstance(antiguedad, bool)
        return antiguedad

    def test_una_alerta_recien_emitida_tiene_antiguedad_cero(self) -> None:
        self.assertEqual(self._antiguedad(ALERTA_RECIEN), 0)

    def test_la_antiguedad_crece_con_el_corte(self) -> None:
        media_hora = self._antiguedad(ALERTA_MEDIA_HORA)
        noventa = self._antiguedad(ALERTA_NOVENTA)
        self.assertEqual(media_hora, 30)
        self.assertEqual(noventa, 90)
        self.assertGreater(noventa, media_hora)

    def test_la_antiguedad_de_la_semilla_nunca_es_negativa(self) -> None:
        # Las alertas históricas de la semilla son anteriores al corte: su
        # antigüedad es un entero positivo, nunca un valor negativo.
        self.assertGreater(self._antiguedad(ALERTA_ENTREGA), 0)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class MatrizDeRoles(BaseMotivo):
    """``presentador`` sigue sin ``riesgo`` y recibe el mismo ``motivo`` (§8)."""

    def test_el_presentador_no_recibe_riesgo_y_si_el_motivo(self) -> None:
        with self.cliente() as cliente:
            operador = self.detalle(cliente, ALERTA_ENTREGA, self.operador())
            presentador = self.detalle(cliente, ALERTA_ENTREGA, self.presentador())

        self.assertEqual(operador.status_code, 200, operador.text)
        self.assertEqual(presentador.status_code, 200, presentador.text)
        datos = presentador.json()["datos"]
        self.assertNotIn("riesgo", datos)
        self.assertEqual(datos["motivo"], operador.json()["datos"]["motivo"])
        self.assertEqual(
            datos["antiguedad_min"], operador.json()["datos"]["antiguedad_min"]
        )


if __name__ == "__main__":
    unittest.main()
