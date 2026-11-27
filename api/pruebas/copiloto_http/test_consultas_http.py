#!/usr/bin/env python3
"""Pruebas HTTP del Copiloto de Equipaje (T12 · S3·S5·S8 · §5.2/§6.2/§8).

Ejercitan ``POST /api/v1/copiloto/consultas`` con la app **real** de FastAPI
(``app.main.crear_app``, que ya publica la ruta y su ``meta.recurso``), la
verificación JWT commiteada de ``app.seguridad`` y un
Postgres desechable con ``001``–``003``, ``006_consultas.sql`` y su reemplazo
aditivo ``009_consulta_fuente_opcional.sql``, rol de acceso no privilegiado
``api_login`` (miembro de ``api_app``) y fixtures de la semilla.

Reglas que fija esta suite, todas verificables desde HTTP:

- sobre único de §4.1 con las cinco claves en orden, ``meta`` de siete claves,
  ``meta.recurso`` ``copiloto.consultas``, ``meta.origen`` ``postgres`` y el
  corte efectivo publicado con precisión de segundos;
- caso histórico exacto: ``BAG-000040`` al corte ``2026-07-01T17:36:00Z`` con
  el escaneo ``EVT-0000226`` (check-in en ``Recepción``, Santiago, ``17:16``,
  ``016_nombre_zona.sql``) y cita documental local;
- la frase del ``ESTADO`` se entiende a la primera y no publica códigos
  internos: nombra la zona por su ``nombre_zona``, traduce el tipo de evento y
  deja fuera el ``nodo_id`` y el código del equipaje; la misma frase sale para
  ``pasajero`` y ``operador``, aunque ``public.nodo`` siga siendo invisible a la
  transacción del pasajero (RLS intacta);
- primera consulta, repetición con la misma clave (mismo ``datos``,
  ``idempotente: true``, **sin** avanzar estado ni consumir número) y conflicto
  de la misma clave con otra carga (``409``), sin escrituras;
- equipaje ajeno e inexistente son indistinguibles (mismo ``403`` y mismo
  ``detalle``), sin sonda de existencia y sin filas escritas;
- matriz de §8: ``pasajero`` propio y ``operador`` de su aeropuerto consultan;
  ``presentador``, ``operador`` sin aeropuerto, aeropuerto ajeno y ``sub`` que
  no es UUID reciben ``403``; sin token, ``401``;
- validación antes del almacén: pregunta vacía o > 450, canal fuera de
  catálogo, dos códigos ``BAG-`` distintos, código distinto del declarado,
  ``Idempotency-Key`` ausente o no UUID, corte futuro o sin zona;
- «Actualización pendiente» sin lecturas al corte y guardas de canal
  (``FUERA_DE_ALCANCE`` sin cita): respuesta correcta, sin afirmar pérdida, sin
  cita generada y **registrada** con un ``CON-`` real (``009``), que se repite
  con la misma clave sin escribir ni consumir número y que sigue dando ``409``
  con otra carga;
- ningún ``200`` queda fuera del almacén: ``consulta_id`` es obligatorio en el
  contrato y el respaldo del adaptador que publicaba ``null`` ya no existe;
- la pregunta cruda no se registra en ninguna forma y las fuentes solo pueden
  ser escaneos del equipaje ya autorizados o documentos del JSON local;
- clasificador externo opcional (§6.2 puntos 1–3), **apagado por defecto**: con
  el interruptor apagado el modo es ``ESTRUCTURADO`` y no se llama al
  transporte; con proveedor encendido y una clave válida el modo es
  ``CLASIFICADOR_EXTERNO`` y solo sale la pregunta enmascarada más el catálogo
  cerrado; una caída del proveedor se publica como ``RESPALDO_ESTRUCTURADO``
  sin cambiar la forma del sobre; una guarda de canal gana antes de llamar al
  proveedor. El transporte es siempre un falso inyectado: no hay sockets de
  proveedor ni credenciales reales;
- ``POST`` no publica ``ETag`` ni responde ``304``;
- almacén ausente o inalcanzable: ``503 DEPENDENCIA_NO_DISPONIBLE`` saneado.

Ejecución (necesita Docker local con la imagen y las dependencias del servicio;
no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto_http -v

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, la suite se omite con
motivo explícito.
"""

from __future__ import annotations

import json
import os
import re
import unittest
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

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

# -- vocabulario del escenario (§2, §8) -------------------------------------

P1 = soporte.P1
P2 = soporte.P2
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"
SUB_NO_UUID = "pasajero-1"

HISTORICO = soporte.HISTORICO
AJENO = soporte.AJENO
SIN_LECTURAS = soporte.SIN_LECTURAS
INEXISTENTE = "BAG-999999"

RUTA = "/api/v1/copiloto/consultas"
RECURSO = "copiloto.consultas"
CABECERA = "Idempotency-Key"
VERSION_DATOS = "semilla-2026-11-18"

#: Corte de la referencia histórica commiteada (T09) para ``BAG-000040``.
CORTE = "2026-07-01T17:36:00Z"
#: El mismo instante expresado en otra zona horaria: misma carga canónica.
CORTE_OTRA_ZONA = "2026-07-01T19:36:00+02:00"

#: Claves v4 distintas por prueba: la idempotencia es por alcance + clave.
CLAVE = "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"
CLAVE_REPETICION = "5b2f7c1d-9a3e-4c6b-8d0f-2e4a6b8c0d1f"
CLAVE_CONFLICTO = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
CLAVE_ZONA = "3a4b5c6d-7e8f-4a9b-8c0d-1e2f3a4b5c6d"
CLAVE_OPERADOR = "4b5c6d7e-8f9a-4b0c-9d1e-2f3a4b5c6d7e"
CLAVE_AJENA = "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f"
CLAVE_PENDIENTE = "7d8e9f0a-1b2c-4d3e-9f4a-5b6c7d8e9f0a"
CLAVE_GUARDA = "8e9f0a1b-2c3d-4e4f-8a5b-6c7d8e9f0a1b"
CLAVE_GUARDA_EVASIVA = "c1d2e3f4-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
CLAVE_GUION = "d2e3f4a5-6b7c-4d8e-9f0a-1b2c3d4e5f6a"
CLAVE_GUION_AJENO = "e3f4a5b6-7c8d-4e9f-8a0b-1c2d3e4f5a6b"
CLAVE_SENTINELA = "9f0a1b2c-3d4e-4f5a-9b6c-7d8e9f0a1b2c"
CLAVE_PASAJERO = "ab1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
CLAVE_SIN_DSN = "bc2d3e4f-5a6b-4c7d-9e8f-0a1b2c3d4e5f"
CLAVE_CLASIFICADOR = "cd3e4f5a-6b7c-4d8e-9f0a-1b2c3d4e5f60"
CLAVE_RESPALDO = "de4f5a6b-7c8d-4e9f-8a0b-1c2d3e4f5061"
CLAVE_GUARDA_CLASIFICADOR = "ef5a6b7c-8d9e-4f0a-9b1c-2d3e4f506172"
CLAVE_APAGADO = "f06b7c8d-9e0f-4a1b-8c2d-3e4f50617283"
CLAVE_ZONA_PASAJERO = "a1b2c3d4-e5f6-4718-9a2b-3c4d5e6f7081"
CLAVE_ZONA_OPERADOR = "b2c3d4e5-f6a7-4819-8b3c-4d5e6f708192"

