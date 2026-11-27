#!/usr/bin/env python3
"""Pruebas HTTP de la decisión de alerta de rampa (T20 · S3·S5·S7).

Ejercitan las rutas nuevas ``POST`` y ``GET``
``/api/v1/rampa/alertas/{alerta_id}/decision`` con la app real de
``app.main``, la verificación JWT commiteada de ``app.seguridad`` y un almacén
Postgres desechable con ``001_esquema.sql``, ``002_rls.sql``,
``003_alerta.sql`` y la migración de esta unidad ``011_decision_alerta.sql``
cargado con las filas de solo lectura de ``datasets/`` y con el rol de acceso no
privilegiado ``api_login`` (miembro de ``api_app``).

Reglas que fija esta suite, todas verificables desde HTTP y desde la base:

- camino feliz: el ``operador`` del aeropuerto de la alerta decide
  ``CONFIRMADA`` y la respuesta es el sobre único de §4.1 con
  ``meta.recurso`` ``rampa.decision``, ``corte_utc`` nulo, ``idempotente:
  false`` y el registro completo de la decisión;
- la fila de auditoría guarda el actor, su aeropuerto, el instante del servidor,
  el **snapshot** de la ruta (``LIM03``→``LIM06``, 4.286 minutos, 3 pasos) y
  ``riesgo_mostrado: false`` sin puntaje cuando el puntaje no estaba disponible;
  en la base con el lector de riesgo (``005``/``007``) el mismo registro guarda
  el puntaje publicado;
- ``GET`` devuelve la decisión registrada —o ``404``— y publica ``ETag``/``304``;
  el ``POST`` no publica validador;
- repetir ``Idempotency-Key`` con el mismo cuerpo devuelve el mismo registro con
  ``idempotente: true`` y **no** vuelve a escribir; con otro cuerpo responde
  ``409 CONFLICTO_IDEMPOTENCIA``; una segunda decisión con otra clave también
  es ``409`` (el historial no se sobrescribe);
- el detalle de la alerta expone el ``estado_alerta`` actual (``CONFIRMADA``,
  ``RECHAZADA``, ``EN_REVISION``) e informa que ya hay decisión con
  ``confirmacion_requerida: false``, sin agregar claves al contrato;
- matriz de §8: ``pasajero`` y ``presentador`` no mutan (``403``); el
  ``operador`` de otro aeropuerto recibe el **mismo** ``404`` que una alerta
  inexistente (sin sonda privilegiada); el ``presentador`` sí lee la decisión;
- las filas de la semilla quedan intactas: ninguna alerta fuera de las decididas
  cambia de estado y no se agrega ni se borra ninguna otra fila.

Ejecución (necesita Docker local con la imagen y las dependencias del servicio;
no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/decision_http -v
"""

from __future__ import annotations

import json
import os
import re
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import soporte  # noqa: E402  (el directorio de la prueba está en sys.path)

RAIZ_API = Path(__file__).resolve().parents[2]

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )

from app.contrato.idempotencia import (  # noqa: E402
    CABECERA,
    MOTIVO_CUERPO_DISTINTO,
    clave_de_almacen,
    huella_del_cuerpo,
)

# -- vocabulario del escenario (§2) -----------------------------------------

P1 = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"
OPERADOR_SIN_AEROPUERTO = "77777777-7777-4777-8777-777777777777"

RUTA_DECISION = "/api/v1/rampa/alertas/{alerta_id}/decision"
RECURSO = "rampa.decision"
RUTA_DETALLE = "/api/v1/rampa/alertas/{alerta_id}"
RECURSO_DETALLE = "rampa.alerta"
VERSION_DATOS = "semilla-2026-11-18"
#: Recurso del alcance de idempotencia (mismo valor que publica ``meta.recurso``).
RECURSO_IDEMPOTENCIA = "rampa.decision"
MOTIVO_YA_DECIDIDA = "ya_decidida"

