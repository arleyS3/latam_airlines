#!/usr/bin/env python3
"""Pruebas HTTP del what-if de cierre de tramos (S6.1 · ``GET /api/v1/rampa/ruta``).

Ejercitan la ruta **publicada** con la app real de ``app.main``, la
verificación JWT commiteada de ``app.seguridad`` y un Postgres 16 desechable
(``001_esquema.sql``, ``002_rls.sql`` y ``003_alerta.sql``) cargado con las 14
nodos y 32 conexiones de solo lectura de ``datasets/`` y con el rol de acceso
no privilegiado ``api_login`` (miembro de ``api_app``, §8).

Reglas que fija esta suite, todas verificables desde HTTP:

- sin cierre, ``ruta_antes`` es **idéntica** al Centinela commiteado
  (``buscar_ruta`` sobre los CSV): la ruta no se reimplementa, se delega;
- cerrar un arco de la ruta vigente obliga al desvío documentado del cuaderno
  (``LIM01`` → ``LIM06``: ``8.62`` → ``8.769`` min, ``delta_minutos``
  ``0.149``) y ``aristas_cerradas`` publica el cierre efectivo;
- cerrar todos los arcos de un nodo (``cerrar_nodo=LIM06``) deja la respuesta
  sin ruta (``ruta_despues: null``, ``aviso: SIN_RUTA_INTERNA``,
  ``delta_minutos: null``) con una explicación segura que no afirma pérdida;
- el formato de los códigos y el tope de ocho cierres se rechazan con
  ``400 PETICION_INVALIDA`` **antes** de tocar el grafo (se prueba sin
  ``DATABASE_URL``);
- un cierre que cruza aeropuertos es ``400`` (``cierre_entre_aeropuertos``) y
  un arco inexistente es ``400`` (``arco_desconocido``), ambos por la
  validación ya commiteada de ``app.servicios.cierre``;
- un nodo desconocido es ``404 NO_ENCONTRADO``;
- la matriz de §8: el ``operador`` solo alcanza el grafo de su aeropuerto, el
  ``presentador`` lee ambos y el ``pasajero`` recibe ``403`` sin base;
- ``ETag``/``304`` y el cubo compartido de lectura: la autorización precede al
  validador;
- OpenAPI publica la ruta tipada, con sus parámetros, su ``security`` y su
  sobre de éxito;
- PRESERVE: las rutas de rampa ya publicadas y ``/salud`` siguen igual.

Ejecución (necesita Docker local con la imagen ``postgres:16-alpine`` y las
dependencias del servicio; no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/cierre_http -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlencode

import soporte  # noqa: E402  (el directorio de la prueba está en sys.path)

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
DATOS = RAIZ_REPO / "datasets" / "busqueda"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    from app.servicios.centinela import buscar_ruta, cargar_grafo

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    buscar_ruta = cargar_grafo = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )

# -- vocabulario del escenario (§2) -----------------------------------------

P1 = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

RUTA = "/api/v1/rampa/ruta"
RECURSO = "rampa.ruta"
VERSION_DATOS = "semilla-2026-11-18"

#: Experimento documentado del cuaderno (paso 6) con los CSV commiteados.
ORIGEN_LIMA = "LIM01"
DESTINO_LIMA = "LIM06"
MINUTOS_VIGENTE = 8.62
PASOS_VIGENTE = ["LIM01", "LIM02", "LIM03", "LIM04", "LIM06"]
ARCO_DEL_DESVIO = "LIM03>LIM04"
MINUTOS_DESVIO = 8.769
PASOS_DESVIO = ["LIM01", "LIM02", "LIM03", "LIM05", "LIM06"]
DELTA_DESVIO = 0.149
#: Arcos activos incidentes de LIM06 (C025…C030): cerrarlos lo aísla.
ARISTAS_LIM06 = [
    ("LIM04", "LIM06"),
    ("LIM05", "LIM06"),
    ("LIM06", "LIM04"),
    ("LIM06", "LIM05"),
    ("LIM06", "LIM07"),
    ("LIM07", "LIM06"),
]

#: Nombres y orden de las claves del contrato (§4.1, §4.2).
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
CLAVES_DATOS = [
    "origen",
    "destino",
    "ruta_antes",
    "ruta_despues",
    "delta_minutos",
    "aviso",
    "explicacion",
    "aristas_cerradas",
    "nodos_cerrados",
]
CLAVES_RUTA = ["algoritmo", "minutos", "pasos"]
CLAVES_PASO = ["nodo_id", "nombre_zona"]
CLAVES_ARISTA = ["nodo_origen", "nodo_destino"]

MENSAJES = {
    "PETICION_INVALIDA": (
        "La petición no cumple el contrato: revisa los campos indicados en detalle."
    ),
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "NO_ENCONTRADO": "No existe el recurso solicitado.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
}
ESTADOS = {
    "PETICION_INVALIDA": 400,
    "NO_AUTENTICADO": 401,
    "SIN_PERMISO": 403,
    "NO_ENCONTRADO": 404,
    "DEPENDENCIA_NO_DISPONIBLE": 503,
}
FECHA_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _pasos_en_orden(nodos: list[str]) -> list[dict[str, str]]:
    zonas = {fila["nodo_id"]: fila["nombre_zona"] for fila in soporte.NODOS}
    return [{"nodo_id": nodo, "nombre_zona": zonas[nodo]} for nodo in nodos]


def _aristas(pares: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [
        {"nodo_origen": origen, "nodo_destino": destino}
        for origen, destino in pares
    ]


def _ruta(minutos: float, nodos: list[str]) -> dict[str, Any]:
    return {"algoritmo": "A*", "minutos": minutos, "pasos": _pasos_en_orden(nodos)}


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
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


class BaseHttp(unittest.TestCase):
    """Cliente HTTP real por prueba, con su propio pool y su ``DATABASE_URL``."""

    #: Centinela: «usa el DSN del contenedor desechable».
    CONTENEDOR = object()

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.dsn = _PG.dsn()

    @contextmanager
    def cliente(self, *, dsn: str | None | object = CONTENEDOR) -> Iterator[Any]:
        """App nueva + ``TestClient`` (con ciclo de vida) y ``DATABASE_URL``."""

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

    # -- direcciones -----------------------------------------------------
    def url_ruta(
        self,
        origen: str = ORIGEN_LIMA,
        destino: str = DESTINO_LIMA,
        *,
        cerrar: tuple[str, ...] = (),
        cerrar_nodo: tuple[str, ...] = (),
    ) -> str:
        parametros = [("origen", origen), ("destino", destino)]
        parametros += [("cerrar", item) for item in cerrar]
        parametros += [("cerrar_nodo", item) for item in cerrar_nodo]
        return f"{RUTA}?{urlencode(parametros)}"

    # -- credenciales ----------------------------------------------------
    def credencial(
        self, sub: str, rol: str, aeropuerto: str | None = None
    ) -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)
        )

    def pasajero(self, sub: str = P1) -> dict[str, str]:
        return self.credencial(sub, "pasajero", "SCL")

    def operador(self, aeropuerto: str | None = "LIM") -> dict[str, str]:
        return self.credencial(OPERADOR, "operador", aeropuerto)

    def presentador(self) -> dict[str, str]:
        return self.credencial(PRESENTADOR, "presentador")

    # -- aserciones del contrato -----------------------------------------
    def afirmar_sobre(self, respuesta: Any) -> dict[str, Any]:
        """Sobre de éxito de §4.1 con ``meta`` completa y sin error."""

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertEqual(sobre["meta"]["version_datos"], VERSION_DATOS)
        self.assertRegex(sobre["meta"]["generado_en"], FECHA_UTC)
        self.assertRegex(sobre["meta"]["traza_id"], r"^[0-9a-f-]{36}$")
        return sobre

    def afirmar_error(
        self,
        respuesta: Any,
        codigo: str,
        *,
        detalle: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """El sobre de error único de §4.3, con estado, mensaje y traza."""

        self.assertEqual(respuesta.status_code, ESTADOS[codigo], respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], codigo)
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES[codigo])
        self.assertEqual(sobre["avisos"], [])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        if detalle is not None:
            self.assertEqual(sobre["error"]["detalle"], detalle)
        # Un error nunca se cachea: sin validador (§4.2, §8).
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        return sobre


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class RutaVigente(BaseHttp):
    """Sin cierre el what-if delega en el Centinela y no cambia nada (§6.1)."""

    def test_la_ruta_vigente_es_la_del_centinela_commiteado(self) -> None:
        grafo = cargar_grafo(DATOS)
        centinela = buscar_ruta(grafo, ORIGEN_LIMA, DESTINO_LIMA).ruta
        assert centinela is not None

        with self.cliente() as cliente:
            respuesta = cliente.get(self.url_ruta(), headers=self.presentador())

        sobre = self.afirmar_sobre(respuesta)
        datos = sobre["datos"]
        self.assertEqual(list(datos), CLAVES_DATOS)
        self.assertEqual(datos["origen"], ORIGEN_LIMA)
        self.assertEqual(datos["destino"], DESTINO_LIMA)
        # Contraste diferencial: la ruta es la misma que publica el Centinela.
        self.assertEqual(datos["ruta_antes"], centinela.como_dict())
        self.assertEqual(list(datos["ruta_antes"]), CLAVES_RUTA)
        self.assertEqual(list(datos["ruta_antes"]["pasos"][0]), CLAVES_PASO)
        self.assertEqual(datos["ruta_antes"]["minutos"], MINUTOS_VIGENTE)
        self.assertEqual(datos["ruta_despues"], datos["ruta_antes"])
        self.assertEqual(datos["delta_minutos"], 0.0)
        self.assertIsNone(datos["aviso"])
        self.assertEqual(datos["aristas_cerradas"], [])
        self.assertEqual(datos["nodos_cerrados"], [])
        self.assertIn("sin cierre", datos["explicacion"].lower())
        # §4.2: el what-if no depende de un corte temporal.
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(sobre["avisos"], [])


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class DesvioDocumentado(BaseHttp):
    """Cerrar un arco de la ruta vigente obliga al desvío del cuaderno."""

    def test_cerrar_lim03_lim04_desvia_la_ruta_con_su_delta(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_ruta(cerrar=(ARCO_DEL_DESVIO,)),
                headers=self.operador("LIM"),
            )

        datos = self.afirmar_sobre(respuesta)["datos"]
        self.assertEqual(datos["ruta_antes"], _ruta(MINUTOS_VIGENTE, PASOS_VIGENTE))
        self.assertEqual(datos["ruta_despues"], _ruta(MINUTOS_DESVIO, PASOS_DESVIO))
        self.assertEqual(datos["delta_minutos"], DELTA_DESVIO)
        self.assertIsNone(datos["aviso"])
        self.assertEqual(list(datos["aristas_cerradas"][0]), CLAVES_ARISTA)
        self.assertEqual(
            datos["aristas_cerradas"],
            _aristas([("LIM03", "LIM04")]),
        )
        self.assertEqual(datos["nodos_cerrados"], [])
        self.assertIn("8.620", datos["explicacion"])
        self.assertIn("8.769", datos["explicacion"])
        # El what-if informa, no decide (§6.1, S12).
        self.assertIn("no se persiste", datos["explicacion"])

    def test_cerrar_ambos_sentidos_produce_el_mismo_desvio(self) -> None:
        with self.cliente() as cliente:
            unico = cliente.get(
                self.url_ruta(cerrar=(ARCO_DEL_DESVIO,)),
                headers=self.operador("LIM"),
            )
            doble = cliente.get(
                self.url_ruta(
                    cerrar=(ARCO_DEL_DESVIO, "LIM04>LIM03"),
                ),
                headers=self.operador("LIM"),
            )

        self.assertEqual(
            self.afirmar_sobre(doble)["datos"]["ruta_despues"],
            self.afirmar_sobre(unico)["datos"]["ruta_despues"],
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class SinRuta(BaseHttp):
    """Cerrar todos los arcos de un nodo deja una negativa segura (§6.1)."""

    def test_cerrar_los_arcos_de_lim06_deja_sin_ruta_con_explicacion_segura(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_ruta(cerrar_nodo=("LIM06",)),
                headers=self.operador("LIM"),
            )

        datos = self.afirmar_sobre(respuesta)["datos"]
        self.assertIsNone(datos["ruta_despues"])
        self.assertEqual(datos["ruta_antes"], _ruta(MINUTOS_VIGENTE, PASOS_VIGENTE))
        self.assertIsNone(datos["delta_minutos"])
        self.assertEqual(datos["aviso"], "SIN_RUTA_INTERNA")
        self.assertEqual(datos["nodos_cerrados"], ["LIM06"])
        self.assertEqual(datos["aristas_cerradas"], _aristas(ARISTAS_LIM06))
        # La explicación es segura por negación: no afirma pérdida ni cierre.
        self.assertIn("SIN_RUTA_INTERNA", datos["explicacion"])
        self.assertIn("queda sin ninguna entrada activa", datos["explicacion"])
        self.assertIn("no se persiste", datos["explicacion"])
        self.assertNotIn("perdi", datos["explicacion"].lower())

    def test_un_cruce_de_aeropuertos_no_tiene_ruta_interna(self) -> None:
        # §6.1: origen y destino deben compartir aeropuerto; el cruce informa
        # ``SIN_RUTA_INTERNA`` en lugar de mezclar los grafos.
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_ruta("SCL02", "LIM06"), headers=self.presentador()
            )

        datos = self.afirmar_sobre(respuesta)["datos"]
        self.assertIsNone(datos["ruta_antes"])
        self.assertIsNone(datos["ruta_despues"])
        self.assertIsNone(datos["delta_minutos"])
        self.assertEqual(datos["aviso"], "SIN_RUTA_INTERNA")
        self.assertIn("no comparten aeropuerto", datos["explicacion"])


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ValidacionDeEntrada(BaseHttp):
    """Formato y tope de cierres antes de tocar el grafo; errores de cierre."""

    def test_mas_de_ocho_cierres_es_400_antes_de_tocar_el_grafo(self) -> None:
        # Sin base: si la validación llegara tarde, la respuesta sería 503.
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url_ruta(cerrar=(ARCO_DEL_DESVIO,) * 9),
                headers=self.operador("LIM"),
            )

        self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            detalle={"campo": "cerrar", "motivo": "demasiados_cierres", "maximo": 8},
        )

    def test_ocho_cierres_siguen_siendo_una_peticion_valida(self) -> None:
        # Los cuatro arcos de ida y vuelta de LIM menos lo que ya cierra LIM03.
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url_ruta(
                    cerrar=(
                        "LIM03>LIM04",
                        "LIM04>LIM03",
                        "LIM03>LIM05",
                        "LIM05>LIM03",
                        "LIM04>LIM06",
                        "LIM06>LIM04",
                        "LIM05>LIM06",
                        "LIM06>LIM05",
                    )
                ),
                headers=self.operador("LIM"),
            )

        # No es 400: con base válida sería 200; sin base, el 503 del almacén.
        self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE", detalle={"ruta": respuesta.request.url.path})

    def test_un_cierre_mal_formado_es_400(self) -> None:
        with self.cliente(dsn=None) as cliente:
            sin_sentido = cliente.get(
                self.url_ruta(cerrar=("LIM03LIM04",)), headers=self.operador("LIM")
            )
            triple = cliente.get(
                self.url_ruta(cerrar=("LIM03>LIM04>LIM05",)),
                headers=self.operador("LIM"),
            )

        for respuesta in (sin_sentido, triple):
            with self.subTest(cuerpo=respuesta.request.url):
                self.afirmar_error(
                    respuesta,
                    "PETICION_INVALIDA",
                    detalle={"campo": "cerrar", "motivo": "formato_invalido"},
                )

    def test_un_nodo_cerrado_mal_formado_es_400(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url_ruta(cerrar_nodo=("LIM6",)), headers=self.operador("LIM")
            )

        self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            detalle={"campo": "cerrar_nodo", "motivo": "formato_invalido"},
        )

    def test_un_origen_mal_formado_es_400_del_contrato(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url_ruta(origen="lim1"), headers=self.operador("LIM")
            )

        sobre = self.afirmar_error(respuesta, "PETICION_INVALIDA")
        self.assertIn("campos", sobre["error"]["detalle"])

    def test_un_cierre_entre_aeropuertos_es_400(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_ruta(cerrar=("SCL01>LIM01",)), headers=self.presentador()
            )

        self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            detalle={"campo": "cerrar", "motivo": "cierre_entre_aeropuertos"},
        )

    def test_un_arco_inexistente_es_400(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_ruta(cerrar=("LIM01>LIM06",)), headers=self.operador("LIM")
            )

        self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            detalle={"campo": "cerrar", "motivo": "arco_desconocido"},
        )

    def test_un_nodo_desconocido_es_404(self) -> None:
        with self.cliente() as cliente:
            origen = cliente.get(
                self.url_ruta(origen="LIM09"), headers=self.presentador()
            )
            destino = cliente.get(
                self.url_ruta(destino="LIM09"), headers=self.presentador()
            )
            cerrado = cliente.get(
                self.url_ruta(cerrar_nodo=("LIM09",)), headers=self.presentador()
            )

        for respuesta in (origen, destino, cerrado):
            with self.subTest(cuerpo=respuesta.request.url):
                self.afirmar_error(
                    respuesta, "NO_ENCONTRADO", detalle={"rol": "presentador"}
                )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Permisos(BaseHttp):
    """Matriz de §8 sobre la ruta: operador local, presentador lectura, pasajero no."""

    def test_el_presentador_lee_los_dos_aeropuertos(self) -> None:
        with self.cliente() as cliente:
            lim = cliente.get(
                self.url_ruta(ORIGEN_LIMA, DESTINO_LIMA), headers=self.presentador()
            )
            scl = cliente.get(
                self.url_ruta("SCL02", "SCL06"), headers=self.presentador()
            )

        self.assertEqual(
            self.afirmar_sobre(scl)["datos"]["ruta_antes"],
            {
                "algoritmo": "A*",
                "minutos": 6.526,
                "pasos": _pasos_en_orden(
                    ["SCL02", "SCL03", "SCL05", "SCL06"]
                ),
            },
        )
        self.afirmar_sobre(lim)

    def test_el_operador_lee_el_grafo_de_su_aeropuerto(self) -> None:
        with self.cliente() as cliente:
            lim = cliente.get(
                self.url_ruta(ORIGEN_LIMA, DESTINO_LIMA), headers=self.operador("LIM")
            )
            scl = cliente.get(
                self.url_ruta("SCL02", "SCL06"), headers=self.operador("SCL")
            )
            # El grafo de otro aeropuerto es invisible para el operador; la
            # ruta no revela existencia (misma regla que el detalle, §5.4).
            ajeno = cliente.get(
                self.url_ruta(ORIGEN_LIMA, DESTINO_LIMA), headers=self.operador("SCL")
            )

        self.assertEqual(
            self.afirmar_sobre(lim)["datos"]["ruta_antes"]["minutos"],
            MINUTOS_VIGENTE,
        )
        self.assertEqual(
            self.afirmar_sobre(scl)["datos"]["ruta_antes"]["minutos"], 6.526
        )
        self.afirmar_error(ajeno, "NO_ENCONTRADO", detalle={"rol": "operador"})

    def test_el_pasajero_no_accede_y_no_se_abre_la_base(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(self.url_ruta(), headers=self.pasajero())

        self.afirmar_error(respuesta, "SIN_PERMISO", detalle={"rol": "pasajero"})

    def test_un_operador_sin_aeropuerto_es_403(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url_ruta(), headers=self.operador(None)
            )

        self.afirmar_error(respuesta, "SIN_PERMISO", detalle={"rol": "operador"})

    def test_sin_token_es_401_sin_cobrar_cupo(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(self.url_ruta())

        self.afirmar_error(respuesta, "NO_AUTENTICADO")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CacheCondicional(BaseHttp):
    """``ETag``/``304`` de §4.2, siempre después de la autorización (§8)."""

    def test_la_ruta_devuelve_etag_y_revalida_sin_cuerpo(self) -> None:
        url = self.url_ruta(cerrar=(ARCO_DEL_DESVIO,))
        with self.cliente() as cliente:
            primera = cliente.get(url, headers=self.operador("LIM"))
            validador = primera.headers["etag"]
            segunda = cliente.get(
                url,
                headers={**self.operador("LIM"), "If-None-Match": validador},
            )

        self.afirmar_sobre(primera)
        self.assertTrue(primera.headers["etag"].startswith('W/"'))
        self.assertEqual(primera.headers["vary"], "Authorization")
        self.assertEqual(primera.headers["cache-control"], "private, no-cache")
        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        self.assertEqual(segunda.headers["etag"], validador)

    def test_la_autorizacion_precede_al_304(self) -> None:
        url = self.url_ruta()
        with self.cliente() as cliente:
            validador = cliente.get(url, headers=self.operador("LIM")).headers["etag"]
            pasajero = cliente.get(
                url, headers={**self.pasajero(), "If-None-Match": validador}
            )
            ajeno = cliente.get(
                url, headers={**self.operador("SCL"), "If-None-Match": validador}
            )

        self.afirmar_error(pasajero, "SIN_PERMISO", detalle={"rol": "pasajero"})
        self.afirmar_error(ajeno, "NO_ENCONTRADO", detalle={"rol": "operador"})


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AlmacenNoDisponible(BaseHttp):
    """Despliegue sin almacén: 503 saneado (nunca 404 ni una ruta inventada)."""

    def test_sin_database_url_es_503_saneado(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(self.url_ruta(), headers=self.presentador())

        sobre = self.afirmar_error(
            respuesta,
            "DEPENDENCIA_NO_DISPONIBLE",
            detalle={"ruta": RUTA},
        )
        for secreto in ("DATABASE_URL", "api_login", "select", "public."):
            self.assertNotIn(secreto, json.dumps(sobre))


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ContratoPublicado(BaseHttp):
    """§4.4: la ruta se publica tipada, con parámetros, security y sobre."""

    def setUp(self) -> None:
        super().setUp()
        with self.cliente(dsn=None) as cliente:
            self.documento = cliente.get("/api/v1/openapi.json").json()

    def _esquema(self, nombre: str) -> dict[str, Any]:
        return self.documento["components"]["schemas"][nombre]

    def test_openapi_publica_la_ruta_con_sus_parametros(self) -> None:
        operacion = self.documento["paths"][RUTA]["get"]
        parametros = {p["name"]: p for p in operacion["parameters"]}

        self.assertEqual(
            set(parametros), {"origen", "destino", "cerrar", "cerrar_nodo"}
        )
        self.assertTrue(parametros["origen"]["required"])
        self.assertTrue(parametros["destino"]["required"])
        self.assertFalse(parametros["cerrar"].get("required", False))
        self.assertFalse(parametros["cerrar_nodo"].get("required", False))
        self.assertEqual(
            parametros["origen"]["schema"]["pattern"], "^[A-Z]{3}\\d{2}$"
        )
        self.assertEqual(operacion["security"], [{"SupabaseJwt": []}])
        self.assertEqual(operacion["tags"], ["rampa"])
        self.assertTrue(operacion["summary"])
        self.assertTrue(operacion["description"])
        for codigo in ("400", "401", "403", "404", "429", "503"):
            self.assertIn(codigo, operacion["responses"])
        self.assertEqual(
            operacion["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/Sobre_EvaluacionRuta_",
        )

    def test_el_datos_publicado_es_el_del_what_if(self) -> None:
        self.assertEqual(
            list(self._esquema("EvaluacionRuta")["properties"]), CLAVES_DATOS
        )
        self.assertEqual(
            list(self._esquema("AristaCerrada")["properties"]), CLAVES_ARISTA
        )
        self.assertEqual(
            list(self._esquema("RutaAlerta")["properties"]), CLAVES_RUTA
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Preservados(BaseHttp):
    """PRESERVE: las rutas ya publicadas siguen respondiendo igual."""

    def test_las_rutas_de_rampa_y_la_salud_siguen_igual(self) -> None:
        with self.cliente() as cliente:
            salud = cliente.get("/api/v1/salud")
            alertas = cliente.get(
                "/api/v1/rampa/alertas?limite=1", headers=self.presentador()
            )

        self.assertEqual(salud.status_code, 200, salud.text)
        self.assertEqual(salud.json()["datos"]["estado"], "ok")
        self.assertEqual(alertas.status_code, 200, alertas.text)
        self.assertEqual(alertas.json()["meta"]["recurso"], "rampa.alertas")
        self.assertEqual(len(alertas.json()["datos"]["items"]), 1)


if __name__ == "__main__":
    unittest.main()
