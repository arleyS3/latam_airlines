#!/usr/bin/env python3
"""Riesgo publicado en el detalle de rampa (T16 · S7·S8·S5·S3).

Ejercita la ruta **real** ``GET /api/v1/rampa/alertas/{id}`` (§5.4) con la app de
``app.main``, la verificación JWT commiteada y dos Postgres desechables:

- ``BASE`` (:mod:`soporte`): ``001``–``003`` aunque **sin** la migración opcional
  ``007_publicacion_riesgo.sql``. Prueba que el detalle sigue respondiendo con la
  variante ``disponible: false`` y que la ausencia del lector no degrada a
  ``503``;
- ``BASE_RIESGO`` (:func:`soporte.preparar_riesgo`): ``001``–``003``, ``005`` y
  ``007`` con un escenario **sintético**: el lote confirma el puntaje en una
  transacción, el publicador observa esa fila ya confirmada en **otra**
  transacción y solo después se crea la alerta sintética ``ALT-00091`` cuya
  marca es igual a ``observado_en``. No hay puntajes reales, ni inferencia, ni
  ``datasets/derivados/``, ni retroceso de disponibilidad.

Lo que fija esta suite:

- el operador recibe la variante ``disponible: true`` de §5.4 —seis claves,
  ``supera_umbral`` inclusivo y ``corte_utc`` en UTC con ``Z``— solo para la
  alerta sintética, y **nunca** claves internas (``causa``, ``observado_en``,
  ``disponible_desde``, ``txid_insercion``);
- la alerta histórica del mismo par (``ALT-00011``, anterior a la observación)
  sigue en la variante genérica ``disponible: false`` con su ``motivo``;
- el presentador recibe el detalle **sin** ``riesgo`` aunque el puntaje exista
  para ese equipaje (§8), y el pasajero sigue sin acceso;
- un operador de otro aeropuerto obtiene el mismo ``404`` que una alerta
  inexistente y no ve el puntaje;
- ``ETag``/``304``: el validador depende del cuerpo, así que el del operador con
  la variante disponible difiere del de la alerta histórica y del del
  presentador; el validador ajeno nunca produce un ``304``.

Ejecución (necesita Docker local con la imagen y las dependencias del servicio;
no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/rampa_http -v

Si Docker, la imagen o las dependencias no están disponibles, la suite se omite
con motivo explícito.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from contextlib import contextmanager
from typing import Any, Iterator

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

# -- vocabulario del escenario (§2) -----------------------------------------

P1 = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

RUTA_DETALLE = "/api/v1/rampa/alertas/{alerta_id}"
RECURSO_DETALLE = "rampa.alerta"
FECHA_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
CLAVES_META = [
    "traza_id",
    "api",
    "recurso",
    "generado_en",
    "corte_utc",
    "origen",
    "version_datos",
]
CLAVES_ITEM = [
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
]
CLAVES_DETALLE = CLAVES_ITEM + [
    "ruta",
    "riesgo",
    "confirmacion_requerida",
    "motivo",
    "antiguedad_min",
]
CLAVES_DETALLE_SIN_RIESGO = CLAVES_ITEM + [
    "ruta",
    "confirmacion_requerida",
    "motivo",
    "antiguedad_min",
]
#: Nombres y orden de la variante ``disponible: true`` (§5.4).
CLAVES_RIESGO_DISPONIBLE = [
    "disponible",
    "puntaje",
    "umbral",
    "supera_umbral",
    "modelo",
    "corte_utc",
]

#: Variante genérica de ``riesgo`` cuando no hay evidencia publicada (§5.4).
RIESGO_NO_DISPONIBLE = {
    "disponible": False,
    "motivo": "La predicción no estaba disponible al corte de la alerta.",
}

#: Variante disponible del escenario sintético (valores de prueba, no medidos).
RIESGO_DISPONIBLE = {
    "disponible": True,
    "puntaje": soporte.PUNTAJE_RIESGO,
    "umbral": soporte.UMBRAL_RIESGO,
    "supera_umbral": True,
    "modelo": soporte.MODELO_RIESGO,
    "corte_utc": soporte.CORTE_PUNTAJE,
}

#: Claves que jamás se publican: causa interna y marcas del almacén.
CLAVES_INTERNAS = (
    "causa",
    "observado_en",
    "disponible_desde",
    "txid_insercion",
    "txid_insercion_puntaje",
    "particion",
    "procedencia",
    "version_modelo",
)

MENSAJES = {
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "NO_ENCONTRADO": "No existe el recurso solicitado.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
}
ESTADOS = {"SIN_PERMISO": 403, "NO_ENCONTRADO": 404, "DEPENDENCIA_NO_DISPONIBLE": 503}

#: Aviso de §5.4 cuando la ruta A* existe.
AVISO_DESTINO = {
    "codigo": "DESTINO_DE_VERIFICACION",
    "nivel": "atencion",
    "mensaje": (
        "El último paso es un destino de verificación; la confirmación "
        "corresponde al personal de rampa."
    ),
}


def _fila(alerta_id: str) -> dict[str, str]:
    return next(fila for fila in soporte.ALERTAS if fila["alerta_id"] == alerta_id)


# -- arranque: dos bases en un contenedor desechable ------------------------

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
        soporte.preparar_riesgo(pg)
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


class BaseRiesgo(unittest.TestCase):
    """Cliente HTTP real con el ``DATABASE_URL`` de la base elegida."""

    BASE_ESCENARIO = soporte.BASE_RIESGO
    #: Centinela: «usa el DSN de la base del escenario».
    CONTENEDOR = object()

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.dsn = _PG.dsn(base=self.BASE_ESCENARIO)

    @contextmanager
    def cliente(self, *, dsn: str | object = CONTENEDOR) -> Iterator[Any]:
        """App nueva + ``TestClient`` con ciclo de vida y ``DATABASE_URL``.

        ``dsn`` por defecto es el de la base del escenario; ``None`` simula un
        despliegue **sin** ``DATABASE_URL``.
        """

        previo = os.environ.get("DATABASE_URL")
        publicado = self.dsn if dsn is self.CONTENEDOR else dsn
        try:
            if publicado is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = str(publicado)
            app = soporte.crear_app(CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo

    # -- credenciales ----------------------------------------------------
    def credencial(
        self, sub: str, rol: str, aeropuerto: str | None = None
    ) -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)
        )

    def operador(self, aeropuerto: str = "LIM") -> dict[str, str]:
        return self.credencial(OPERADOR, "operador", aeropuerto)

    def presentador(self) -> dict[str, str]:
        return self.credencial(PRESENTADOR, "presentador")

    def pasajero(self) -> dict[str, str]:
        return self.credencial(P1, "pasajero", "SCL")

    # -- direcciones y aserciones ----------------------------------------
    def url(self, alerta_id: str) -> str:
        return RUTA_DETALLE.format(alerta_id=alerta_id)

    def afirmar_sobre(self, respuesta: Any) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO_DETALLE)
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertRegex(sobre["meta"]["generado_en"], FECHA_UTC)
        return sobre

    def afirmar_error(
        self,
        respuesta: Any,
        codigo: str,
        *,
        detalle: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, ESTADOS[codigo], respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], codigo)
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES[codigo])
        self.assertEqual(sobre["meta"]["recurso"], RECURSO_DETALLE)
        if detalle is not None:
            self.assertEqual(sobre["error"]["detalle"], detalle)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        return sobre


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class VarianteDisponible(BaseRiesgo):
    """``disponible: true`` solo con evidencia observada y para el operador."""

    def test_el_operador_recibe_la_variante_disponible_del_par_publicado(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.operador("LIM")
            )

        sobre = self.afirmar_sobre(respuesta)
        datos = sobre["datos"]
        self.assertEqual(list(datos), CLAVES_DETALLE)
        self.assertEqual(datos["alerta_id"], soporte.ALERTA_OBSERVADA)
        fila = _fila(soporte.ALERTA_RIESGO)
        self.assertEqual(datos["equipaje_id"], fila["equipaje_id"])
        self.assertEqual(datos["vuelo_id"], fila["vuelo_id"])
        self.assertEqual(datos["aeropuerto"], "LIM")
        # La variante disponible de §5.4, con sus seis claves y en su orden.
        self.assertEqual(list(datos["riesgo"]), CLAVES_RIESGO_DISPONIBLE)
        self.assertEqual(datos["riesgo"], RIESGO_DISPONIBLE)
        # La ruta A* no cambia por publicar el riesgo (LIM03 → LIM06, 4.286 min).
        self.assertEqual(datos["ruta"]["minutos"], 4.286)
        self.assertEqual(
            [paso["nodo_id"] for paso in datos["ruta"]["pasos"]],
            ["LIM03", "LIM04", "LIM06"],
        )
        self.assertIs(datos["confirmacion_requerida"], True)
        self.assertEqual(sobre["avisos"], [AVISO_DESTINO])
        # El corte del detalle sigue siendo la marca de la alerta (§4.2, §5.4).
        self.assertEqual(sobre["meta"]["corte_utc"], datos["fecha_alerta_utc"])
        self.assertRegex(sobre["meta"]["corte_utc"], FECHA_UTC)
        # Ni causa interna ni marcas del almacén se publican (§4.3, §8).
        for interna in CLAVES_INTERNAS:
            self.assertNotIn(interna, respuesta.text)
        # La variante disponible solo agrega las seis claves de §5.4 al detalle.
        self.assertEqual(
            sorted(datos),
            sorted(CLAVES_DETALLE),
        )

    def test_la_alerta_historica_del_mismo_par_sigue_sin_puntaje(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_RIESGO), headers=self.operador("LIM")
            )

        datos = self.afirmar_sobre(respuesta)["datos"]
        self.assertEqual(datos["alerta_id"], soporte.ALERTA_RIESGO)
        self.assertEqual(list(datos["riesgo"]), ["disponible", "motivo"])
        self.assertEqual(datos["riesgo"], RIESGO_NO_DISPONIBLE)
        # La ruta de paridad histórica se conserva.
        self.assertEqual(datos["ruta"]["minutos"], 4.286)

    def test_el_presentador_sigue_recibiendo_el_detalle_sin_riesgo(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.presentador()
            )

        sobre = self.afirmar_sobre(respuesta)
        datos = sobre["datos"]
        self.assertEqual(list(datos), CLAVES_DETALLE_SIN_RIESGO)
        self.assertNotIn("riesgo", datos)
        for interna in CLAVES_INTERNAS:
            self.assertNotIn(interna, respuesta.text)
        self.assertEqual(datos["alerta_id"], soporte.ALERTA_OBSERVADA)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class DerechosYAlcance(BaseRiesgo):
    """Matriz de §8 aplicada al detalle que ahora puede traer puntaje."""

    def test_el_pasajero_no_accede_aunque_exista_un_puntaje(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.pasajero()
            )

        self.afirmar_error(respuesta, "SIN_PERMISO", detalle={"rol": "pasajero"})
        self.assertNotIn("puntaje", respuesta.text)

    def test_el_operador_ajeno_no_ve_el_detalle_ni_el_puntaje(self) -> None:
        with self.cliente() as cliente:
            ajeno = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.operador("SCL")
            )
            inexistente = cliente.get(
                self.url("ALT-99999"), headers=self.operador("LIM")
            )

        detalle = {"rol": "operador"}
        sobre_ajeno = self.afirmar_error(ajeno, "NO_ENCONTRADO", detalle=detalle)
        sobre_inexistente = self.afirmar_error(
            inexistente, "NO_ENCONTRADO", detalle=detalle
        )
        for sobre in (sobre_ajeno, sobre_inexistente):
            self.assertNotIn("puntaje", json.dumps(sobre))
        for sobre in (sobre_ajeno, sobre_inexistente):
            sobre["meta"].pop("traza_id")
            sobre["meta"].pop("generado_en")
            sobre["error"].pop("traza_id")
        self.assertEqual(sobre_ajeno, sobre_inexistente)

    def test_el_operador_sin_aeropuerto_no_consulta_ni_recibe_puntaje(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA),
                headers=self.credencial(OPERADOR, "operador"),
            )

        # ``dsn=None``: si la ruta leyera, respondería 503 en vez de 403.
        self.afirmar_error(respuesta, "SIN_PERMISO", detalle={"rol": "operador"})
        self.assertNotIn("puntaje", respuesta.text)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class SinEvidenciaDisponible(BaseRiesgo):
    """Sin lector instalado o sin evidencia: variante genérica, nunca ``503``."""

    BASE_ESCENARIO = soporte.BASE

    def test_sin_la_migracion_opcional_el_detalle_sigue_respondiendo(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_RIESGO), headers=self.operador("LIM")
            )

        datos = self.afirmar_sobre(respuesta)["datos"]
        self.assertEqual(datos["riesgo"], RIESGO_NO_DISPONIBLE)
        self.assertEqual(list(datos["riesgo"]), ["disponible", "motivo"])
        self.assertEqual(datos["ruta"]["minutos"], 4.286)

    def test_un_operador_del_otro_aeropuerto_sigue_viendo_404(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url(soporte.ALERTA_RIESGO), headers=self.operador("SCL")
            )

        self.afirmar_error(respuesta, "NO_ENCONTRADO", detalle={"rol": "operador"})


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AislamientoDelValidador(BaseRiesgo):
    """``ETag``/``304``: el validador depende de la variante y del rol (§4.2, §8)."""

    def test_el_validador_del_operador_cambia_con_la_variante(self) -> None:
        with self.cliente() as cliente:
            disponible = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.operador("LIM")
            )
            historica = cliente.get(
                self.url(soporte.ALERTA_RIESGO), headers=self.operador("LIM")
            )

        self.assertNotEqual(disponible.headers["etag"], historica.headers["etag"])
        self.assertTrue(disponible.headers["etag"].startswith('W/"'))
        self.assertEqual(disponible.headers["vary"], "Authorization")
        self.assertEqual(disponible.headers["cache-control"], "private, no-cache")
        self.assertEqual(historica.headers["cache-control"], "private, no-cache")

    def test_el_validador_del_operador_no_sirve_al_presentador(self) -> None:
        with self.cliente() as cliente:
            operador = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.operador("LIM")
            )
            revalidado = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA),
                headers={
                    **self.operador("LIM"),
                    "If-None-Match": operador.headers["etag"],
                },
            )
            presentador = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA),
                headers={
                    **self.presentador(),
                    "If-None-Match": operador.headers["etag"],
                },
            )

        self.assertEqual(revalidado.status_code, 304, revalidado.text)
        self.assertEqual(revalidado.content, b"")
        # El cuerpo del presentador omite la variante disponible: otro validador.
        self.assertEqual(presentador.status_code, 200, presentador.text)
        self.assertNotEqual(presentador.headers["etag"], operador.headers["etag"])
        self.assertNotIn("riesgo", presentador.json()["datos"])

    def test_el_presentador_revalida_su_propio_validador(self) -> None:
        with self.cliente() as cliente:
            primera = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA), headers=self.presentador()
            )
            segunda = cliente.get(
                self.url(soporte.ALERTA_OBSERVADA),
                headers={
                    **self.presentador(),
                    "If-None-Match": primera.headers["etag"],
                },
            )

        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        self.assertNotIn("puntaje", segunda.text)


if __name__ == "__main__":
    unittest.main()