#: Alertas del escenario, una por caso de la suite.
ALERTA_CAMINO_FELIZ = "ALT-00011"   # LIM, ruta de paridad LIM03 -> LIM06
ALERTA_REPETICION = "ALT-00012"
ALERTA_ESCALADA = "ALT-00013"       # LIM01 -> LIM06 (8.62 / 5 pasos)
ALERTA_RECHAZO = "ALT-00014"
ALERTA_SNAPSHOT = "ALT-00015"
ALERTA_LECTURA = "ALT-00016"
ALERTA_CONFLICTO = "ALT-00002"
ALERTA_SEGUNDA = "ALT-00003"
ALERTA_AJENA = "ALT-00001"          # SCL: invisible para el operador de LIM
ALERTA_VALIDACION = "ALT-00004"
ALERTA_SIN_ACCESO = "ALT-00005"
ALERTA_SIN_DECISION = "ALT-00006"
ALERTA_INEXISTENTE = "ALT-00099"
#: Alerta sintética de la base de riesgo: par publicado, marca = observado_en.
ALERTA_CON_PUNTAJE = soporte.rampa.ALERTA_OBSERVADA

#: Alertas que esta suite decide en la base del corte (la semilla no las toca).
DECIDIDAS_EN_BASE = {
    ALERTA_CAMINO_FELIZ,
    ALERTA_REPETICION,
    ALERTA_ESCALADA,
    ALERTA_RECHAZO,
    ALERTA_SNAPSHOT,
    ALERTA_LECTURA,
    ALERTA_CONFLICTO,
    ALERTA_SEGUNDA,
}

#: Snapshot de paridad de la ruta de ``ALERTA_CAMINO_FELIZ`` (§6.1, §5.4).
RUTA_MINUTOS = 4.286
RUTA_PASOS = ["LIM03", "LIM04", "LIM06"]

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
#: ``datos`` del registro de la decisión (mismos nombres que la tabla).
CLAVES_DATOS = [
    "decision_id",
    "alerta_id",
    "decision",
    "aeropuerto",
    "decidido_en",
    "motivo",
    "ruta_minutos",
    "ruta_pasos",
    "riesgo_mostrado",
    "riesgo_puntaje",
]
#: ``datos`` del ``POST``: el registro más el indicador de §4.2.
CLAVES_DATOS_POST = CLAVES_DATOS + ["idempotente"]

ESTADOS = {
    "PETICION_INVALIDA": 400,
    "NO_AUTENTICADO": 401,
    "SIN_PERMISO": 403,
    "NO_ENCONTRADO": 404,
    "CONFLICTO_IDEMPOTENCIA": 409,
    "LIMITE_EXCEDIDO": 429,
    "DEPENDENCIA_NO_DISPONIBLE": 503,
    "ERROR_INTERNO": 500,
}
MENSAJES = {
    "PETICION_INVALIDA": (
        "La petición no cumple el contrato: revisa los campos indicados en detalle."
    ),
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "NO_ENCONTRADO": "No existe el recurso solicitado.",
    "CONFLICTO_IDEMPOTENCIA": "La clave de idempotencia ya se usó con otra carga.",
    "LIMITE_EXCEDIDO": "Se superó el límite de consultas. Reintenta más tarde.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
    "ERROR_INTERNO": "Ocurrió un error no esperado. Informa el identificador de traza.",
}
FECHA_UTC = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def clave(numero: int) -> str:
    """``Idempotency-Key`` canónica UUID v4, distinta por caso."""

    return f"00000000-0000-4000-8000-{numero:012d}"


def url_decision(alerta_id: str) -> str:
    return RUTA_DECISION.format(alerta_id=alerta_id)


def url_detalle(alerta_id: str) -> str:
    return RUTA_DETALLE.format(alerta_id=alerta_id)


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
        soporte.preparar_riesgo(pg)
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