#: Credenciales de mentira del proveedor opcional: nunca hay claves reales.
PROVEEDOR_CLAVE = "clave-de-prueba-sin-valor"
PROVEEDOR_URL = "https://proveedor.invalid/v1"
PROVEEDOR_MODELO = "modelo-de-prueba"

#: Nombres y orden de las claves del contrato (§4.1, §4.2, §5.2).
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
    "consulta_id",
    "intencion",
    "corte_utc",
    "requiere_humano",
    "segmentos",
    "modo",
    "idempotente",
]
CLAVES_SEGMENTO = ["tipo", "titulo", "mensaje", "fuente"]
CLAVES_FUENTE = ["tipo", "id", "referencia", "url"]

MENSAJES = {
    "PETICION_INVALIDA": (
        "La petición no cumple el contrato: revisa los campos indicados en detalle."
    ),
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "CONFLICTO_IDEMPOTENCIA": "La clave de idempotencia ya se usó con otra carga.",
    "DEPENDENCIA_NO_DISPONIBLE": (
        "El almacén de datos no responde. Reintenta en unos segundos."
    ),
}
ESTADOS = {
    "PETICION_INVALIDA": 400,
    "NO_AUTENTICADO": 401,
    "SIN_PERMISO": 403,
    "CONFLICTO_IDEMPOTENCIA": 409,
    "DEPENDENCIA_NO_DISPONIBLE": 503,
}
FECHA_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
CONSULTA_ID = re.compile(r"^CON-\d{5}$")
DOCUMENTO_ID = re.compile(r"^DOC-\d{3}$")
ESCANEO_ID = re.compile(r"^EVT-\d{7}$")

#: Aviso de la respuesta mixta (§5.2, texto exacto).
AVISO_MIXTA = {
    "codigo": "RESPUESTA_MIXTA",
    "nivel": "info",
    "mensaje": "La respuesta combina estado confirmado y procedimiento documental.",
}
#: Textos exactos de la composición commiteada (§5.2, §6.2).
MENSAJE_HISTORICO = (
    "Última lectura confirmada: check-in en Recepción, Santiago, "
    "01/07/2026 17:16 UTC."
)
#: ``fuente.referencia`` del escaneo citado: tipo de evento legible y zona.
REFERENCIA_HISTORICA = "Check-in · Recepción"
TITULO_PENDIENTE = "Actualización pendiente"

#: Claims de un pasajero para leer ``seguridad.nombre_zona`` como el API (§8).
CLAIMS_PASAJERO = (
    '{"sub":"%s","app_metadata":{"rol":"pasajero"}}' % P1
)

# -- utilidades de fechas ---------------------------------------------------


