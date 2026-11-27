#!/usr/bin/env python3
"""Pruebas HTTP de las alertas de rampa (T07/T08 · S3·S5·S7).

Ejercitan las rutas **publicadas** ``GET /api/v1/rampa/alertas`` (§5.3) y
``GET /api/v1/rampa/alertas/{id}`` (§5.4) con la app real de ``app.main``, la
verificación JWT commiteada de ``app.seguridad`` y un almacén Postgres
desechable (``001_esquema.sql``, ``002_rls.sql`` y ``003_alerta.sql``) cargado
con las filas de solo lectura de ``datasets/`` y con el rol de acceso no
privilegiado ``api_login`` (miembro de ``api_app``).

Reglas que fija esta suite, todas verificables desde HTTP:

- el sobre único de §4.1 con sus cinco claves en orden, ``meta`` de siete
  claves, ``meta.recurso`` ``rampa.alertas``/``rampa.alerta``, ``meta.origen``
  ``postgres``, ``meta.version_datos`` de la semilla y ``meta.corte_utc``
  ``null`` en el listado y la fecha de la alerta en el detalle (§4.2);
- el listado devuelve las 30 alertas de la semilla (20 ``SCL`` y 10 ``LIM``,
  §7.3) con el orden estable de §5.3 (``ALTA`` primero, fecha descendente,
  ``alerta_id`` ascendente) y como colección ``{items, siguiente_cursor}``;
- el recorrido keyset con ``limite`` pequeño reproduce ese mismo orden sin
  duplicar ni saltar alertas, y el cursor está atado a su alcance: reutilizarlo
  con otro ``airport`` es ``400 PETICION_INVALIDA``;
- el detalle de ``ALT-00011`` conserva la paridad A* de ``LIM03`` → ``LIM06``
  (4.286 minutos, 3 pasos) fijada en ``pruebas/paridad/fixtures.json``;
- la matriz de §8: ``pasajero`` sin acceso (``403`` sin consultar),
  ``operador`` confinado a su aeropuerto (``airport`` ajeno es ``403``),
  ``presentador`` lee ambos y recibe el detalle **sin** ``riesgo``;
- una alerta invisible (otro aeropuerto) y una inexistente producen el **mismo**
  ``404``: no hay sonda privilegiada de existencia;
- autenticación y autorización preceden a la base y al ``ETag``: ningún
  llamador rechazado recibe validador ni ``304``;
- ``ETag``/``304`` con cuerpo vacío en ambas rutas, y el validador del
  ``operador`` no sirve al ``presentador`` (el cuerpo difiere en ``riesgo``);
- almacén ausente, inalcanzable o con credencial privilegiada dan
  ``503 DEPENDENCIA_NO_DISPONIBLE`` saneado (sin DSN, rol ni tabla);
- OpenAPI publica ambas rutas con sus parámetros, sus errores y sus modelos
  tipados independientes (listado y detalle no comparten forma);
- PRESERVE: ``/salud`` y ``/equipajes/{codigo}/estado`` siguen respondiendo
  igual y la autenticación sigue rechazando con el sobre de §4.3.

Ejecución (necesita Docker local con la imagen y las dependencias del
servicio; no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/rampa_http -v

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, la suite se omite con
motivo explícito.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import soporte  # noqa: E402  (el directorio de la prueba está en sys.path)

RAIZ_PRUEBAS = Path(__file__).resolve().parents[1]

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

RUTA_LISTA = "/api/v1/rampa/alertas"
RUTA_DETALLE = "/api/v1/rampa/alertas/{alerta_id}"
RECURSO_LISTA = "rampa.alertas"
RECURSO_DETALLE = "rampa.alerta"
VERSION_DATOS = "semilla-2026-11-18"

#: Alertas del escenario que esta suite usa como referencia explícita.
ALERTA_LIM = "ALT-00011"  # LIM, ALTA, LIM03 -> LIM06 (paridad A*)
ALERTA_SCL = "ALT-00001"  # SCL, MEDIA, SCL02 -> SCL06
ALERTA_PRIMERA = "ALT-00015"  # la más reciente entre las ALTA (§5.3)
INEXISTENTE = "ALT-00099"

#: Nombres y orden de las claves del contrato (§4.1, §4.2, §5.3, §5.4).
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
#: Claves del objeto ``motivo`` del detalle, en su orden (T32 · S3).
CLAVES_MOTIVO = ["texto", "referencia_utc", "minutos"]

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

#: Aviso de §5.4 cuando la ruta A* existe: el destino es de verificación.
AVISO_DESTINO = {
    "codigo": "DESTINO_DE_VERIFICACION",
    "nivel": "atencion",
    "mensaje": (
        "El último paso es un destino de verificación; la confirmación "
        "corresponde al personal de rampa."
    ),
}

#: Variante ``disponible: false`` de ``riesgo`` (§5.4, §6.1): esta unidad no
#: calcula puntajes; el SVM queda para ``T16``.
RIESGO_NO_DISPONIBLE = {
    "disponible": False,
    "motivo": "La predicción no estaba disponible al corte de la alerta.",
}

#: Paridad A* commiteada (``T09``) y referencia histórica de las alertas.
with (RAIZ_PRUEBAS / "paridad" / "fixtures.json").open(encoding="utf-8") as archivo:
    PARIDAD = json.load(archivo)
RUTAS_PARIDAD: list[dict[str, Any]] = PARIDAD["proyeccion_api"]["rutas"]

_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSEGUNDO = timedelta(microseconds=1)


# -- utilidades de fechas y de orden ---------------------------------------


def _instante(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def _iso(momento: datetime) -> str:
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _clave_orden(fila: dict[str, str]) -> tuple[int, int, str]:
    """Clave total de §5.3: ALTA primero, fecha descendente, id ascendente."""

    return (
        0 if fila["prioridad"] == "ALTA" else 1,
        -((_instante(fila["fecha_alerta_utc"]) - _EPOCA) // _MICROSEGUNDO),
        fila["alerta_id"],
    )


def _item(fila: dict[str, str]) -> dict[str, Any]:
    """``datos.items[]`` esperado para una fila de ``alertas.csv`` (§5.3)."""

    return {
        "alerta_id": fila["alerta_id"],
        "aeropuerto": fila["aeropuerto"],
        "tipo_alerta": fila["tipo_alerta"],
        "prioridad": fila["prioridad"],
        "estado_alerta": fila["estado_alerta"],
        "fecha_alerta_utc": _iso(_instante(fila["fecha_alerta_utc"])),
        "equipaje_id": fila["equipaje_id"],
        "vuelo_id": fila["vuelo_id"],
        "ultimo_nodo_confirmado": fila["ultimo_nodo_confirmado"],
        "nodo_objetivo": fila["nodo_objetivo"],
    }


def _alertas(
    *,
    aeropuerto: str | None = None,
    prioridad: str | None = None,
    estado: str | None = None,
) -> list[dict[str, str]]:
    """Filas de ``alertas.csv`` filtradas y ordenadas como §5.3."""

    seleccion = [
        fila
        for fila in soporte.ALERTAS
        if (aeropuerto is None or fila["aeropuerto"] == aeropuerto)
        and (prioridad is None or fila["prioridad"] == prioridad)
        and (estado is None or fila["estado_alerta"] == estado)
    ]
    return sorted(seleccion, key=_clave_orden)


def _fila(alerta_id: str) -> dict[str, str]:
    return next(fila for fila in soporte.ALERTAS if fila["alerta_id"] == alerta_id)


def _ruta_paridad(origen: str, destino: str) -> dict[str, Any] | None:
    """Ruta A* fijada por la referencia commiteada de ``T09``."""

    return next(
        entrada["esperado"]
        for entrada in RUTAS_PARIDAD
        if entrada["origen"] == origen and entrada["destino"] == destino
    )


def _equipaje(equipaje_id: str) -> dict[str, str]:
    return next(
        fila for fila in soporte.EQUIPAJES if fila["equipaje_id"] == equipaje_id
    )


def _nombre_zona(nodo_id: str) -> str:
    return next(
        fila["nombre_zona"] for fila in soporte.NODOS if fila["nodo_id"] == nodo_id
    )


def _ultima_lectura(equipaje_id: str, alerta: datetime) -> dict[str, str]:
    """Última lectura confirmada **anterior o igual** a la alerta (T32)."""

    previas = [
        fila
        for fila in soporte.EVENTOS
        if fila["equipaje_id"] == equipaje_id
        and _instante(fila["fecha_hora_utc"]) <= alerta
    ]
    return max(
        previas, key=lambda fila: (_instante(fila["fecha_hora_utc"]), fila["evento_id"])
    )


def _hora(momento: datetime) -> str:
    return momento.astimezone(timezone.utc).strftime("%H:%M")


def _motivo_esperado(fila: dict[str, str]) -> dict[str, Any]:
    """``motivo`` operativo de una alerta de la semilla, con datos de ``datasets/``."""

    alerta = _instante(fila["fecha_alerta_utc"])
    if fila["tipo_alerta"] == "CARGA_SIN_ESCANEO":
        checkin = _instante(_equipaje(fila["equipaje_id"])["fecha_checkin_utc"])
        return {
            "texto": (
                f"Facturada a las {_hora(checkin)} UTC y sin lectura de carga a "
                f"las {_hora(alerta)} UTC."
            ),
            "referencia_utc": _iso(checkin),
            "minutos": int((alerta - checkin).total_seconds() // 60),
        }
    lectura = _ultima_lectura(fila["equipaje_id"], alerta)
    instante = _instante(lectura["fecha_hora_utc"])
    return {
        "texto": (
            f"Última lectura confirmada en {_nombre_zona(lectura['nodo_id'])} a "
            f"las {_hora(instante)} UTC y sin confirmación de entrega a las "
            f"{_hora(alerta)} UTC."
        ),
        "referencia_utc": _iso(instante),
        "minutos": int((alerta - instante).total_seconds() // 60),
    }


def _detalle_esperado(alerta_id: str) -> dict[str, Any]:
    """``datos`` exacto de §5.4 para una alerta de la semilla.

    ``antiguedad_min`` no entra aquí: depende del corte efectivo de la petición
    y se comprueba aparte con su propio rango, sin fijar un reloj de prueba.
    """

    fila = _fila(alerta_id)
    datos = _item(fila)
    datos["ruta"] = _ruta_paridad(
        fila["ultimo_nodo_confirmado"], fila["nodo_objetivo"]
    )
    datos["riesgo"] = dict(RIESGO_NO_DISPONIBLE)
    datos["confirmacion_requerida"] = True
    datos["motivo"] = _motivo_esperado(fila)
    return datos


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

    # -- clientes --------------------------------------------------------
    @contextmanager
    def cliente(self, *, dsn: str | None | object = CONTENEDOR) -> Iterator[Any]:
        """App nueva + ``TestClient`` (con ciclo de vida) y ``DATABASE_URL``.

        ``dsn`` por defecto es el del contenedor desechable; ``None`` simula un
        despliegue sin ``DATABASE_URL`` y un texto cualquiera es el DSN que se
        publique. Al salir se restaura el entorno y el ciclo de vida cierra el
        pool de la app.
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

    # -- direcciones -----------------------------------------------------
    def url_lista(self, **parametros: object) -> str:
        if not parametros:
            return RUTA_LISTA
        consulta = "&".join(f"{clave}={valor}" for clave, valor in parametros.items())
        return f"{RUTA_LISTA}?{consulta}"

    def url_detalle(self, alerta_id: str = ALERTA_LIM) -> str:
        return RUTA_DETALLE.format(alerta_id=alerta_id)

    # -- credenciales ----------------------------------------------------
    def credencial(
        self, sub: str, rol: str, aeropuerto: str | None = None
    ) -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)
        )

    def pasajero(self, sub: str = P1) -> dict[str, str]:
        return self.credencial(sub, "pasajero", "SCL")

    def operador(self, aeropuerto: str = "LIM") -> dict[str, str]:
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
        recurso: str,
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
        self.assertEqual(sobre["meta"]["recurso"], recurso)
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        if detalle is not None:
            self.assertEqual(sobre["error"]["detalle"], detalle)
        # Un error nunca se cachea: sin validador ni 304 (§4.2, §8).
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        return sobre

    def afirmar_aviso_unico(self, sobre: dict[str, Any]) -> None:
        self.assertEqual(sobre["avisos"], [AVISO_DESTINO])

    def afirmar_detalle_completo(
        self, sobre: dict[str, Any], alerta_id: str, *, con_riesgo: bool = True
    ) -> None:
        """``datos`` del detalle: claves, orden, valores y antigüedad (S3).

        Las trece claves previas conservan nombre, orden y valor; ``motivo`` se
        compara exacto con los datos de ``datasets/`` y ``antiguedad_min`` se
        comprueba como entero no negativo (depende del corte de la petición).
        """

        datos = sobre["datos"]
        self.assertEqual(
            list(datos), CLAVES_DETALLE if con_riesgo else CLAVES_DETALLE_SIN_RIESGO
        )
        esperado = _detalle_esperado(alerta_id)
        antiguedad = datos["antiguedad_min"]
        self.assertIsInstance(antiguedad, int)
        self.assertNotIsInstance(antiguedad, bool)
        self.assertGreaterEqual(antiguedad, 0)
        if not con_riesgo:
            esperado.pop("riesgo")
            self.assertNotIn("riesgo", datos)
        self.assertEqual(
            {clave: valor for clave, valor in datos.items() if clave != "antiguedad_min"},
            esperado,
        )
        self.assertEqual(list(datos["motivo"]), CLAVES_MOTIVO)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ListadoDeAlertas(BaseHttp):
    """``GET /api/v1/rampa/alertas``: las 30 alertas y su orden estable (§5.3)."""

    def test_el_listado_completo_coincide_con_la_referencia(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_lista(limite=200), headers=self.presentador()
            )

        sobre = self.afirmar_sobre(respuesta)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO_LISTA)
        # §4.2: el listado de alertas no depende de un corte temporal.
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(sobre["avisos"], [])
        datos = sobre["datos"]
        self.assertEqual(list(datos), ["items", "siguiente_cursor"])
        self.assertIsNone(datos["siguiente_cursor"])
        self.assertEqual(len(datos["items"]), 30)
        self.assertEqual(
            datos["items"], [_item(fila) for fila in _alertas()]
        )
        # El listado publica solo las diez claves de §5.3, en su orden.
        self.assertEqual(list(datos["items"][0]), CLAVES_ITEM)
        self.assertEqual(datos["items"][0]["alerta_id"], ALERTA_PRIMERA)

    def test_el_operador_solo_ve_su_aeropuerto(self) -> None:
        with self.cliente() as cliente:
            lim = cliente.get(self.url_lista(limite=200), headers=self.operador("LIM"))
            scl = cliente.get(self.url_lista(limite=200), headers=self.operador("SCL"))
            explicito = cliente.get(
                self.url_lista(airport="LIM", limite=200), headers=self.operador("LIM")
            )

        sobre_lim = self.afirmar_sobre(lim)
        sobre_scl = self.afirmar_sobre(scl)
        self.assertEqual(sobre_lim["datos"]["items"], [_item(f) for f in _alertas(aeropuerto="LIM")])
        self.assertEqual(sobre_scl["datos"]["items"], [_item(f) for f in _alertas(aeropuerto="SCL")])
        self.assertEqual(len(sobre_lim["datos"]["items"]), 10)
        self.assertEqual(len(sobre_scl["datos"]["items"]), 20)
        self.assertEqual(
            {item["aeropuerto"] for item in sobre_lim["datos"]["items"]}, {"LIM"}
        )
        # Pedir su propio aeropuerto es el comportamiento por defecto.
        self.assertEqual(explicito.json()["datos"], sobre_lim["datos"])

    def test_el_presentador_filtra_por_aeropuerto_y_prioridad(self) -> None:
        with self.cliente() as cliente:
            todo = cliente.get(self.url_lista(limite=200), headers=self.presentador())
            lim = cliente.get(
                self.url_lista(airport="LIM", limite=200), headers=self.presentador()
            )
            alta = cliente.get(
                self.url_lista(prioridad="ALTA", limite=200), headers=self.presentador()
            )
            media = cliente.get(
                self.url_lista(prioridad="MEDIA", limite=200), headers=self.presentador()
            )
            estado = cliente.get(
                self.url_lista(estado="PENDIENTE_REVISION", limite=200),
                headers=self.presentador(),
            )

        self.assertEqual(
            self.afirmar_sobre(lim)["datos"]["items"],
            [_item(f) for f in _alertas(aeropuerto="LIM")],
        )
        self.assertEqual(
            self.afirmar_sobre(alta)["datos"]["items"],
            [_item(f) for f in _alertas(prioridad="ALTA")],
        )
        self.assertEqual(
            self.afirmar_sobre(media)["datos"]["items"],
            [_item(f) for f in _alertas(prioridad="MEDIA")],
        )
        self.assertEqual(
            self.afirmar_sobre(estado)["datos"]["items"],
            self.afirmar_sobre(todo)["datos"]["items"],
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class OrdenYCursor(BaseHttp):
    """Paginación keyset de §4.2/§5.3: orden, tope y alcance del cursor."""

    def test_el_recorrido_con_cursor_reproduce_el_orden_sin_duplicar(self) -> None:
        esperado = [fila["alerta_id"] for fila in _alertas()]
        with self.cliente() as cliente:
            ids: list[str] = []
            cursor: str | None = None
            tamanos: list[int] = []
            for _ in range(10):
                parametros: dict[str, object] = {"limite": 7}
                if cursor is not None:
                    parametros["cursor"] = cursor
                sobre = self.afirmar_sobre(
                    cliente.get(self.url_lista(**parametros), headers=self.presentador())
                )
                pagina = sobre["datos"]
                tamanos.append(len(pagina["items"]))
                ids.extend(item["alerta_id"] for item in pagina["items"])
                cursor = pagina["siguiente_cursor"]
                if cursor is None:
                    break

        self.assertEqual(ids, esperado)
        self.assertEqual(len(set(ids)), 30)
        self.assertEqual(tamanos, [7, 7, 7, 7, 2])
        self.assertIsNone(cursor)

    def test_limite_uno_respeta_el_primer_elemento_del_orden(self) -> None:
        with self.cliente() as cliente:
            sobre = self.afirmar_sobre(
                cliente.get(self.url_lista(limite=1), headers=self.presentador())
            )

        datos = sobre["datos"]
        self.assertEqual([item["alerta_id"] for item in datos["items"]], [ALERTA_PRIMERA])
        self.assertIsInstance(datos["siguiente_cursor"], str)
        self.assertGreater(len(datos["siguiente_cursor"]), 0)

    def test_limite_fuera_de_rango_es_400(self) -> None:
        for limite in (0, 201):
            with self.subTest(limite=limite), self.cliente() as cliente:
                respuesta = cliente.get(
                    self.url_lista(limite=limite), headers=self.presentador()
                )
            sobre = self.afirmar_error(
                respuesta, "PETICION_INVALIDA", recurso=RECURSO_LISTA
            )
            self.assertTrue(sobre["error"]["detalle"])

    def test_limite_no_entero_es_400(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_lista(limite="muchas"), headers=self.presentador()
            )

        self.afirmar_error(respuesta, "PETICION_INVALIDA", recurso=RECURSO_LISTA)

    def test_el_cursor_de_otro_alcance_es_400(self) -> None:
        with self.cliente() as cliente:
            primera = self.afirmar_sobre(
                cliente.get(
                    self.url_lista(airport="LIM", limite=2), headers=self.presentador()
                )
            )
            cursor = primera["datos"]["siguiente_cursor"]
            self.assertIsNotNone(cursor)
            respuesta = cliente.get(
                self.url_lista(airport="SCL", limite=2, cursor=cursor),
                headers=self.presentador(),
            )

        sobre = self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            recurso=RECURSO_LISTA,
            detalle={"campo": "cursor", "motivo": "CURSOR_FUERA_DE_ALCANCE"},
        )
        # La respuesta no repite el cursor recibido (§4.3).
        self.assertNotIn(str(cursor), json.dumps(sobre))

    def test_el_cursor_malformado_es_400(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_lista(cursor="no-es-un-cursor"), headers=self.presentador()
            )

        self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            recurso=RECURSO_LISTA,
            detalle={"campo": "cursor", "motivo": "CURSOR_MALFORMADO"},
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class DetalleDeAlerta(BaseHttp):
    """``GET /api/v1/rampa/alertas/{id}``: ruta A*, riesgo y matriz de §8."""

    def test_el_detalle_conserva_la_paridad_a_estrella(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_detalle(ALERTA_LIM), headers=self.operador("LIM")
            )

        sobre = self.afirmar_sobre(respuesta)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO_DETALLE)
        # §4.2/§5.4: el corte del detalle es la fecha de la alerta.
        self.assertEqual(sobre["meta"]["corte_utc"], "2026-09-10T04:00:00Z")
        self.afirmar_detalle_completo(sobre, ALERTA_LIM)
        self.afirmar_aviso_unico(sobre)
        # La paridad concreta de T09, comprobada también en el cuerpo.
        ruta = sobre["datos"]["ruta"]
        self.assertEqual(ruta["algoritmo"], "A*")
        self.assertEqual(ruta["minutos"], 4.286)
        self.assertEqual(
            [paso["nodo_id"] for paso in ruta["pasos"]], ["LIM03", "LIM04", "LIM06"]
        )

    def test_el_operador_recibe_la_variante_sin_puntaje(self) -> None:
        with self.cliente() as cliente:
            sobre = self.afirmar_sobre(
                cliente.get(self.url_detalle(ALERTA_SCL), headers=self.operador("SCL"))
            )

        self.assertEqual(sobre["datos"]["riesgo"], RIESGO_NO_DISPONIBLE)
        # Sin SVM en esta unidad: ninguna clave de la variante ``true`` (§6.1).
        for clave in ("puntaje", "umbral", "supera_umbral", "modelo"):
            self.assertNotIn(clave, sobre["datos"]["riesgo"])

    def test_el_presentador_recibe_el_detalle_sin_riesgo(self) -> None:
        with self.cliente() as cliente:
            sobre = self.afirmar_sobre(
                cliente.get(self.url_detalle(ALERTA_LIM), headers=self.presentador())
            )

        self.assertEqual(list(sobre["datos"]), CLAVES_DETALLE_SIN_RIESGO)
        self.assertNotIn("riesgo", sobre["datos"])
        self.afirmar_detalle_completo(sobre, ALERTA_LIM, con_riesgo=False)
        self.afirmar_aviso_unico(sobre)

    def test_una_alerta_invisible_y_una_inexistente_son_el_mismo_404(self) -> None:
        with self.cliente() as cliente:
            invisible = cliente.get(
                self.url_detalle(ALERTA_LIM), headers=self.operador("SCL")
            )
            inexistente = cliente.get(
                self.url_detalle(INEXISTENTE), headers=self.operador("LIM")
            )
            presentador = cliente.get(
                self.url_detalle(INEXISTENTE), headers=self.presentador()
            )

        detalle = {"rol": "operador"}
        sobre_invisible = self.afirmar_error(
            invisible, "NO_ENCONTRADO", recurso=RECURSO_DETALLE, detalle=detalle
        )
        sobre_inexistente = self.afirmar_error(
            inexistente, "NO_ENCONTRADO", recurso=RECURSO_DETALLE, detalle=detalle
        )
        # Mismo cuerpo salvo la traza y el instante de generación: la ruta no
        # revela si la alerta existe en otro aeropuerto (§5.4, §8).
        for sobre in (sobre_invisible, sobre_inexistente):
            sobre["meta"].pop("traza_id")
            sobre["meta"].pop("generado_en")
            sobre["error"].pop("traza_id")
        self.assertEqual(sobre_invisible, sobre_inexistente)
        self.assertNotIn(INEXISTENTE, inexistente.text)
        self.afirmar_error(
            presentador,
            "NO_ENCONTRADO",
            recurso=RECURSO_DETALLE,
            detalle={"rol": "presentador"},
        )

    def test_un_identificador_fuera_de_formato_es_400(self) -> None:
        for alerta_id in ("ALT-1", "ALT-000011", "BAG-000011"):
            with self.subTest(alerta_id=alerta_id), self.cliente() as cliente:
                respuesta = cliente.get(
                    self.url_detalle(alerta_id), headers=self.operador("LIM")
                )
            self.afirmar_error(respuesta, "PETICION_INVALIDA", recurso=RECURSO_DETALLE)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AutenticacionYAlcance(BaseHttp):
    """§5.3/§5.4/§8: identidad primero, después el alcance del rol."""

    def test_sin_token_es_401_en_ambas_rutas(self) -> None:
        with self.cliente(dsn=None) as cliente:
            lista = cliente.get(self.url_lista())
            detalle = cliente.get(self.url_detalle())

        self.afirmar_error(lista, "NO_AUTENTICADO", recurso=RECURSO_LISTA)
        self.afirmar_error(detalle, "NO_AUTENTICADO", recurso=RECURSO_DETALLE)

    def test_un_token_ilegible_es_401(self) -> None:
        for ruta, recurso in (
            (self.url_lista(), RECURSO_LISTA),
            (self.url_detalle(), RECURSO_DETALLE),
        ):
            with self.subTest(recurso=recurso), self.cliente(dsn=None) as cliente:
                respuesta = cliente.get(
                    ruta, headers={"Authorization": "Bearer no-es-un-jwt"}
                )
            self.afirmar_error(respuesta, "NO_AUTENTICADO", recurso=recurso)

    def test_la_autenticacion_precede_a_la_validacion(self) -> None:
        with self.cliente(dsn=None) as cliente:
            lista = cliente.get(self.url_lista(airport="XXX"))
            detalle = cliente.get(self.url_detalle("ALT-1"))

        self.afirmar_error(lista, "NO_AUTENTICADO", recurso=RECURSO_LISTA)
        self.afirmar_error(detalle, "NO_AUTENTICADO", recurso=RECURSO_DETALLE)

    def test_el_pasajero_no_accede_sin_consultar(self) -> None:
        # Sin DATABASE_URL: si la ruta consultara, el resultado sería 503.
        with self.cliente(dsn=None) as cliente:
            lista = cliente.get(self.url_lista(), headers=self.pasajero())
            detalle = cliente.get(self.url_detalle(), headers=self.pasajero())

        self.afirmar_error(
            lista, "SIN_PERMISO", recurso=RECURSO_LISTA, detalle={"rol": "pasajero"}
        )
        self.afirmar_error(
            detalle, "SIN_PERMISO", recurso=RECURSO_DETALLE, detalle={"rol": "pasajero"}
        )

    def test_el_operador_no_pide_un_aeropuerto_ajeno(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get(
                self.url_lista(airport="SCL"), headers=self.operador("LIM")
            )

        self.afirmar_error(
            respuesta,
            "SIN_PERMISO",
            recurso=RECURSO_LISTA,
            detalle={"rol": "operador", "campo": "airport"},
        )

    def test_el_operador_sin_aeropuerto_recibe_403_sin_consultar(self) -> None:
        with self.cliente(dsn=None) as cliente:
            lista = cliente.get(
                self.url_lista(), headers=self.credencial(OPERADOR, "operador")
            )
            detalle = cliente.get(
                self.url_detalle(), headers=self.credencial(OPERADOR, "operador")
            )

        self.afirmar_error(
            lista, "SIN_PERMISO", recurso=RECURSO_LISTA, detalle={"rol": "operador"}
        )
        self.afirmar_error(
            detalle, "SIN_PERMISO", recurso=RECURSO_DETALLE, detalle={"rol": "operador"}
        )

    def test_un_aeropuerto_fuera_del_catalogo_es_400(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                self.url_lista(airport="XXX"), headers=self.presentador()
            )

        sobre = self.afirmar_error(
            respuesta, "PETICION_INVALIDA", recurso=RECURSO_LISTA
        )
        self.assertTrue(sobre["error"]["detalle"])


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CacheCondicional(BaseHttp):
    """``ETag``/``304`` de §4.2 siempre después de la autorización (§8)."""

    def test_el_listado_devuelve_etag_y_revalida_sin_cuerpo(self) -> None:
        with self.cliente() as cliente:
            primera = cliente.get(self.url_lista(), headers=self.presentador())
            validador = primera.headers["etag"]
            segunda = cliente.get(
                self.url_lista(),
                headers={**self.presentador(), "If-None-Match": validador},
            )
            tercera = cliente.get(
                self.url_lista(),
                headers={
                    **self.presentador(),
                    # Comparación débil (RFC 9110): sin la marca ``W/``.
                    "If-None-Match": validador[len("W/") :],
                },
            )

        self.afirmar_sobre(primera)
        self.assertTrue(primera.headers["etag"].startswith('W/"'))
        self.assertEqual(primera.headers["vary"], "Authorization")
        self.assertEqual(primera.headers["cache-control"], "private, no-cache")
        for revalidada in (segunda, tercera):
            self.assertEqual(revalidada.status_code, 304, revalidada.text)
            self.assertEqual(revalidada.content, b"")
            self.assertEqual(revalidada.headers["etag"], validador)
            self.assertEqual(revalidada.headers["vary"], "Authorization")
            self.assertEqual(revalidada.headers["cache-control"], "private, no-cache")
            self.assertIn("x-traza-id", revalidada.headers)

    def test_el_detalle_revalida_con_304(self) -> None:
        with self.cliente() as cliente:
            primera = cliente.get(
                self.url_detalle(ALERTA_LIM), headers=self.operador("LIM")
            )
            validador = primera.headers["etag"]
            segunda = cliente.get(
                self.url_detalle(ALERTA_LIM),
                headers={**self.operador("LIM"), "If-None-Match": validador},
            )
            presentador = cliente.get(
                self.url_detalle(ALERTA_LIM),
                headers={**self.presentador(), "If-None-Match": validador},
            )

        self.afirmar_sobre(primera)
        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        # El cuerpo del presentador omite ``riesgo``: su validador es otro.
        self.assertEqual(presentador.status_code, 200, presentador.text)
        self.assertNotEqual(presentador.headers["etag"], validador)
        self.assertNotIn("riesgo", presentador.json()["datos"])

    def test_la_autorizacion_precede_al_304(self) -> None:
        with self.cliente() as cliente:
            validador = cliente.get(
                self.url_detalle(ALERTA_LIM), headers=self.operador("LIM")
            ).headers["etag"]
            sin_token = cliente.get(
                self.url_lista(), headers={"If-None-Match": "*"}
            )
            pasajero = cliente.get(
                self.url_lista(),
                headers={**self.pasajero(), "If-None-Match": "*"},
            )
            pasajero_detalle = cliente.get(
                self.url_detalle(ALERTA_LIM),
                headers={**self.pasajero(), "If-None-Match": validador},
            )
            ajeno = cliente.get(
                self.url_detalle(ALERTA_LIM),
                headers={**self.operador("SCL"), "If-None-Match": validador},
            )
            inexistente = cliente.get(
                self.url_detalle(INEXISTENTE),
                headers={**self.operador("LIM"), "If-None-Match": "*"},
            )

        self.afirmar_error(sin_token, "NO_AUTENTICADO", recurso=RECURSO_LISTA)
        self.afirmar_error(pasajero, "SIN_PERMISO", recurso=RECURSO_LISTA)
        self.afirmar_error(pasajero_detalle, "SIN_PERMISO", recurso=RECURSO_DETALLE)
        self.afirmar_error(ajeno, "NO_ENCONTRADO", recurso=RECURSO_DETALLE)
        self.afirmar_error(inexistente, "NO_ENCONTRADO", recurso=RECURSO_DETALLE)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AlmacenNoDisponible(BaseHttp):
    """Despliegue sin almacén: 503 saneado y salud intacta (§4.3, §8)."""

    def test_sin_database_url_es_503_y_la_salud_responde(self) -> None:
        with self.cliente(dsn=None) as cliente:
            lista = cliente.get(self.url_lista(), headers=self.presentador())
            detalle = cliente.get(
                self.url_detalle(ALERTA_LIM), headers=self.operador("LIM")
            )
            salud = cliente.get("/api/v1/salud")

        for respuesta, ruta, recurso in (
            (lista, self.url_lista(), RECURSO_LISTA),
            (detalle, self.url_detalle(ALERTA_LIM), RECURSO_DETALLE),
        ):
            with self.subTest(recurso=recurso):
                sobre = self.afirmar_error(
                    respuesta,
                    "DEPENDENCIA_NO_DISPONIBLE",
                    recurso=recurso,
                    detalle={"ruta": ruta},
                )
                self.assertNotIn("DATABASE_URL", json.dumps(sobre))
                self.assertNotIn("api_login", json.dumps(sobre))
        self.assertEqual(salud.status_code, 200, salud.text)
        self.assertEqual(salud.json()["datos"]["estado"], "ok")

    def test_un_dsn_inalcanzable_es_503_saneado(self) -> None:
        dsn = (
            "host=127.0.0.1 port=1 dbname=latam_rampa "
            "user=api_login connect_timeout=2"
        )
        with self.cliente(dsn=dsn) as cliente:
            respuesta = cliente.get(self.url_lista(), headers=self.presentador())

        self.afirmar_error(
            respuesta, "DEPENDENCIA_NO_DISPONIBLE", recurso=RECURSO_LISTA
        )
        for secreto in ("127.0.0.1", "api_login", "latam_rampa", "port=1"):
            self.assertNotIn(secreto, respuesta.text)

    def test_una_credencial_privilegiada_es_503(self) -> None:
        # El rol propietario del contenedor no es un login del API (§8): la
        # guarda del repositorio falla cerrada antes de leer nada.
        with self.cliente(dsn=self.pg.dsn(usuario="postgres")) as cliente:
            lista = cliente.get(self.url_lista(), headers=self.presentador())
            detalle = cliente.get(
                self.url_detalle(ALERTA_LIM), headers=self.operador("LIM")
            )

        for respuesta, recurso in (
            (lista, RECURSO_LISTA),
            (detalle, RECURSO_DETALLE),
        ):
            with self.subTest(recurso=recurso):
                self.afirmar_error(
                    respuesta, "DEPENDENCIA_NO_DISPONIBLE", recurso=recurso
                )
                self.assertNotIn("postgres", respuesta.text)
                self.assertNotIn("superuser", respuesta.text)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ContratoPublicado(BaseHttp):
    """§4.4: las dos rutas se publican tipadas, con su metadata y sus errores."""

    def setUp(self) -> None:
        super().setUp()
        with self.cliente(dsn=None) as cliente:
            self.documento = cliente.get("/api/v1/openapi.json").json()

    def _esquema(self, nombre: str) -> dict[str, Any]:
        return self.documento["components"]["schemas"][nombre]

    def test_openapi_publica_el_listado_con_sus_parametros_y_errores(self) -> None:
        operacion = self.documento["paths"][RUTA_LISTA]["get"]
        parametros = {p["name"]: p for p in operacion["parameters"]}

        self.assertEqual(
            set(parametros), {"airport", "estado", "prioridad", "limite", "cursor"}
        )
        # Un parámetro opcional se publica como ``anyOf`` con ``null``.
        aeropuertos = [
            rama for rama in parametros["airport"]["schema"]["anyOf"] if "enum" in rama
        ]
        self.assertEqual(aeropuertos[0]["enum"], ["SCL", "LIM"])
        self.assertFalse(parametros["airport"].get("required", False))
        self.assertEqual(parametros["limite"]["schema"]["default"], 50)
        self.assertEqual(parametros["limite"]["schema"]["minimum"], 1)
        self.assertEqual(parametros["limite"]["schema"]["maximum"], 200)
        for codigo in ("400", "401", "403", "503"):
            self.assertIn(codigo, operacion["responses"])
        self.assertNotIn("404", operacion["responses"])
        self.assertEqual(operacion["tags"], ["rampa"])
        self.assertTrue(operacion["summary"])
        self.assertTrue(operacion["description"])
        self.assertEqual(
            operacion["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/Sobre_Lista_AlertaResumen__",
        )

    def test_openapi_publica_el_detalle_con_su_error_de_no_encontrado(self) -> None:
        operacion = self.documento["paths"][RUTA_DETALLE]["get"]
        parametros = {p["name"]: p for p in operacion["parameters"]}

        self.assertEqual(parametros["alerta_id"]["in"], "path")
        self.assertEqual(parametros["alerta_id"]["schema"]["pattern"], "^ALT-\\d{5}$")
        for codigo in ("400", "401", "403", "404", "503"):
            self.assertIn(codigo, operacion["responses"])
        self.assertEqual(operacion["tags"], ["rampa"])
        self.assertTrue(operacion["summary"])
        self.assertTrue(operacion["description"])
        self.assertEqual(
            operacion["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/Sobre_AlertaDetalle_",
        )

    def test_los_modelos_del_contrato_son_tipados_e_independientes(self) -> None:
        # Listado: solo las diez claves de §5.3, sin ``ruta`` ni ``riesgo``.
        self.assertEqual(list(self._esquema("AlertaResumen")["properties"]), CLAVES_ITEM)
        self.assertEqual(
            list(self._esquema("Lista_AlertaResumen_")["properties"]),
            ["items", "siguiente_cursor"],
        )
        # Detalle: las diez claves más ``ruta``, ``riesgo`` y la confirmación.
        self.assertEqual(
            list(self._esquema("AlertaDetalle")["properties"]), CLAVES_DETALLE
        )
        self.assertEqual(
            list(self._esquema("RutaAlerta")["properties"]),
            ["algoritmo", "minutos", "pasos"],
        )
        self.assertEqual(
            list(self._esquema("RiesgoNoDisponibleAlerta")["properties"]),
            ["disponible", "motivo"],
        )
        # T16: la variante disponible se publica tipada, con sus seis claves y
        # el discriminante ``disponible`` (§5.4).
        self.assertEqual(
            list(self._esquema("RiesgoDisponibleAlerta")["properties"]),
            [
                "disponible",
                "puntaje",
                "umbral",
                "supera_umbral",
                "modelo",
                "corte_utc",
            ],
        )
        self.assertIs(
            self._esquema("RiesgoDisponibleAlerta")["properties"]["disponible"][
                "const"
            ],
            True,
        )
        self.assertIs(
            self._esquema("RiesgoNoDisponibleAlerta")["properties"]["disponible"][
                "const"
            ],
            False,
        )
        # §8: ``riesgo`` se documenta opcional porque ``presentador`` lo recibe
        # omitido; el resto del detalle no cambia entre roles.
        riesgo = self._esquema("AlertaDetalle")["properties"]["riesgo"]
        self.assertIn("anyOf", riesgo)
        union = next(rama for rama in riesgo["anyOf"] if "oneOf" in rama)
        self.assertEqual(union["discriminator"]["propertyName"], "disponible")
        self.assertEqual(
            [rama["$ref"].rsplit("/", 1)[-1] for rama in union["oneOf"]],
            ["RiesgoNoDisponibleAlerta", "RiesgoDisponibleAlerta"],
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Preservados(BaseHttp):
    """PRESERVE: salud y estado de equipaje conservan su comportamiento."""

    def test_la_salud_sigue_sin_token_ni_base(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.get("/api/v1/salud")

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(respuesta.json()["datos"]["estado"], "ok")
        self.assertEqual(respuesta.json()["meta"]["recurso"], "salud.estado")
        self.assertIsNone(respuesta.json()["meta"]["corte_utc"])

    def test_el_estado_de_equipaje_conserva_sus_estados(self) -> None:
        url = "/api/v1/equipajes/BAG-000040/estado"
        with self.cliente() as cliente:
            sin_token = cliente.get(url)
            pasajero = cliente.get(url, headers=self.pasajero())
            operador = cliente.get(
                "/api/v1/equipajes/BAG-999999/estado", headers=self.operador("LIM")
            )

        self.afirmar_error(sin_token, "NO_AUTENTICADO", recurso="equipajes.estado")
        self.afirmar_error(
            pasajero, "SIN_PERMISO", recurso="equipajes.estado", detalle={"rol": "pasajero"}
        )
        self.afirmar_error(
            operador, "NO_ENCONTRADO", recurso="equipajes.estado", detalle={"rol": "operador"}
        )


if __name__ == "__main__":
    unittest.main()