class BaseDecision(unittest.TestCase):
    """Cliente HTTP real por prueba, con su propio pool y su ``DATABASE_URL``."""

    #: Centinela: «usa el DSN del contenedor desechable».
    CONTENEDOR = object()

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.dsn = _PG.dsn()
        self.dsn_riesgo = _PG.dsn(base=soporte.BASE_RIESGO)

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

    # -- credenciales ----------------------------------------------------
    def credencial(
        self, sub: str, rol: str, aeropuerto: str | None = None
    ) -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)
        )

    def pasajero(self) -> dict[str, str]:
        return self.credencial(P1, "pasajero", "SCL")

    def operador(self, aeropuerto: str = "LIM") -> dict[str, str]:
        return self.credencial(OPERADOR, "operador", aeropuerto)

    def presentador(self) -> dict[str, str]:
        return self.credencial(PRESENTADOR, "presentador")

    def operador_sin_aeropuerto(self) -> dict[str, str]:
        return self.credencial(OPERADOR_SIN_AEROPUERTO, "operador")

    # -- llamadas --------------------------------------------------------
    def decidir(
        self,
        cliente: Any,
        alerta_id: str,
        *,
        decision: str = "CONFIRMADA",
        idempotency_key: str | None = None,
        motivo: str | None = None,
        cabecera_extra: dict[str, str] | None = None,
        cuerpo: dict[str, Any] | None = None,
        credencial: dict[str, str] | None = None,
        numero: int = 1,
    ) -> Any:
        """``POST`` de una decisión con la cabecera de idempotencia canónica."""

        contenido = dict(cuerpo) if cuerpo is not None else {"decision": decision}
        if motivo is not None and cuerpo is None:
            contenido["motivo"] = motivo
        cabeceras = dict(credencial or self.operador("LIM"))
        if idempotency_key is not None:
            cabeceras[CABECERA] = idempotency_key
        elif cabecera_extra is None or CABECERA not in cabecera_extra:
            cabeceras[CABECERA] = clave(numero)
        if cabecera_extra:
            cabeceras.update(cabecera_extra)
        return cliente.post(url_decision(alerta_id), json=contenido, headers=cabeceras)

    def leer(self, cliente: Any, alerta_id: str, credencial: dict[str, str] | None = None) -> Any:
        return cliente.get(
            url_decision(alerta_id), headers=credencial or self.operador("LIM")
        )

    # -- lectura de la base (propietario del contenedor, no el API) ------
    def filas_decision(self, alerta_id: str, base: str | None = None) -> list[dict[str, Any]]:
        """Filas de auditoría de una alerta, ya decodificadas desde JSON."""

        return soporte.json_de(
            self.pg,
            "select coalesce(json_agg(json_build_object("
            "'decision_id', decision_id, 'alerta_id', alerta_id, "
            "'decision', decision, 'actor_sub', actor_sub, "
            "'aeropuerto', aeropuerto, "
            "'decidido_en', to_char(decidido_en at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'), "
            "'motivo', motivo, 'ruta_minutos', ruta_minutos, "
            "'ruta_pasos', ruta_pasos, 'riesgo_mostrado', riesgo_mostrado, "
            "'riesgo_puntaje', riesgo_puntaje, "
            "'idempotencia_alcance', idempotencia_alcance, "
            "'clave_idempotencia', clave_idempotencia, "
            "'huella_peticion', huella_peticion)), '[]')::text "
            f"from public.decision_alerta where alerta_id = '{alerta_id}'",
            base=base or soporte.BASE,
        )

    def estado_de(self, alerta_id: str) -> str:
        return self.pg.escalar(
            f"select estado_alerta from public.alerta where alerta_id = '{alerta_id}'"
        )

    # -- aserciones del contrato -----------------------------------------
    def afirmar_sobre(self, respuesta: Any) -> dict[str, Any]:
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
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertRegex(sobre["meta"]["generado_en"], FECHA_UTC)
        self.assertRegex(sobre["meta"]["traza_id"], UUID)
        self.assertEqual(sobre["avisos"], [])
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
        self.assertEqual(sobre["avisos"], [])
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        if detalle is not None:
            self.assertEqual(sobre["error"]["detalle"], detalle)
        return sobre


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CaminoFeliz(BaseDecision):
    """Primera decisión, lectura posterior y detalle de la alerta."""

    def test_confirmar_registra_la_decision_y_la_publica_sin_cache(self) -> None:
        with self.cliente() as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_CAMINO_FELIZ,
                decision="CONFIRMADA",
                motivo="  Entrega verificada en faja  ",
                numero=1,
            )
            lectura = self.leer(cliente, ALERTA_CAMINO_FELIZ)
            condicional = cliente.get(
                url_decision(ALERTA_CAMINO_FELIZ),
                headers={
                    **self.operador("LIM"),
                    "If-None-Match": lectura.headers["etag"],
                },
            )

        sobre = self.afirmar_sobre(respuesta)
        datos = sobre["datos"]
        self.assertEqual(list(datos), CLAVES_DATOS_POST)
        self.assertEqual(datos["alerta_id"], ALERTA_CAMINO_FELIZ)
        self.assertEqual(datos["decision"], "CONFIRMADA")
        self.assertEqual(datos["aeropuerto"], "LIM")
        self.assertEqual(datos["motivo"], "Entrega verificada en faja")
        self.assertRegex(datos["decision_id"], UUID)
        self.assertRegex(datos["decidido_en"], FECHA_UTC)
        self.assertIs(datos["idempotente"], False)
        self.assertEqual(datos["ruta_minutos"], RUTA_MINUTOS)
        self.assertEqual(
            [paso["nodo_id"] for paso in datos["ruta_pasos"]], RUTA_PASOS
        )
        for paso in datos["ruta_pasos"]:
            self.assertEqual(sorted(paso), ["nodo_id", "nombre_zona"])
            self.assertTrue(paso["nombre_zona"])
        # Sin ``007`` no hay puntaje publicado: la variante es la genérica.
        self.assertIs(datos["riesgo_mostrado"], False)
        self.assertIsNone(datos["riesgo_puntaje"])
        # §4.2: una mutación no publica validador, solo la traza.
        self.assertNotIn("etag", {c.lower() for c in respuesta.headers})
        self.assertEqual(
            respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"]
        )

        registro = self.afirmar_sobre(lectura)
        self.assertEqual(list(registro["datos"]), CLAVES_DATOS)
        self.assertEqual(registro["datos"], {
            clave_: datos[clave_] for clave_ in CLAVES_DATOS
        })
        # El ``GET`` sí revalida (§4.2) y el ``304`` no trae cuerpo ni re-render.
        etag = lectura.headers.get("etag")
        self.assertTrue(etag)
        self.assertTrue(lectura.headers.get("cache-control"))
        self.assertEqual(condicional.status_code, 304, condicional.text)
        self.assertEqual(condicional.content, b"")
        self.assertEqual(condicional.headers["etag"], etag)
        self.assertRegex(condicional.headers["x-traza-id"], UUID)

    def test_el_detalle_expone_el_estado_decidido_sin_nuevas_claves(self) -> None:
        with self.cliente() as cliente:
            self.decidir(
                cliente, ALERTA_CAMINO_FELIZ, decision="CONFIRMADA", numero=1
            )
            detalle = cliente.get(
                url_detalle(ALERTA_CAMINO_FELIZ), headers=self.operador("LIM")
            )

        self.assertEqual(detalle.status_code, 200, detalle.text)
        datos = detalle.json()["datos"]
        self.assertEqual(
            list(datos),
            [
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
            ],
        )
        self.assertEqual(datos["alerta_id"], ALERTA_CAMINO_FELIZ)
        self.assertEqual(datos["estado_alerta"], "CONFIRMADA")
        self.assertIs(datos["confirmacion_requerida"], False)
        self.assertEqual(
            [paso["nodo_id"] for paso in datos["ruta"]["pasos"]], RUTA_PASOS
        )

    def test_rechazar_cierra_la_alerta_y_conserva_el_motivo(self) -> None:
        with self.cliente() as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_RECHAZO,
                decision="RECHAZADA",
                motivo="Sello de entrega ilegible",
                numero=2,
                credencial=self.operador("LIM"),
            )
            detalle = cliente.get(
                url_detalle(ALERTA_RECHAZO), headers=self.operador("LIM")
            )

        sobre = self.afirmar_sobre(respuesta)
        self.assertEqual(sobre["datos"]["decision"], "RECHAZADA")
        self.assertEqual(sobre["datos"]["motivo"], "Sello de entrega ilegible")
        self.assertEqual(detalle.json()["datos"]["estado_alerta"], "RECHAZADA")
        self.assertIs(detalle.json()["datos"]["confirmacion_requerida"], False)

    def test_escalar_deja_la_alerta_en_revision(self) -> None:
        with self.cliente() as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_ESCALADA,
                decision="ESCALADA",
                motivo="Requiere supervisión de rampa",
                numero=3,
            )

        sobre = self.afirmar_sobre(respuesta)
        self.assertEqual(sobre["datos"]["decision"], "ESCALADA")
        self.assertEqual(
            sobre["datos"]["ruta_minutos"], 8.62
        )
        self.assertEqual(self.estado_de(ALERTA_ESCALADA), "EN_REVISION")
        with self.cliente() as cliente:
            detalle = cliente.get(
                url_detalle(ALERTA_ESCALADA), headers=self.operador("LIM")
            )
        self.assertEqual(detalle.json()["datos"]["estado_alerta"], "EN_REVISION")
        self.assertIs(detalle.json()["datos"]["confirmacion_requerida"], False)

    def test_la_fila_de_auditoria_guarda_el_snapshot_y_el_actor(self) -> None:
        with self.cliente() as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_SNAPSHOT,
                decision="CONFIRMADA",
                motivo=None,
                numero=4,
            )

        sobre = self.afirmar_sobre(respuesta)
        filas = self.filas_decision(ALERTA_SNAPSHOT)
        self.assertEqual(len(filas), 1, filas)
        fila = filas[0]
        self.assertEqual(fila["alerta_id"], ALERTA_SNAPSHOT)
        self.assertEqual(fila["decision_id"], sobre["datos"]["decision_id"])
        self.assertEqual(fila["decision"], "CONFIRMADA")
        self.assertEqual(fila["actor_sub"], OPERADOR)
        self.assertEqual(fila["aeropuerto"], "LIM")
        self.assertRegex(fila["decidido_en"], FECHA_UTC)
        self.assertIsNone(fila["motivo"])
        # Snapshot de la ruta del Centinela: minutos y pasos, no la alerta viva.
        self.assertEqual(fila["ruta_minutos"], RUTA_MINUTOS)
        self.assertEqual(
            [paso["nodo_id"] for paso in fila["ruta_pasos"]], RUTA_PASOS
        )
        # Sin puntaje publicado al corte: se registra que no se mostró.
        self.assertIs(fila["riesgo_mostrado"], False)
        self.assertIsNone(fila["riesgo_puntaje"])
        # Alcance y huella canónicos, los del módulo commiteado de idempotencia.
        self.assertEqual(
            fila["idempotencia_alcance"],
            clave_de_almacen(
                principal=OPERADOR, recurso=RECURSO_IDEMPOTENCIA, clave=clave(4)
            ),
        )
        self.assertEqual(fila["clave_idempotencia"], clave(4))
        self.assertEqual(
            fila["huella_peticion"],
            huella_del_cuerpo(
                {"alerta_id": ALERTA_SNAPSHOT, "decision": "CONFIRMADA", "motivo": None}
            ),
        )

    def test_la_auditoria_guarda_el_puntaje_cuando_estaba_disponible(self) -> None:
        with self.cliente(dsn=self.dsn_riesgo) as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_CON_PUNTAJE,
                decision="CONFIRMADA",
                numero=5,
            )

        sobre = self.afirmar_sobre(respuesta)
        self.assertIs(sobre["datos"]["riesgo_mostrado"], True)
        self.assertEqual(sobre["datos"]["riesgo_puntaje"], soporte.PUNTAJE_RIESGO)
        filas = self.filas_decision(ALERTA_CON_PUNTAJE, base=soporte.BASE_RIESGO)
        self.assertEqual(len(filas), 1, filas)
        self.assertIs(filas[0]["riesgo_mostrado"], True)
        self.assertEqual(filas[0]["riesgo_puntaje"], soporte.PUNTAJE_RIESGO)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Idempotencia(BaseDecision):
    """Repetición, conflicto de carga y segunda decisión (§4.2, §7.4)."""

    def test_repetir_la_clave_devuelve_el_mismo_registro_sin_escribir(self) -> None:
        cuerpo = {"decision": "CONFIRMADA", "motivo": "Revisión de rampa"}
        with self.cliente() as cliente:
            primera = self.decidir(
                cliente,
                ALERTA_REPETICION,
                cuerpo=cuerpo,
                idempotency_key=clave(10),
            )
            repetida = self.decidir(
                cliente,
                ALERTA_REPETICION,
                cuerpo=cuerpo,
                idempotency_key=clave(10),
            )

        inicial = self.afirmar_sobre(primera)
        self.assertIs(inicial["datos"]["idempotente"], False)
        otra = self.afirmar_sobre(repetida)
        self.assertIs(otra["datos"]["idempotente"], True)
        self.assertEqual(otra["datos"], {**inicial["datos"], "idempotente": True})
        self.assertEqual(len(self.filas_decision(ALERTA_REPETICION)), 1)
        self.assertEqual(self.estado_de(ALERTA_REPETICION), "CONFIRMADA")

    def test_reutilizar_la_clave_con_otro_cuerpo_es_conflicto(self) -> None:
        with self.cliente() as cliente:
            primera = self.decidir(
                cliente,
                ALERTA_CONFLICTO,
                decision="CONFIRMADA",
                numero=11,
                credencial=self.operador("SCL"),
            )
            segunda = self.decidir(
                cliente,
                ALERTA_CONFLICTO,
                decision="RECHAZADA",
                numero=11,
                credencial=self.operador("SCL"),
            )

        self.afirmar_sobre(primera)
        self.afirmar_error(
            segunda,
            "CONFLICTO_IDEMPOTENCIA",
            detalle={"campo": CABECERA, "motivo": MOTIVO_CUERPO_DISTINTO},
        )
        # El historial no se reescribe: sigue la primera decisión.
        filas = self.filas_decision(ALERTA_CONFLICTO)
        self.assertEqual(len(filas), 1, filas)
        self.assertEqual(filas[0]["decision"], "CONFIRMADA")
        self.assertEqual(self.estado_de(ALERTA_CONFLICTO), "CONFIRMADA")

    def test_una_segunda_decision_con_otra_clave_es_rechazada(self) -> None:
        with self.cliente() as cliente:
            primera = self.decidir(
                cliente,
                ALERTA_SEGUNDA,
                decision="CONFIRMADA",
                numero=12,
                credencial=self.operador("SCL"),
            )
            segunda = self.decidir(
                cliente,
                ALERTA_SEGUNDA,
                decision="RECHAZADA",
                numero=13,
                credencial=self.operador("SCL"),
            )
            lectura = self.leer(cliente, ALERTA_SEGUNDA, self.operador("SCL"))

        self.afirmar_sobre(primera)
        self.afirmar_error(
            segunda,
            "CONFLICTO_IDEMPOTENCIA",
            detalle={"campo": "decision", "motivo": MOTIVO_YA_DECIDIDA},
        )
        filas = self.filas_decision(ALERTA_SEGUNDA)
        self.assertEqual(len(filas), 1, filas)
        self.assertEqual(filas[0]["decision"], "CONFIRMADA")
        self.assertEqual(self.estado_de(ALERTA_SEGUNDA), "CONFIRMADA")
        # La lectura sigue devolviendo la decisión original.
        self.assertEqual(lectura.json()["datos"]["decision"], "CONFIRMADA")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Permisos(BaseDecision):
    """Matriz de §8 y el 404 indistinguible de la alerta ajena."""

    def test_el_operador_de_otro_aeropuerto_recibe_el_mismo_404(self) -> None:
        with self.cliente() as cliente:
            ajena = self.decidir(
                cliente,
                ALERTA_AJENA,
                decision="CONFIRMADA",
                numero=20,
                credencial=self.operador("LIM"),
            )
            inexistente = self.decidir(
                cliente,
                ALERTA_INEXISTENTE,
                decision="CONFIRMADA",
                numero=21,
                credencial=self.operador("LIM"),
            )
            ajena_leida = self.leer(cliente, ALERTA_AJENA, self.operador("LIM"))
            inexistente_leida = self.leer(
                cliente, ALERTA_INEXISTENTE, self.operador("LIM")
            )

        una = self.afirmar_error(ajena, "NO_ENCONTRADO", detalle={"rol": "operador"})
        otra = self.afirmar_error(
            inexistente, "NO_ENCONTRADO", detalle={"rol": "operador"}
        )
        self.assertEqual(una["error"]["detalle"], otra["error"]["detalle"])
        self.assertEqual(una["error"]["mensaje"], otra["error"]["mensaje"])
        self.afirmar_error(ajena_leida, "NO_ENCONTRADO", detalle={"rol": "operador"})
        self.afirmar_error(
            inexistente_leida, "NO_ENCONTRADO", detalle={"rol": "operador"}
        )
        # Nada se escribió en la alerta ajena.
        self.assertEqual(self.filas_decision(ALERTA_AJENA), [])
        self.assertEqual(self.estado_de(ALERTA_AJENA), "PENDIENTE_REVISION")

    def test_el_presentador_lee_pero_no_decide(self) -> None:
        with self.cliente() as cliente:
            mutacion = self.decidir(
                cliente,
                ALERTA_SIN_ACCESO,
                decision="CONFIRMADA",
                numero=22,
                credencial=self.presentador(),
            )
            sin_decision = self.leer(cliente, ALERTA_SIN_DECISION, self.presentador())

        self.afirmar_error(
            mutacion, "SIN_PERMISO", detalle={"rol": "presentador"}
        )
        self.assertEqual(self.filas_decision(ALERTA_SIN_ACCESO), [])
        self.assertEqual(self.estado_de(ALERTA_SIN_ACCESO), "PENDIENTE_REVISION")
        self.afirmar_error(
            sin_decision, "NO_ENCONTRADO", detalle={"rol": "presentador"}
        )

    def test_el_presentador_lee_una_decision_registrada(self) -> None:
        with self.cliente() as cliente:
            self.decidir(
                cliente, ALERTA_LECTURA, decision="CONFIRMADA", numero=23
            )
            lectura = self.leer(cliente, ALERTA_LECTURA, self.presentador())

        sobre = self.afirmar_sobre(lectura)
        self.assertEqual(sobre["datos"]["alerta_id"], ALERTA_LECTURA)
        self.assertEqual(sobre["datos"]["decision"], "CONFIRMADA")
        # El ``sub`` del actor no es parte de la lectura de §8.
        self.assertNotIn(OPERADOR, json.dumps(sobre))

    def test_el_pasajero_no_accede_y_no_consume_base(self) -> None:
        with self.cliente(dsn=None) as cliente:
            mutacion = self.decidir(
                cliente,
                ALERTA_SIN_ACCESO,
                decision="CONFIRMADA",
                numero=24,
                credencial=self.pasajero(),
            )
            lectura = self.leer(cliente, ALERTA_SIN_ACCESO, self.pasajero())

        self.afirmar_error(mutacion, "SIN_PERMISO", detalle={"rol": "pasajero"})
        self.afirmar_error(lectura, "SIN_PERMISO", detalle={"rol": "pasajero"})

    def test_el_operador_sin_aeropuerto_no_escribe(self) -> None:
        with self.cliente(dsn=None) as cliente:
            mutacion = self.decidir(
                cliente,
                ALERTA_SIN_ACCESO,
                decision="CONFIRMADA",
                numero=25,
                credencial=self.operador_sin_aeropuerto(),
            )
            lectura = self.leer(
                cliente, ALERTA_SIN_ACCESO, self.operador_sin_aeropuerto()
            )

        self.afirmar_error(mutacion, "SIN_PERMISO", detalle={"rol": "operador"})
        self.afirmar_error(lectura, "SIN_PERMISO", detalle={"rol": "operador"})

    def test_sin_token_es_401_y_no_escribe(self) -> None:
        with self.cliente(dsn=None) as cliente:
            mutacion = cliente.post(
                url_decision(ALERTA_SIN_ACCESO),
                json={"decision": "CONFIRMADA"},
                headers={CABECERA: clave(26)},
            )
            lectura = cliente.get(url_decision(ALERTA_SIN_ACCESO))

        self.afirmar_error(mutacion, "NO_AUTENTICADO")
        self.afirmar_error(lectura, "NO_AUTENTICADO")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Validacion(BaseDecision):
    """Forma del cuerpo y de la cabecera antes de tocar el almacén."""

    def test_sin_clave_de_idempotencia_es_400(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.post(
                url_decision(ALERTA_VALIDACION),
                json={"decision": "CONFIRMADA"},
                headers=self.operador("LIM"),
            )

        self.afirmar_error(respuesta, "PETICION_INVALIDA")

    def test_una_clave_que_no_es_uuid_v4_es_400(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_VALIDACION,
                idempotency_key="no-es-uuid",
                numero=30,
            )

        self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            detalle={"campo": CABECERA, "motivo": "no_es_uuid"},
        )

    def test_un_cuerpo_con_claves_de_mas_es_400(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = self.decidir(
                cliente,
                ALERTA_VALIDACION,
                cuerpo={"decision": "CONFIRMADA", "aprobado": True},
                numero=31,
            )
            ilegal = self.decidir(
                cliente,
                ALERTA_VALIDACION,
                cuerpo={"decision": "PENDIENTE_REVISION"},
                numero=32,
            )
            largo = self.decidir(
                cliente,
                ALERTA_VALIDACION,
                cuerpo={"decision": "CONFIRMADA", "motivo": "x" * 501},
                numero=33,
            )

        self.afirmar_error(respuesta, "PETICION_INVALIDA")
        self.afirmar_error(ilegal, "PETICION_INVALIDA")
        self.afirmar_error(largo, "PETICION_INVALIDA")
        self.assertEqual(self.filas_decision(ALERTA_VALIDACION), [])
        self.assertEqual(self.estado_de(ALERTA_VALIDACION), "PENDIENTE_REVISION")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Preservacion(BaseDecision):
    """La semilla y el contrato previo siguen como estaban."""

    def test_la_semilla_no_cambia_fuera_de_las_alertas_decididas(self) -> None:
        filas = soporte.json_de(
            self.pg,
            "select coalesce(json_agg(json_build_object("
            "'alerta_id', a.alerta_id, 'estado_alerta', a.estado_alerta, "
            "'decisiones', (select count(*) from public.decision_alerta d "
            "where d.alerta_id = a.alerta_id))), '[]')::text "
            "from public.alerta a",
        )
        self.assertEqual(len(filas), 30, "la semilla perdió o duplicó alertas")
        for fila in filas:
            with self.subTest(alerta_id=fila["alerta_id"]):
                if fila["alerta_id"] in DECIDIDAS_EN_BASE:
                    self.assertLessEqual(fila["decisiones"], 1)
                    if fila["decisiones"] == 1:
                        self.assertIn(
                            fila["estado_alerta"],
                            ("CONFIRMADA", "RECHAZADA", "EN_REVISION"),
                        )
                else:
                    self.assertEqual(fila["estado_alerta"], "PENDIENTE_REVISION")
                    self.assertEqual(fila["decisiones"], 0)

    def test_una_alerta_sin_decision_sigue_pidiendo_confirmacion(self) -> None:
        with self.cliente() as cliente:
            detalle = cliente.get(
                url_detalle(ALERTA_SIN_DECISION), headers=self.operador("SCL")
            )
            lectura = self.leer(cliente, ALERTA_SIN_DECISION, self.operador("SCL"))

        datos = detalle.json()["datos"]
        self.assertEqual(datos["estado_alerta"], "PENDIENTE_REVISION")
        self.assertIs(datos["confirmacion_requerida"], True)
        self.afirmar_error(lectura, "NO_ENCONTRADO", detalle={"rol": "operador"})

    def test_el_contrato_publica_las_dos_operaciones(self) -> None:
        with self.cliente(dsn=None) as cliente:
            documento = cliente.get("/api/v1/openapi.json").json()

        operaciones = documento["paths"][RUTA_DECISION]
        self.assertEqual(set(operaciones), {"get", "post"})
        for metodo, operacion in operaciones.items():
            with self.subTest(metodo=metodo):
                self.assertEqual(operacion["security"], [{"SupabaseJwt": []}])
                self.assertIn("429", operacion["responses"])
        post = operaciones["post"]
        self.assertIn("409", post["responses"])
        cabeceras = {p["name"]: p for p in post["parameters"]}
        self.assertIs(cabeceras[CABECERA]["required"], True)
        esquema = post["requestBody"]["content"]["application/json"]["schema"]
        self.assertIn("SolicitudDecision", json.dumps(esquema))
        self.assertEqual(
            post["responses"]["200"]["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/Sobre_DecisionEjecutada_",
        )
        get = operaciones["get"]
        self.assertEqual(
            get["responses"]["200"]["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/Sobre_DecisionRegistrada_",
        )
        self.assertIn("404", get["responses"])


if __name__ == "__main__":
    unittest.main()