def _instante(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def _iso(momento: datetime) -> str:
    return (
        momento.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


# -- módulo: un contenedor desechable ---------------------------------------

_PG: "soporte.PostgresLocal | None" = None
_ERROR_ARRANQUE: str | None = None
CLAVES: Any = None
#: Ids de los documentos del JSON local aprobado (§6.2).
DOCUMENTOS: set[str] = set()


def setUpModule() -> None:  # noqa: N802 (API de unittest)
    global _PG, _ERROR_ARRANQUE, CLAVES, DOCUMENTOS
    if TestClient is None:  # pragma: no cover - sin dependencias
        raise unittest.SkipTest(MOTIVO_OMISION)
    from app.servicios.documentos import cargar_base_conocimiento_archivo

    CLAVES = soporte.autenticacion.Claves()
    base = cargar_base_conocimiento_archivo(
        RAIZ_API.parent / "datasets" / "agentes" / "base_conocimiento.json"
    )
    DOCUMENTOS = set(base.documentos)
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


class BaseCopiloto(unittest.TestCase):
    """Cliente HTTP real por prueba, con su app, su pool y ``DATABASE_URL``."""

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
        """App nueva + ``TestClient`` y ``DATABASE_URL`` de la prueba.

        ``dsn`` por defecto es el del contenedor; ``None`` simula un despliegue
        sin ``DATABASE_URL``. Al salir se restaura el entorno y el ciclo de vida
        cierra el pool de la app.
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

    def pasajero(self, sub: str = P1) -> dict[str, str]:
        return self.credencial(sub, "pasajero")

    def operador(self, aeropuerto: str = "SCL") -> dict[str, str]:
        return self.credencial(OPERADOR, "operador", aeropuerto)

    def presentador(self) -> dict[str, str]:
        return self.credencial(PRESENTADOR, "presentador")

    # -- peticiones ------------------------------------------------------
    def cuerpo(
        self,
        pregunta: str,
        *,
        equipaje: str = HISTORICO,
        corte: str | None = CORTE,
        canal: str = "APP",
        **extra: Any,
    ) -> dict[str, Any]:
        cuerpo: dict[str, Any] = {
            "pregunta": pregunta,
            "equipaje_id": equipaje,
            "canal": canal,
        }
        if corte is not None:
            cuerpo["corte_utc"] = corte
        cuerpo.update(extra)
        return cuerpo

    def consultar(
        self,
        cliente: Any,
        credenciales: dict[str, str],
        cuerpo: Any,
        *,
        clave: str | None = CLAVE,
        **cabeceras_extra: str,
    ) -> Any:
        cabeceras = dict(credenciales)
        if clave is not None:
            cabeceras[CABECERA] = clave
        cabeceras.update(cabeceras_extra)
        return cliente.post(RUTA, json=cuerpo, headers=cabeceras)

    # -- estado del almacén (lectura del propietario, no del API) --------
    def contar(self, tabla: str) -> int:
        return int(self.pg.escalar(f"select count(*) from public.{tabla};"))

    def secuencia(self) -> str:
        """``last_value`` e ``is_called`` de la secuencia de consultas en línea.

        La secuencia nace en ``90001`` sin llamar: solo el par distingue «sin
        consumo» de «una consulta ya numerada».
        """

        return self.pg.escalar(
            "select last_value::text || '|' || is_called::text"
            " from public.consulta_numero_seq;"
        )

    def filas(self, sql: str) -> list[str]:
        """Filas no vacías de una consulta del propietario (una por línea)."""

        return [linea for linea in self.pg.consulta(sql).splitlines() if linea != ""]

    def filas_consulta(self) -> list[str]:
        return self.filas(
            "select consulta_id || '|' || equipaje_id || '|' ||"
            " to_char(fecha_hora_utc at time zone 'UTC',"
            " 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') || '|' || tipo_consulta || '|' ||"
            " canal || '|' || coalesce(alerta_id, '-') || '|' || estado_atencion ||"
            " '|' || requiere_humano from public.consulta order by consulta_id;"
        )

    def instantanea(self, clave: str = CLAVE) -> str:
        return self.pg.escalar(
            "select respuesta::text from public.consulta_idempotencia "
            f"where clave_idempotencia = '{clave}';"
        )

    # -- aserciones del contrato -----------------------------------------
    def afirmar_sobre(self, respuesta: Any, corte: str = CORTE) -> dict[str, Any]:
        """Sobre de éxito de §4.1 con cinco claves, ``meta`` y ``datos``."""

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertTrue(sobre["ok"])
        self.assertIsNone(sobre["error"])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        meta = sobre["meta"]
        self.assertEqual(meta["api"], "v1")
        self.assertEqual(meta["recurso"], RECURSO)
        self.assertEqual(meta["origen"], "postgres")
        self.assertEqual(meta["version_datos"], VERSION_DATOS)
        self.assertEqual(meta["corte_utc"], corte)
        self.assertEqual(FECHA_UTC.fullmatch(meta["generado_en"]) is not None, True)
        self.assertEqual(
            uuid.UUID(meta["traza_id"]).version,
            4,
            "meta.traza_id debe ser un UUID v4 (§4.2)",
        )
        self.assertEqual(respuesta.headers.get("X-Traza-Id"), meta["traza_id"])
        self.assertEqual(list(sobre["datos"]), CLAVES_DATOS)
        for segmento in sobre["datos"]["segmentos"]:
            self.assertEqual(list(segmento), CLAVES_SEGMENTO)
            if segmento["fuente"] is not None:
                self.assertEqual(list(segmento["fuente"]), CLAVES_FUENTE)
        return sobre

    def afirmar_error(
        self, respuesta: Any, codigo: str
    ) -> dict[str, Any]:
        """Sobre de error único de §4.3 con el mensaje y el estado del catálogo."""

        self.assertEqual(respuesta.status_code, ESTADOS[codigo], respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertFalse(sobre["ok"])
        self.assertIsNone(sobre["datos"])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["origen"], "servicio")
        self.assertEqual(sobre["avisos"], [])
        error = sobre["error"]
        self.assertEqual(error["codigo"], codigo)
        self.assertEqual(error["mensaje"], MENSAJES[codigo])
        self.assertEqual(error["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers.get("X-Traza-Id"), error["traza_id"])
        return sobre


# ---------------------------------------------------------------------------
# 1. Sobre único y caso histórico exacto
# ---------------------------------------------------------------------------


class TestConsultaHistorica(BaseCopiloto):
    """Primera consulta del caso de referencia con escritura atómica."""

    def test_caso_historico_exacto_se_registra_una_vez(self) -> None:
        antes_consulta = self.contar("consulta")
        antes_claves = self.contar("consulta_idempotencia")
        with self.cliente() as cliente:
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
            )
            sobre = self.afirmar_sobre(respuesta)
            datos = sobre["datos"]
            self.assertEqual(datos["consulta_id"][:4], "CON-")
            self.assertEqual(CONSULTA_ID.fullmatch(datos["consulta_id"]) is not None, True)
            self.assertGreaterEqual(int(datos["consulta_id"][4:]), 90001)
            self.assertEqual(datos["intencion"], "MIXTA")
            self.assertEqual(datos["corte_utc"], CORTE)
            self.assertIs(datos["requiere_humano"], False)
            self.assertEqual(datos["modo"], "ESTRUCTURADO")
            self.assertIs(datos["idempotente"], False)
            self.assertEqual(sobre["avisos"], [AVISO_MIXTA])

            estado, procedimiento = datos["segmentos"]
            self.assertEqual(estado["tipo"], "ESTADO")
            self.assertEqual(estado["titulo"], "Equipaje recibido")
            self.assertEqual(estado["mensaje"], MENSAJE_HISTORICO)
            self.assertEqual(
                estado["fuente"],
                {
                    "tipo": "ESCANEO",
                    "id": "EVT-0000226",
                    "referencia": REFERENCIA_HISTORICA,
                    "url": None,
                },
            )
            self.assertEqual(procedimiento["tipo"], "PROCEDIMIENTO")
            self.assertEqual(procedimiento["fuente"]["tipo"], "DOCUMENTO")
            self.assertIn(procedimiento["fuente"]["id"], DOCUMENTOS)

            # POST no publica validador de caché (§4.2: ETag es de GET).
            self.assertIsNone(respuesta.headers.get("etag"))
            condicional = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE,
                **{"If-None-Match": "*"},
            )
            self.assertEqual(condicional.status_code, 200)
            self.assertNotEqual(condicional.status_code, 304)
            self.assertIs(condicional.json()["datos"]["idempotente"], True)

        self.assertEqual(self.contar("consulta"), antes_consulta + 1)
        self.assertEqual(self.contar("consulta_idempotencia"), antes_claves + 1)
        self.assertEqual(self.secuencia().split("|")[1], "true")

        filas = [f for f in self.filas_consulta() if f.startswith(datos["consulta_id"])]
        self.assertEqual(len(filas), 1)
        consulta_id, equipaje, fecha, tipo, canal, alerta, atencion, requiere = (
            filas[0].split("|")
        )
        self.assertEqual(equipaje, HISTORICO)
        self.assertEqual(tipo, "CONSULTA_ESTADO")
        self.assertEqual(canal, "APP")
        self.assertEqual(alerta, "-")
        self.assertEqual(atencion, "PENDIENTE")
        self.assertEqual(requiere, "false")
        # El instante de registro es el reloj del servidor, no el corte histórico.
        self.assertNotEqual(fecha, CORTE)
        self.assertLess(abs((_instante(fecha) - datetime.now(timezone.utc)).total_seconds()), 300)


# ---------------------------------------------------------------------------
# 2. Zona de la última lectura: lenguaje corriente sin exponer el catálogo
# ---------------------------------------------------------------------------


class TestZonaDelEstado(BaseCopiloto):
    """La frase nombra la zona sin abrir ``public.nodo`` al pasajero (§2, §8).

    La política ``nodo_lectura_por_rol`` de ``002_rls.sql`` no devuelve filas a
    ``pasajero``; ``seguridad.nombre_zona`` (``016_nombre_zona.sql``) resuelve
    **un** nombre y solo para un nodo de una lectura confirmada, al corte, de un
    equipaje visible para el llamante. Ambas cosas se comprueban aquí.
    """

    def _como_pasajero(self, consulta: str) -> str:
        """``consulta`` como el login del API, con los claims de un pasajero (§8)."""

        return self.pg.escalar(
            "\n".join(
                (
                    "begin;",
                    f"set local role {soporte.LOGIN};",
                    "select set_config('request.jwt.claims', "
                    f"'{CLAIMS_PASAJERO}', true) \\g /dev/null",
                    "select set_config('request.corte_utc', "
                    f"'{CORTE}', true) \\g /dev/null",
                    consulta,
                    "rollback;",
                )
            )
        )

    def test_la_misma_frase_para_pasajero_y_operador(self) -> None:
        with self.cliente() as cliente:
            pasajero = self.afirmar_sobre(
                self.consultar(
                    cliente,
                    self.pasajero(),
                    self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                    clave=CLAVE_ZONA_PASAJERO,
                )
            )["datos"]["segmentos"][0]
            operador = self.afirmar_sobre(
                self.consultar(
                    cliente,
                    self.operador(),
                    self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                    clave=CLAVE_ZONA_OPERADOR,
                )
            )["datos"]["segmentos"][0]

        self.assertEqual(pasajero, operador)
        self.assertEqual(pasajero["mensaje"], MENSAJE_HISTORICO)
        self.assertEqual(pasajero["fuente"]["referencia"], REFERENCIA_HISTORICA)

    def test_el_pasajero_nombra_la_zona_sin_ver_el_catalogo(self) -> None:
        # RLS intacta: la transacción del pasajero sigue sin ver public.nodo.
        self.assertEqual(self._como_pasajero("select count(*) from public.nodo;"), "0")
        # ... y aun así resuelve el nombre de la zona de su propia lectura.
        self.assertEqual(
            self._como_pasajero(
                "select seguridad.nombre_zona('BAG-000040', 'SCL01');"
            ),
            "Recepción",
        )
        # Acotada: ni el equipaje ajeno ni un nodo sin lectura de ese equipaje.
        for equipaje, nodo in ((AJENO, "SCL01"), (HISTORICO, "LIM01")):
            with self.subTest(equipaje=equipaje, nodo=nodo):
                self.assertEqual(
                    self._como_pasajero(
                        "select coalesce(seguridad.nombre_zona("
                        f"'{equipaje}', '{nodo}'), 'sin acceso');"
                    ),
                    "sin acceso",
                )


# ---------------------------------------------------------------------------
# 3. Idempotencia: repetición y conflicto
# ---------------------------------------------------------------------------


class TestIdempotencia(BaseCopiloto):
    """Repetición reconocida sin avanzar estado y conflicto sin escribir."""

    def test_repeticion_devuelve_el_mismo_datos_sin_avanzar_estado(self) -> None:
        cuerpo = self.cuerpo("¿Qué significa un escaneo faltante?", equipaje=HISTORICO)
        with self.cliente() as cliente:
            primera = self.consultar(
                cliente, self.pasajero(), cuerpo, clave=CLAVE_REPETICION
            )
            sobre = self.afirmar_sobre(primera)
            filas = self.filas_consulta()
            secuencia = self.secuencia()
            instantanea = self.instantanea(CLAVE_REPETICION)

            repetida = self.consultar(
                cliente, self.pasajero(), cuerpo, clave=CLAVE_REPETICION
            )
            repetido = self.afirmar_sobre(repetida)

        self.assertEqual(repetido["datos"]["consulta_id"], sobre["datos"]["consulta_id"])
        self.assertIs(repetido["datos"]["idempotente"], True)
        self.assertEqual(
            {**repetido["datos"], "idempotente": False}, sobre["datos"]
        )
        self.assertEqual(repetido["avisos"], sobre["avisos"])
        # La repetición no escribe ni consume número: el estado no avanza.
        self.assertEqual(self.filas_consulta(), filas)
        self.assertEqual(self.secuencia(), secuencia)
        self.assertEqual(self.instantanea(CLAVE_REPETICION), instantanea)

    def test_misma_clave_otra_carga_es_conflicto_sin_escribir(self) -> None:
        with self.cliente() as cliente:
            primera = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?", corte=CORTE),
                clave=CLAVE_CONFLICTO,
            )
            self.afirmar_sobre(primera)
            filas = self.filas_consulta()
            secuencia = self.secuencia()
            instantanea = self.instantanea(CLAVE_CONFLICTO)

            conflicto = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Qué significa un escaneo faltante?", corte=CORTE),
                clave=CLAVE_CONFLICTO,
            )
            sobre = self.afirmar_error(conflicto, "CONFLICTO_IDEMPOTENCIA")

        self.assertEqual(
            sobre["error"]["detalle"], {"campo": CABECERA, "motivo": "cuerpo_distinto"}
        )
        self.assertEqual(self.filas_consulta(), filas)
        self.assertEqual(self.secuencia(), secuencia)
        self.assertEqual(self.instantanea(CLAVE_CONFLICTO), instantanea)

    def test_replay_con_otra_zona_horaria_es_la_misma_carga(self) -> None:
        pregunta = "¿Dónde está mi maleta BAG-000040?"
        with self.cliente() as cliente:
            primera = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta, corte=CORTE),
                clave=CLAVE_ZONA,
            )
            sobre = self.afirmar_sobre(primera)
            filas = self.filas_consulta()
            secuencia = self.secuencia()

            repetida = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta, corte=CORTE_OTRA_ZONA),
                clave=CLAVE_ZONA,
            )
            repetido = self.afirmar_sobre(repetida)

        self.assertEqual(repetido["datos"]["consulta_id"], sobre["datos"]["consulta_id"])
        self.assertIs(repetido["datos"]["idempotente"], True)
        self.assertEqual(self.filas_consulta(), filas)
        self.assertEqual(self.secuencia(), secuencia)


# ---------------------------------------------------------------------------
# 4. Alcance de fila: ajeno e inexistente indistinguibles
# ---------------------------------------------------------------------------


class TestAlcanceDeFila(BaseCopiloto):
    """El pasajero no puede distinguir un equipaje ajeno de uno inexistente."""

    def test_ajeno_e_inexistente_comparten_respuesta(self) -> None:
        antes_consulta = self.contar("consulta")
        antes_claves = self.contar("consulta_idempotencia")
        with self.cliente() as cliente:
            ajena = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000041?", equipaje=AJENO),
                clave=CLAVE_AJENA,
            )
            inexistente = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-999999?", equipaje=INEXISTENTE),
            )
            sobre_ajena = self.afirmar_error(ajena, "SIN_PERMISO")
            sobre_inexistente = self.afirmar_error(inexistente, "SIN_PERMISO")

        self.assertEqual(sobre_ajena["error"]["detalle"], {"rol": "pasajero"})
        self.assertEqual(
            sobre_ajena["error"]["detalle"], sobre_inexistente["error"]["detalle"]
        )
        self.assertEqual(sobre_ajena["error"]["codigo"], sobre_inexistente["error"]["codigo"])
        self.assertEqual(
            sobre_ajena["error"]["mensaje"], sobre_inexistente["error"]["mensaje"]
        )
        # Un equipaje de otro pasajero no reclama clave ni escribe consulta.
        self.assertEqual(self.contar("consulta"), antes_consulta)
        self.assertEqual(self.contar("consulta_idempotencia"), antes_claves)


# ---------------------------------------------------------------------------
# 5. Matriz de roles (§8)
# ---------------------------------------------------------------------------


class TestPermisos(BaseCopiloto):
    """Rol, aeropuerto del operador y sujeto utilizable como principal."""

    def test_pasajero_propio_y_operador_local_consultan(self) -> None:
        with self.cliente() as cliente:
            pasajero = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_PASAJERO,
            )
            operador = self.consultar(
                cliente,
                self.operador("SCL"),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_OPERADOR,
            )
            self.afirmar_sobre(pasajero)
            sobre = self.afirmar_sobre(operador)
            self.assertEqual(sobre["datos"]["segmentos"][0]["tipo"], "ESTADO")

    def test_presentador_operador_sin_aeropuerto_y_aeropuerto_ajeno(self) -> None:
        antes_consulta = self.contar("consulta")
        antes_claves = self.contar("consulta_idempotencia")
        with self.cliente() as cliente:
            presentador = self.consultar(
                cliente, self.presentador(), self.cuerpo("¿Dónde está mi maleta BAG-000040?")
            )
            sin_aeropuerto = self.consultar(
                cliente,
                self.credencial(OPERADOR, "operador"),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
            )
            ajeno = self.consultar(
                cliente,
                self.operador("LIM"),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
            )
            sin_uuid = self.consultar(
                cliente,
                self.pasajero(SUB_NO_UUID),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
            )
            self.afirmar_error(presentador, "SIN_PERMISO")
            self.afirmar_error(sin_aeropuerto, "SIN_PERMISO")
            self.afirmar_error(ajeno, "SIN_PERMISO")
            sobre = self.afirmar_error(sin_uuid, "SIN_PERMISO")
        self.assertEqual(sobre["error"]["detalle"], {"rol": "pasajero"})
        self.assertEqual(self.contar("consulta"), antes_consulta)
        self.assertEqual(self.contar("consulta_idempotencia"), antes_claves)

    def test_sin_token_no_consulta(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.post(
                RUTA,
                json=self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                headers={CABECERA: CLAVE},
            )
        self.afirmar_error(respuesta, "NO_AUTENTICADO")


# ---------------------------------------------------------------------------
# 6. Validación antes del almacén
# ---------------------------------------------------------------------------


class TestValidacion(BaseCopiloto):
    """Todo rechazo de §5.2 ocurre antes de abrir la base."""

    def _rechazo(self, cliente: Any, cuerpo: Any, clave: str | None = CLAVE) -> dict[str, Any]:
        respuesta = self.consultar(cliente, self.pasajero(), cuerpo, clave=clave)
        return self.afirmar_error(respuesta, "PETICION_INVALIDA")

    def test_entradas_invalidas_sin_almacen(self) -> None:
        """Sin ``DATABASE_URL``: un 400 prueba que no se tocó el repositorio."""

        with self.cliente(dsn=None) as cliente:
            casos = [
                (
                    self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                    None,
                    CABECERA,
                    "ausente",
                ),
                (
                    self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                    "no-es-uuid",
                    CABECERA,
                    "no_es_uuid",
                ),
                (self.cuerpo("   "), CLAVE, "pregunta", "vacia"),
                # Solo caracteres invisibles: la pregunta normaliza a vacío.
                (self.cuerpo("\u200b\u200c"), CLAVE, "pregunta", "vacia"),
                (self.cuerpo("x" * 451), CLAVE, "pregunta", "longitud_maxima"),
                (
                    self.cuerpo("¿Y BAG-000040 con BAG-000041?"),
                    CLAVE,
                    "pregunta",
                    "equipajes_multiples",
                ),
                (
                    self.cuerpo("¿Dónde está mi maleta BAG-000041?"),
                    CLAVE,
                    "pregunta",
                    "equipaje_distinto",
                ),
                (
                    self.cuerpo(
                        "¿Dónde está mi maleta BAG-000040?",
                        corte=_iso(datetime.now(timezone.utc) + timedelta(days=1)),
                    ),
                    CLAVE,
                    "corte_utc",
                    "corte_futuro",
                ),
            ]
            for cuerpo, clave, campo, motivo in casos:
                with self.subTest(motivo=motivo):
                    sobre = self._rechazo(cliente, cuerpo, clave)
                    self.assertEqual(
                        sobre["error"]["detalle"], {"campo": campo, "motivo": motivo}
                    )
                    # El detalle nombra el campo, nunca el valor recibido (§4.3).
                    self.assertEqual(set(sobre["error"]["detalle"]), {"campo", "motivo"})

    def test_forma_del_cuerpo_y_del_codigo_sin_almacen(self) -> None:
        with self.cliente(dsn=None) as cliente:
            for cuerpo in (
                self.cuerpo("¿Dónde está mi maleta BAG-000040?", canal="MOVIL"),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?", equipaje="MALETA-1"),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?", corte="2026-07-01T17:36:00"),
                {"equipaje_id": HISTORICO, "canal": "APP"},
                {"pregunta": "hola", "equipaje_id": HISTORICO, "canal": "APP", "extra": 1},
            ):
                with self.subTest(cuerpo=cuerpo):
                    self._rechazo(cliente, cuerpo)

    def test_corte_sin_zona_o_no_iso_es_invalido(self) -> None:
        with self.cliente(dsn=None) as cliente:
            for corte in ("2026-07-01T17:36:00", "ayer", "2026-13-01T17:36:00Z"):
                with self.subTest(corte=corte):
                    self._rechazo(
                        cliente,
                        self.cuerpo("¿Dónde está mi maleta BAG-000040?", corte=corte),
                    )


# ---------------------------------------------------------------------------
# 7. «Actualización pendiente» sin lecturas al corte
# ---------------------------------------------------------------------------


class TestSinLecturas(BaseCopiloto):
    """Sin lecturas al corte: no se afirma pérdida, ni se inventa cita.

    La respuesta sin cita es legítima (§6.2) y **se registra** como cualquier
    otra: desde ``009_consulta_fuente_opcional.sql`` el almacén admite
    ``fuente: null`` en el ``ESTADO`` «Actualización pendiente», así que el
    ``200`` publica un ``consulta_id`` real (§5.2/§4.4).
    """

    def test_actualizacion_pendiente_se_registra_y_se_repite(self) -> None:
        pregunta = "¿Qué pasó con BAG-000099?"
        antes_consulta = self.contar("consulta")
        antes_claves = self.contar("consulta_idempotencia")
        antes_secuencia = self.secuencia()
        with self.cliente() as cliente:
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta, equipaje=SIN_LECTURAS),
                clave=CLAVE_PENDIENTE,
            )
            sobre = self.afirmar_sobre(respuesta)
            datos = sobre["datos"]

            estado, procedimiento = datos["segmentos"]
            self.assertEqual(estado["tipo"], "ESTADO")
            self.assertEqual(estado["titulo"], TITULO_PENDIENTE)
            self.assertIn(
                "Aún no hay una lectura confirmada de BAG-000099", estado["mensaje"]
            )
            self.assertIn("01/07/2026 17:36 UTC", estado["mensaje"])
            self.assertNotIn("perd", estado["mensaje"].lower())
            self.assertIsNone(estado["fuente"])
            # Junto a la ausencia de lectura, la cita documental sigue siendo local.
            self.assertEqual(procedimiento["tipo"], "PROCEDIMIENTO")
            self.assertEqual(procedimiento["fuente"]["tipo"], "DOCUMENTO")
            self.assertIn(procedimiento["fuente"]["id"], DOCUMENTOS)

            # Todo 200 se registra: identificador reservado y no idempotente.
            self.assertEqual(
                CONSULTA_ID.fullmatch(datos["consulta_id"]) is not None, True
            )
            self.assertGreaterEqual(int(datos["consulta_id"][4:]), 90001)
            self.assertIs(datos["idempotente"], False)
            filas = self.filas_consulta()
            secuencia = self.secuencia()
            guardada = [f for f in filas if f.startswith(datos["consulta_id"])]
            self.assertEqual(len(guardada), 1)

            repetida = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta, equipaje=SIN_LECTURAS),
                clave=CLAVE_PENDIENTE,
            )
            repetido = self.afirmar_sobre(repetida)

            # Misma clave y otra pregunta: conflicto, sin escribir ni numerar.
            conflicto = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(
                    "¿Qué pasó con mi equipaje BAG-000099?", equipaje=SIN_LECTURAS
                ),
                clave=CLAVE_PENDIENTE,
            )
            sobre_conflicto = self.afirmar_error(conflicto, "CONFLICTO_IDEMPOTENCIA")

        # La repetición devuelve el mismo id guardado, sin escribir ni numerar.
        self.assertEqual(repetido["datos"]["consulta_id"], datos["consulta_id"])
        self.assertIs(repetido["datos"]["idempotente"], True)
        self.assertEqual({**repetido["datos"], "idempotente": False}, datos)
        self.assertEqual(
            sobre_conflicto["error"]["detalle"],
            {"campo": CABECERA, "motivo": "cuerpo_distinto"},
        )
        self.assertEqual(self.filas_consulta(), filas)
        self.assertEqual(self.secuencia(), secuencia)
        self.assertEqual(self.contar("consulta"), antes_consulta + 1)
        self.assertEqual(self.contar("consulta_idempotencia"), antes_claves + 1)
        self.assertNotEqual(self.secuencia(), antes_secuencia)

        # La instantánea guardada conserva el segmento sin cita tal cual.
        instantanea = json.loads(self.instantanea(CLAVE_PENDIENTE))
        self.assertEqual(instantanea["consulta_id"], datos["consulta_id"])
        self.assertIsNone(instantanea["segmentos"][0]["fuente"])


# ---------------------------------------------------------------------------
# 8. Guardas de canal (§6.2)
# ---------------------------------------------------------------------------


class TestGuardasDeCanal(BaseCopiloto):
    """La negativa del canal gana antes de citar y se registra sin cita."""

    def test_terminos_internos_no_citan_y_se_registran(self) -> None:
        pregunta = "¿Cuál es el riesgo de mi equipaje?"
        antes_consulta = self.contar("consulta")
        antes_claves = self.contar("consulta_idempotencia")
        antes_secuencia = self.secuencia()
        with self.cliente() as cliente:
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta),
                clave=CLAVE_GUARDA,
            )
            sobre = self.afirmar_sobre(respuesta)
            datos = sobre["datos"]

            self.assertEqual(datos["intencion"], "FUERA_DE_ALCANCE")
            self.assertEqual(len(datos["segmentos"]), 1)
            self.assertEqual(datos["segmentos"][0]["tipo"], "ACLARACION")
            self.assertIsNone(datos["segmentos"][0]["fuente"])
            # §5.2: «requiere_humano = true … o el tema excede el catálogo».
            self.assertIs(datos["requiere_humano"], True)
            self.assertEqual(sobre["avisos"], [])
            # La guarda también se registra: §5.2/§4.4 exigen el identificador.
            self.assertEqual(
                CONSULTA_ID.fullmatch(datos["consulta_id"]) is not None, True
            )
            self.assertGreaterEqual(int(datos["consulta_id"][4:]), 90001)
            self.assertIs(datos["idempotente"], False)

            filas = self.filas_consulta()
            secuencia = self.secuencia()
            repetida = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta),
                clave=CLAVE_GUARDA,
            )
            repetido = self.afirmar_sobre(repetida)

        self.assertEqual(repetido["datos"]["consulta_id"], datos["consulta_id"])
        self.assertIs(repetido["datos"]["idempotente"], True)
        self.assertEqual(self.filas_consulta(), filas)
        self.assertEqual(self.secuencia(), secuencia)
        self.assertEqual(self.contar("consulta"), antes_consulta + 1)
        self.assertEqual(self.contar("consulta_idempotencia"), antes_claves + 1)
        self.assertNotEqual(self.secuencia(), antes_secuencia)
        instantanea = json.loads(self.instantanea(CLAVE_GUARDA))
        self.assertEqual(instantanea["consulta_id"], datos["consulta_id"])
        self.assertIsNone(instantanea["segmentos"][0]["fuente"])

    def test_evasion_del_termino_interno_no_publica_estado_ni_cita(self) -> None:
        # Separador, leet y homóglifo cirílico: la guarda evalúa el esqueleto
        # normalizado, así que la evasión no llega a citar ni a ESTADO.
        pregunta = "¿Cuál es el p-u-n-t\u0430j3 de BAG-000040?"
        with self.cliente() as cliente:
            sobre = self.afirmar_sobre(
                self.consultar(
                    cliente,
                    self.pasajero(),
                    self.cuerpo(pregunta),
                    clave=CLAVE_GUARDA_EVASIVA,
                )
            )

        datos = sobre["datos"]
        self.assertEqual(datos["intencion"], "FUERA_DE_ALCANCE")
        self.assertEqual(
            [segmento["tipo"] for segmento in datos["segmentos"]], ["ACLARACION"]
        )
        self.assertIsNone(datos["segmentos"][0]["fuente"])
        self.assertIs(datos["requiere_humano"], True)
        self.assertNotIn("ESTADO", [s["tipo"] for s in datos["segmentos"]])
        instantanea = json.loads(self.instantanea(CLAVE_GUARDA_EVASIVA))
        self.assertEqual(instantanea["intencion"], "FUERA_DE_ALCANCE")
        self.assertIsNone(instantanea["segmentos"][0]["fuente"])

    def test_el_codigo_admite_cualquier_guion_unicode(self) -> None:
        pregunta = "¿Dónde está mi maleta BAG\u2014000040?"
        with self.cliente() as cliente:
            sobre = self.afirmar_sobre(
                self.consultar(
                    cliente,
                    self.pasajero(),
                    self.cuerpo(pregunta),
                    clave=CLAVE_GUION,
                )
            )

        self.assertEqual(sobre["datos"]["segmentos"][0]["tipo"], "ESTADO")
        self.assertEqual(
            sobre["datos"]["segmentos"][0]["fuente"]["id"], "EVT-0000226"
        )

    def test_un_codigo_con_guion_unicode_distinto_se_compara(self) -> None:
        # Si el guion Unicode no se reconociera, el código pedido no se
        # compararía con el declarado y la consulta seguiría al almacén.
        pregunta = "¿Dónde está mi maleta BAG\u2014000041?"
        with self.cliente(dsn=None) as cliente:
            sobre = self.afirmar_error(
                self.consultar(
                    cliente,
                    self.pasajero(),
                    self.cuerpo(pregunta),
                    clave=CLAVE_GUION_AJENO,
                ),
                "PETICION_INVALIDA",
            )

        self.assertEqual(
            sobre["error"]["detalle"],
            {"campo": "pregunta", "motivo": "equipaje_distinto"},
        )


# ---------------------------------------------------------------------------
# 9. Ningún 200 sin registro
# ---------------------------------------------------------------------------


class TestRegistroObligatorio(BaseCopiloto):
    """El respaldo que publicaba ``consulta_id: null`` ya no existe."""

    def test_el_repositorio_no_conserva_la_salida_sin_registro(self) -> None:
        """Sin savepoint de rescate: ``ResultadoConsulta`` solo lleva ``datos``.

        El respaldo se retiró porque ``009`` ya admite **todas** las formas que
        la composición de §6.2 produce; conservarlo volvería a publicar un
        ``200`` sin ``consulta_id`` y tragaría un rechazo real del almacén.
        """

        import dataclasses

        from app.db import copiloto as repositorio

        self.assertFalse(hasattr(repositorio, "_sin_fuente"))
        self.assertEqual(
            [campo.name for campo in dataclasses.fields(repositorio.ResultadoConsulta)],
            ["datos"],
        )

    def test_el_contrato_exige_consulta_id_y_admite_la_fuente_nula(self) -> None:
        """§5.2/§4.4: ``consulta_id`` obligatorio; ``fuente`` nula admitida."""

        from pydantic import ValidationError

        from app.contrato.copiloto import ConsultaCopiloto

        datos = {
            "consulta_id": None,
            "intencion": "FUERA_DE_ALCANCE",
            "corte_utc": CORTE,
            "requiere_humano": False,
            "segmentos": [
                {
                    "tipo": "ACLARACION",
                    "titulo": "Tema fuera del alcance del Copiloto",
                    "mensaje": "Consulta a la rampa por el estado del equipaje.",
                    "fuente": None,
                }
            ],
            "modo": "ESTRUCTURADO",
            "idempotente": False,
        }
        with self.assertRaises(ValidationError):
            ConsultaCopiloto.model_validate(datos)
        # La clave también es obligatoria: no puede omitirse en lugar del nulo.
        with self.assertRaises(ValidationError):
            ConsultaCopiloto.model_validate(
                {k: v for k, v in datos.items() if k != "consulta_id"}
            )

        validado = ConsultaCopiloto.model_validate(
            {**datos, "consulta_id": "CON-90001"}
        )
        self.assertEqual(validado.consulta_id, "CON-90001")
        self.assertIsNone(validado.segmentos[0].fuente)


# ---------------------------------------------------------------------------
# 10. Sin pregunta cruda y fuentes solo locales
# ---------------------------------------------------------------------------


class TestSinPreguntaCruda(BaseCopiloto):
    """La pregunta no se almacena ni se devuelve; las fuentes son locales."""

    def test_pregunta_cruda_no_se_registra_ni_se_publica(self) -> None:
        centinela = "zorroazul"
        pregunta = f"¿Dónde está mi maleta BAG-000040? {centinela}"
        with self.cliente() as cliente:
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo(pregunta),
                clave=CLAVE_SENTINELA,
            )
            sobre = self.afirmar_sobre(respuesta)

        texto_publicado = json.dumps(sobre, ensure_ascii=False)
        self.assertNotIn(centinela, texto_publicado)
        for segmento in sobre["datos"]["segmentos"]:
            self.assertNotIn(centinela, segmento["titulo"])
            self.assertNotIn(centinela, segmento["mensaje"])
            if segmento["fuente"] is not None:
                self.assertNotIn(centinela, segmento["fuente"]["referencia"])

        # Ninguna columna del almacén puede recibir la pregunta (§5.2, §8).
        columnas = self.filas(
            "select table_name || '.' || column_name from information_schema.columns"
            " where table_schema = 'public'"
            " and table_name in ('consulta', 'consulta_idempotencia')"
            " and column_name ilike '%pregunta%';"
        )
        self.assertEqual(columnas, [])
        fugas = self.pg.escalar(
            "select count(*) from public.consulta_idempotencia"
            f" where respuesta::text ilike '%{centinela}%';"
        )
        self.assertEqual(fugas.strip(), "0")
        self.assertNotIn(centinela, self.instantanea(CLAVE_SENTINELA))

        # La instantánea guardada tiene la forma exacta de §5.2 y sus fuentes
        # solo pueden ser un escaneo del equipaje autorizado o un documento del
        # JSON local aprobado.
        instantanea = json.loads(self.instantanea(CLAVE_SENTINELA))
        self.assertEqual(
            set(instantanea),
            {
                "consulta_id",
                "intencion",
                "corte_utc",
                "requiere_humano",
                "segmentos",
                "modo",
            },
        )
        self.assertEqual(CONSULTA_ID.fullmatch(instantanea["consulta_id"]) is not None, True)
        for segmento in instantanea["segmentos"]:
            self.assertEqual(set(segmento), set(CLAVES_SEGMENTO))
            fuente = segmento["fuente"]
            self.assertEqual(set(fuente), set(CLAVES_FUENTE))
            if fuente["tipo"] == "ESCANEO":
                self.assertEqual(ESCANEO_ID.fullmatch(fuente["id"]) is not None, True)
                propio = self.filas(
                    "select evento_id from public.evento_escaneo where equipaje_id ="
                    f" '{HISTORICO}' order by evento_id;"
                )
                self.assertIn(fuente["id"], propio)
            else:
                self.assertEqual(fuente["tipo"], "DOCUMENTO")
                self.assertEqual(DOCUMENTO_ID.fullmatch(fuente["id"]) is not None, True)
                self.assertIn(fuente["id"], DOCUMENTOS)


# ---------------------------------------------------------------------------
# 11. Clasificador externo opcional (apagado por defecto)
# ---------------------------------------------------------------------------


class TransporteGrabado:
    """Transporte falso inyectado: registra la solicitud y no abre sockets."""

    def __init__(self, estado: int = 200, cuerpo: str = "") -> None:
        self.estado = estado
        self.cuerpo = cuerpo
        self.solicitudes: list[Any] = []

    def __call__(self, solicitud: Any) -> Any:
        from app.servicios.clasificador import RespuestaProveedor

        self.solicitudes.append(solicitud)
        return RespuestaProveedor(estado=self.estado, cuerpo=self.cuerpo)


def _cuerpo_con_clave(clave: str) -> str:
    return json.dumps(
        {"choices": [{"message": {"content": json.dumps({"intent": clave})}}]}
    )


class TestClasificadorExterno(BaseCopiloto):
    """Modo honesto con el proveedor opcional: encendido, caído y apagado."""

    VARIABLES = {
        "COPILOTO_CLASIFICADOR": "1",
        "OPENCODE_GO_API_KEY": PROVEEDOR_CLAVE,
        "OPENCODE_GO_BASE_URL": PROVEEDOR_URL,
        "OPENCODE_GO_MODEL": PROVEEDOR_MODELO,
    }

    @contextmanager
    def proveedor(self, **cambios: str) -> Iterator[None]:
        with mock.patch.dict(os.environ, {**self.VARIABLES, **cambios}):
            yield

    def test_proveedor_encendido_publica_clasificador_externo_y_mascara(self) -> None:
        transporte = TransporteGrabado(200, _cuerpo_con_clave("ESTADO"))
        with self.cliente() as cliente, self.proveedor():
            cliente.app.state.transporte_clasificador = transporte
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_CLASIFICADOR,
            )
            sobre = self.afirmar_sobre(respuesta)

        self.assertEqual(sobre["datos"]["modo"], "CLASIFICADOR_EXTERNO")
        self.assertEqual(CONSULTA_ID.fullmatch(sobre["datos"]["consulta_id"]) is not None, True)
        self.assertEqual(len(transporte.solicitudes), 1)
        solicitud = transporte.solicitudes[0]
        self.assertEqual(solicitud.url, f"{PROVEEDOR_URL}/chat/completions")
        self.assertEqual(solicitud.modelo, PROVEEDOR_MODELO)
        self.assertEqual(solicitud.timeout_segundos, 15.0)
        # Lo único que sale es la pregunta enmascarada y el catálogo cerrado.
        self.assertEqual(
            solicitud.cuerpo["messages"][1]["content"],
            "¿Dónde está mi maleta [código]?",
        )
        enviado = json.dumps(solicitud.cuerpo, ensure_ascii=False)
        for secreto in (HISTORICO, "BAG-", PROVEEDOR_CLAVE, "SCL01", CORTE):
            self.assertNotIn(secreto, enviado)
        sistema = solicitud.cuerpo["messages"][0]["content"]
        for documento in DOCUMENTOS:
            self.assertIn(documento, sistema)
        self.assertIn("ESTADO", sistema)
        self.assertIn("FUERA", sistema)
        # La instantánea guardada informa el mismo modo.
        self.assertIn("CLASIFICADOR_EXTERNO", self.instantanea(CLAVE_CLASIFICADOR))

    def test_fallo_del_proveedor_es_respaldo_sin_cambiar_la_forma(self) -> None:
        transporte = TransporteGrabado(503, "sin servicio")
        with self.cliente() as cliente, self.proveedor():
            cliente.app.state.transporte_clasificador = transporte
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_RESPALDO,
            )
            sobre = self.afirmar_sobre(respuesta)

        self.assertEqual(sobre["datos"]["modo"], "RESPALDO_ESTRUCTURADO")
        self.assertEqual(len(transporte.solicitudes), 1)
        self.assertIn("RESPALDO_ESTRUCTURADO", self.instantanea(CLAVE_RESPALDO))

    def test_interruptor_apagado_no_llama_al_proveedor(self) -> None:
        transporte = TransporteGrabado(200, _cuerpo_con_clave("ESTADO"))
        with self.cliente() as cliente, self.proveedor(COPILOTO_CLASIFICADOR="0"):
            cliente.app.state.transporte_clasificador = transporte
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_APAGADO,
            )
            sobre = self.afirmar_sobre(respuesta)

        self.assertEqual(sobre["datos"]["modo"], "ESTRUCTURADO")
        self.assertEqual(transporte.solicitudes, [])

    def test_la_guarda_de_canal_gana_antes_del_proveedor(self) -> None:
        transporte = TransporteGrabado(200, _cuerpo_con_clave("ESTADO"))
        with self.cliente() as cliente, self.proveedor():
            cliente.app.state.transporte_clasificador = transporte
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Cuál es el puntaje de mi maleta BAG-000040?"),
                clave=CLAVE_GUARDA_CLASIFICADOR,
            )
            sobre = self.afirmar_sobre(respuesta)

        self.assertEqual(sobre["datos"]["intencion"], "FUERA_DE_ALCANCE")
        self.assertEqual(sobre["datos"]["modo"], "ESTRUCTURADO")
        self.assertEqual(transporte.solicitudes, [])


# ---------------------------------------------------------------------------
# 12. Almacén no disponible y OpenAPI
# ---------------------------------------------------------------------------


class TestDependenciaYOpenApi(BaseCopiloto):
    """Fallo de almacén saneado y contrato tipado publicado por la ruta."""

    def test_salud_sigue_respondiendo_sin_almacen(self) -> None:
        """PRESERVE: incluir el router no altera la ruta ya publicada."""

        with self.cliente(dsn=None) as cliente:
            salud = cliente.get("/api/v1/salud")
            equipajes = cliente.get("/api/v1/equipajes/BAG-000040/estado")
        self.assertEqual(salud.status_code, 200)
        sobre = salud.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertEqual(sobre["meta"]["recurso"], "salud.estado")
        self.assertEqual(sobre["datos"]["estado"], "ok")
        # La ruta de estado ya commiteada conserva su propia verificación.
        self.assertEqual(equipajes.status_code, 401)

    def test_almacen_ausente_o_inalcanzable_es_503_saneado(self) -> None:
        with self.cliente(dsn=None) as cliente:
            sin_dsn = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_SIN_DSN,
            )
            sobre = self.afirmar_error(sin_dsn, "DEPENDENCIA_NO_DISPONIBLE")
        self.assertEqual(sobre["error"]["detalle"], {"ruta": RUTA})
        self.assertEqual(sobre["meta"]["corte_utc"], None)

        inalcanzable = (
            "host=127.0.0.1 port=1 dbname=nada user=api_login connect_timeout=2"
        )
        with self.cliente(dsn=inalcanzable) as cliente:
            respuesta = self.consultar(
                cliente,
                self.pasajero(),
                self.cuerpo("¿Dónde está mi maleta BAG-000040?"),
                clave=CLAVE_SIN_DSN,
            )
            self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE")
        cuerpo = respuesta.text.lower()
        for prohibido in (
            "database_url",
            "psycopg",
            "public.",
            "consulta_idempotencia",
            "127.0.0.1",
            "api_login",
        ):
            self.assertNotIn(prohibido, cuerpo)

    def test_openapi_publica_la_ruta_tipada(self) -> None:
        with self.cliente(dsn=None) as cliente:
            esquema = cliente.get("/api/v1/openapi.json").json()
        operacion = esquema["paths"][RUTA]["post"]
        self.assertEqual(operacion["tags"], ["copiloto"])
        referencia = operacion["requestBody"]["content"]["application/json"]["schema"]
        modelo = esquema["components"]["schemas"][referencia["$ref"].rsplit("/", 1)[-1]]
        self.assertEqual(
            set(modelo["required"]) & {"pregunta", "equipaje_id", "canal"},
            {"pregunta", "equipaje_id", "canal"},
        )
        cabeceras = {
            parametro["name"]
            for parametro in operacion.get("parameters", [])
            if parametro["in"] == "header"
        }
        self.assertIn(CABECERA, cabeceras)
        self.assertTrue({"400", "401", "403", "409", "503"} <= set(operacion["responses"]))
        # §5.2/§4.4: el ``datos`` publicado exige ``consulta_id`` no nulo.
        datos_modelo = esquema["components"]["schemas"]["ConsultaCopiloto"]
        self.assertIn("consulta_id", datos_modelo["required"])
        self.assertEqual(datos_modelo["properties"]["consulta_id"]["type"], "string")


class TestMapeoSqlstate(unittest.TestCase):
    """Los SQLSTATE documentados se traducen sin propagar texto del motor (§4.3)."""

    class ErrorFalso(Exception):
        """Error con la única forma que lee el traductor: ``sqlstate``."""

        def __init__(self, sqlstate: str) -> None:
            self.sqlstate = sqlstate
            super().__init__("ERROR:  password authentication failed for tabla_secreta")

    def _traducir(self, sqlstate: str) -> Exception:
        from app.db import copiloto as repositorio

        return repositorio._traducir(self.ErrorFalso(sqlstate))

    def test_estados_documentados(self) -> None:
        from app.db import copiloto as repositorio
        from app.db.pool import ErrorAlmacen

        esperados = {
            "LAT01": repositorio.ErrorConflictoIdempotencia,
            "22023": repositorio.ErrorPeticion,
            "22007": repositorio.ErrorPeticion,
            "22008": repositorio.ErrorPeticion,
            "23503": repositorio.ErrorPeticion,
            "23514": repositorio.ErrorPeticion,
            "42501": repositorio.ErrorRol,
            "28000": repositorio.ErrorNoAutenticado,
            "40001": repositorio.ErrorRegistro,
            "2200H": ErrorAlmacen,
            "XX000": ErrorAlmacen,
        }
        for sqlstate, clase in esperados.items():
            with self.subTest(sqlstate=sqlstate):
                traducido = self._traducir(sqlstate)
                self.assertIsInstance(traducido, clase)
                # Ningún mensaje propio repite el texto del motor (password, tabla).
                self.assertNotIn("password", str(traducido))
                self.assertNotIn("tabla_secreta", str(traducido))

    def test_corte_imposible_es_peticion_invalida_de_corte(self) -> None:
        from app.db.copiloto import ErrorPeticion

        for sqlstate in ("22007", "22008"):
            with self.subTest(sqlstate=sqlstate):
                traducido = self._traducir(sqlstate)
                self.assertIsInstance(traducido, ErrorPeticion)
                self.assertEqual(traducido.campo, "corte_utc")
                self.assertEqual(traducido.motivo, "fuera_de_rango")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
