#!/usr/bin/env python3
"""Pruebas del clasificador de intención opcional del Copiloto (T22 · §6.2 puntos 1–3).

Cubren la unidad que ``AGENT.md`` §6.2 permite: un proveedor externo compatible
con OpenAI —por defecto DeepSeek, con la forma de ``deepseek_intencion`` del
cuaderno sin credenciales ``notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb``
(celda 7)— que solo **elige una clave** del catálogo cerrado (``DOC-00N``,
``ESTADO``, ``FUERA``) y que nunca redacta el cuerpo de la respuesta. Todo se
ejerce con un **transporte falso inyectado**: no hay sockets, ni red, ni
credenciales reales, ni base de datos.

Reglas que fija esta suite:

- **Interruptor tri-estado.** ``COPILOTO_CLASIFICADOR`` explícito y afirmativo
  (``1``, ``true``, ``si``/``sí``, ``on``, ``yes``) enciende; explícito y no
  afirmativo (``0``, ``false``, ``no``, ``off``, cualquier otra cosa) apaga
  —falla cerrado—; ausente o vacío deja decidir a la clave, como en el cuaderno:
  con ``OPENCODE_GO_API_KEY`` el proveedor se enciende, sin ella el modo es
  ``ESTRUCTURADO`` —exactamente el de hoy— y **no se llama al transporte**.
- **Petición exacta del proveedor.** Endpoint ``https://api.deepseek.com``
  más ``/chat/completions`` (o la URL base que publique
  ``OPENCODE_GO_BASE_URL``), modelo de ``OPENCODE_GO_MODEL`` con
  ``deepseek-flash`` documentado, payload con ``thinking`` deshabilitado,
  ``max_tokens`` 48, ``temperature`` 0 y ``response_format`` ``json_object``, y
  cabeceras ``Authorization: Bearer``, ``Content-Type: application/json`` y
  ``User-Agent: latam-equipaje-colab/1.0``.
- **Enmascarado antes de salir.** Lo único que deja el proceso es la pregunta ya
  validada, con todos los códigos ``BAG-``/``ALT-``/``VUE-``/``CON-``
  sustituidos por ``[código]`` y los correos y teléfonos por ``[dato]``,
  recortada a 350 caracteres, más el catálogo cerrado de intenciones. Nunca el
  estado del equipaje, el corte, la identidad del llamador ni la clave.
- **Solo una clave del catálogo.** El contenido de ``choices[0].message.content``
  se parsea como JSON y se acepta solo su ``intent`` si está en el catálogo.
  Texto libre, JSON inválido, una clave fuera del catálogo, un cuerpo que no es
  un chat completion, un estado no ``2xx``, un timeout o un fallo de transporte
  producen ``RESPALDO_ESTRUCTURADO`` y se sigue con la recuperación TF-IDF
  local: la ruta nunca falla por el proveedor y el fallo **no se cachea**.
- **URL base validada una sola vez.** Debe ser ``https``, con host, sin
  credenciales en la URL, sin consulta y sin fragmento; un valor inválido
  produce un error de configuración **saneado** (sin eco del valor) y **jamás**
  una petición.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/copiloto -v
"""

from __future__ import annotations

import json
import sys
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
BASE_CONOCIMIENTO = RAIZ_REPO / "datasets" / "agentes" / "base_conocimiento.json"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios.clasificador import (  # noqa: E402  (import tras fijar sys.path)
    AGENTE,
    CLASIFICACION_ESTADO,
    CLASIFICACION_FUERA,
    LIMITE_ENVIO,
    MODELO_POR_DEFECTO,
    MOTIVO_RESPUESTA_INVALIDA,
    MOTIVO_TEXTO_LIBRE,
    REEMPLAZO_CODIGO,
    REEMPLAZO_CORREO,
    REEMPLAZO_TELEFONO,
    TIMEOUT_POR_DEFECTO,
    URL_BASE_POR_DEFECTO,
    VARIABLE_BASE_URL,
    VARIABLE_CLAVE,
    VARIABLE_INTERRUPTOR,
    VARIABLE_MODELO,
    VARIABLE_TIMEOUT,
    ErrorConfiguracionClasificador,
    RespuestaProveedor,
    SolicitudProveedor,
    clasificar,
    leer_configuracion,
    pregunta_enmascarada,
    transporte_http,
)
from app.servicios.copiloto import (  # noqa: E402
    MODO_CLASIFICADOR_EXTERNO,
    MODO_ESTRUCTURADO,
    MODO_RESPALDO_ESTRUCTURADO,
)
from app.servicios.documentos import cargar_base_conocimiento_archivo  # noqa: E402

#: Clave de mentira: nunca hay credenciales reales en el repositorio ni aquí.
CLAVE_FALSA = "clave-de-prueba-sin-valor"
#: URL base de mentira: no se resuelve porque el transporte siempre es falso.
URL_FALSA = "https://proveedor.invalid/v1"
#: Modelo de mentira del proveedor.
MODELO_FALSO = "modelo-de-prueba"
#: Endpoint que el módulo compone a partir de la URL base.
URL_CHAT = f"{URL_FALSA}/chat/completions"
#: Endpoint por defecto (DeepSeek, forma del cuaderno).
URL_DEFECTO = "https://api.deepseek.com/chat/completions"
#: Endpoint del proveedor alterno documentado (OpenCode Go).
URL_OPENCODE = "https://opencode.ai/zen/go/v1"

#: Código de equipaje de demostración del escenario (§2).
HISTORICO = "BAG-000040"
#: Pregunta de demostración que la suite reutiliza.
PREGUNTA = f"¿Dónde está mi maleta {HISTORICO}?"


def entorno_encendido(**cambios: str | None) -> dict[str, str]:
    """Entorno completo con el interruptor forzado; ``None`` quita una variable."""

    valores: dict[str, str | None] = {
        VARIABLE_INTERRUPTOR: "1",
        VARIABLE_CLAVE: CLAVE_FALSA,
        VARIABLE_BASE_URL: URL_FALSA,
        VARIABLE_MODELO: MODELO_FALSO,
        VARIABLE_TIMEOUT: "15",
    }
    valores.update(cambios)
    return {nombre: valor for nombre, valor in valores.items() if valor is not None}


def entorno_automatico(**cambios: str | None) -> dict[str, str]:
    """Entorno **sin** interruptor: solo la clave, que es la que decide.

    ``None`` quita una variable. Sin ``OPENCODE_GO_MODEL`` ni
    ``OPENCODE_GO_BASE_URL`` el módulo aplica el modelo documentado y el
    endpoint de DeepSeek.
    """

    valores: dict[str, str | None] = {
        VARIABLE_CLAVE: CLAVE_FALSA,
        VARIABLE_TIMEOUT: "15",
    }
    valores.update(cambios)
    return {nombre: valor for nombre, valor in valores.items() if valor is not None}


def respuesta_con_texto(contenido: str) -> RespuestaProveedor:
    """Respuesta ``2xx`` con la forma real de un chat completion de OpenAI."""

    return RespuestaProveedor(
        estado=200,
        cuerpo=json.dumps(
            {"choices": [{"message": {"role": "assistant", "content": contenido}}]}
        ),
    )


def respuesta_con_clave(clave: str) -> RespuestaProveedor:
    """Chat completion cuyo contenido es el objeto JSON con la clave elegida."""

    return respuesta_con_texto(json.dumps({"intent": clave}))


class TransporteFalso:
    """Transporte inyectado: registra la solicitud y no abre ningún socket."""

    def __init__(
        self,
        respuesta: object | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self.respuesta = respuesta
        self.error = error
        self.solicitudes: list[object] = []

    def __call__(self, solicitud: object) -> object:
        self.solicitudes.append(solicitud)
        if self.error is not None:
            raise self.error
        return self.respuesta

    @property
    def llamadas(self) -> int:
        return len(self.solicitudes)

    @property
    def unica(self) -> object:
        if len(self.solicitudes) != 1:
            raise AssertionError(
                f"se esperaba exactamente una solicitud al proveedor; hubo "
                f"{len(self.solicitudes)}"
            )
        return self.solicitudes[0]


class BaseClasificador(unittest.TestCase):
    """Base documental real (solo lectura) y utilidades comunes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.base = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)
        cls.documentos = sorted(cls.base.documentos)

    def clasificar(self, pregunta: str, entorno: dict[str, str], transporte: object):
        return clasificar(
            pregunta, self.base, entorno=entorno, transporte=transporte  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------
# 1. Interruptor tri-estado y apagado por defecto
# ---------------------------------------------------------------------------


class TestResolucionTresEstados(BaseClasificador):
    """Explícito manda; sin interruptor la presencia de la clave decide."""

    def test_sin_variables_queda_estructurado_y_no_se_llama_al_transporte(self) -> None:
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        resultado = self.clasificar(PREGUNTA, {}, transporte)
        self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
        self.assertIsNone(resultado.clave)
        self.assertEqual(transporte.llamadas, 0)
        self.assertIsNone(leer_configuracion({}))

    def test_sin_interruptor_la_clave_enciende_el_proveedor(self) -> None:
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        resultado = self.clasificar(PREGUNTA, entorno_automatico(), transporte)

        self.assertEqual(resultado.modo, MODO_CLASIFICADOR_EXTERNO)
        self.assertEqual(resultado.clave, CLASIFICACION_ESTADO)
        self.assertEqual(transporte.llamadas, 1)
        self.assertEqual(transporte.unica.url, URL_DEFECTO)  # type: ignore[attr-defined]
        self.assertEqual(
            transporte.unica.modelo, MODELO_POR_DEFECTO  # type: ignore[attr-defined]
        )

    def test_sin_interruptor_y_sin_clave_no_se_enciende(self) -> None:
        entorno = entorno_automatico(**{VARIABLE_CLAVE: None})
        self.assertIsNone(leer_configuracion(entorno))
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        resultado = self.clasificar(PREGUNTA, entorno, transporte)
        self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
        self.assertIsNone(resultado.clave)
        self.assertEqual(transporte.llamadas, 0)

    def test_la_clave_vacia_cuenta_como_ausente(self) -> None:
        entorno = entorno_automatico(**{VARIABLE_CLAVE: "   "})
        self.assertIsNone(leer_configuracion(entorno))
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        self.assertEqual(
            self.clasificar(PREGUNTA, entorno, transporte).modo, MODO_ESTRUCTURADO
        )
        self.assertEqual(transporte.llamadas, 0)

    def test_el_modelo_documentado_es_el_valor_por_defecto(self) -> None:
        self.assertEqual(MODELO_POR_DEFECTO, "deepseek-flash")
        configuracion = leer_configuracion(entorno_automatico())
        self.assertEqual(configuracion.modelo, MODELO_POR_DEFECTO)  # type: ignore[union-attr]
        # La variable sigue mandando cuando existe.
        self.assertEqual(
            leer_configuracion(
                entorno_automatico(**{VARIABLE_MODELO: "deepseek-4.1-flash"})
            ).modelo,  # type: ignore[union-attr]
            "deepseek-4.1-flash",
        )

    def test_la_url_por_defecto_es_el_endpoint_compatible_de_deepseek(self) -> None:
        self.assertEqual(URL_BASE_POR_DEFECTO, "https://api.deepseek.com")
        self.assertEqual(
            leer_configuracion(entorno_automatico()).url,  # type: ignore[union-attr]
            URL_DEFECTO,
        )
        # Un proveedor alterno compatible con OpenAI se publica en la variable.
        self.assertEqual(
            leer_configuracion(
                entorno_automatico(**{VARIABLE_BASE_URL: URL_OPENCODE})
            ).url,  # type: ignore[union-attr]
            f"{URL_OPENCODE}/chat/completions",
        )

    def test_apagado_explicito_gana_sobre_una_configuracion_completa(self) -> None:
        for apagado in ("0", "no", "false", "off", "quizas"):
            with self.subTest(interruptor=apagado):
                entorno = entorno_encendido(**{VARIABLE_INTERRUPTOR: apagado})
                transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
                resultado = self.clasificar(PREGUNTA, entorno, transporte)
                self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
                self.assertIsNone(resultado.clave)
                self.assertEqual(transporte.llamadas, 0)
                self.assertIsNone(leer_configuracion(entorno))

    def test_encendido_explicito_sigue_exigiendo_la_clave(self) -> None:
        for encendido in ("1", "true", " SI ", "on", "yes"):
            with self.subTest(interruptor=encendido):
                self.assertIsNotNone(
                    leer_configuracion(entorno_encendido(**{VARIABLE_INTERRUPTOR: encendido}))
                )
        for variable in (VARIABLE_CLAVE,):
            with self.subTest(falta=variable):
                entorno = entorno_encendido(**{variable: None})
                self.assertIsNone(leer_configuracion(entorno))
                transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
                resultado = self.clasificar(PREGUNTA, entorno, transporte)
                self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
                self.assertEqual(transporte.llamadas, 0)


class TestApagadoPorDefecto(BaseClasificador):
    """Sin configuración el servicio responde igual que hoy y no sale a la red."""

    def test_sin_transporte_inyectado_y_sin_configuracion_no_hay_llamada(self) -> None:
        # El transporte por defecto sería HTTP; sin clave ni se construye: el
        # proceso no tiene forma de salir a la red.
        resultado = clasificar(PREGUNTA, self.base, entorno={})
        self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
        self.assertEqual(resultado.motivo, "sin_configuracion")

    def test_timeout_por_defecto_y_configurable(self) -> None:
        self.assertEqual(TIMEOUT_POR_DEFECTO, 15.0)
        self.assertEqual(
            leer_configuracion(
                entorno_encendido(**{VARIABLE_TIMEOUT: None})
            ).timeout_segundos,
            TIMEOUT_POR_DEFECTO,
        )
        self.assertEqual(
            leer_configuracion(
                entorno_encendido(**{VARIABLE_TIMEOUT: "7.5"})
            ).timeout_segundos,
            7.5,
        )
        for inutilizable in ("", "abc", "0", "-3"):
            with self.subTest(timeout=inutilizable):
                configuracion = leer_configuracion(
                    entorno_encendido(**{VARIABLE_TIMEOUT: inutilizable})
                )
                self.assertEqual(configuracion.timeout_segundos, TIMEOUT_POR_DEFECTO)


# ---------------------------------------------------------------------------
# 2. Camino feliz: clave del catálogo y envío enmascarado
# ---------------------------------------------------------------------------


class TestCaminoFeliz(BaseClasificador):
    """Con el proveedor encendido solo sale la pregunta enmascarada y el catálogo."""

    def test_clave_valida_publica_clasificador_externo_y_enmascara_el_envio(self) -> None:
        transporte = TransporteFalso(respuesta_con_clave("DOC-002"))
        pregunta = (
            f"¿Dónde está mi maleta {HISTORICO} del vuelo VUE-0001? "
            "Escríbeme a pasajero@example.com o al +56 9 1234 5678"
        )
        resultado = self.clasificar(pregunta, entorno_encendido(), transporte)

        self.assertEqual(resultado.modo, MODO_CLASIFICADOR_EXTERNO)
        self.assertEqual(resultado.clave, "DOC-002")
        self.assertIsNone(resultado.motivo)
        self.assertEqual(transporte.llamadas, 1)

        solicitud = transporte.unica
        self.assertEqual(solicitud.url, URL_CHAT)  # type: ignore[attr-defined]
        self.assertEqual(solicitud.modelo, MODELO_FALSO)  # type: ignore[attr-defined]
        self.assertEqual(
            solicitud.timeout_segundos, TIMEOUT_POR_DEFECTO  # type: ignore[attr-defined]
        )
        self.assertEqual(solicitud.clave, CLAVE_FALSA)  # type: ignore[attr-defined]

        cuerpo = solicitud.cuerpo  # type: ignore[attr-defined]
        # Forma exacta del cuaderno: nada más sale del proceso.
        self.assertEqual(
            set(cuerpo),
            {
                "model",
                "thinking",
                "max_tokens",
                "temperature",
                "response_format",
                "messages",
            },
        )
        self.assertEqual(cuerpo["model"], MODELO_FALSO)
        self.assertEqual(cuerpo["thinking"], {"type": "disabled"})
        self.assertEqual(cuerpo["max_tokens"], 48)
        self.assertEqual(cuerpo["temperature"], 0)
        self.assertEqual(cuerpo["response_format"], {"type": "json_object"})
        self.assertEqual(cuerpo["messages"][0]["role"], "system")
        self.assertEqual(cuerpo["messages"][1]["role"], "user")
        # La pregunta viaja ya normalizada y con todos los identificadores y
        # datos de contacto sustituidos.
        self.assertEqual(
            cuerpo["messages"][1]["content"],
            "¿Dónde está mi maleta [código] del vuelo [código]? "
            "Escríbeme a [dato] o al [dato]",
        )
        # El catálogo cerrado de §6.2 viaja completo; nada más.
        sistema = cuerpo["messages"][0]["content"]
        for clave in (*self.documentos, CLASIFICACION_ESTADO, CLASIFICACION_FUERA):
            self.assertIn(clave, sistema)

        enviado = json.dumps(cuerpo, ensure_ascii=False)
        for secreto in (
            HISTORICO,
            "BAG-",
            "VUE-0001",
            "pasajero@example.com",
            "1234 5678",
            CLAVE_FALSA,
        ):
            self.assertNotIn(secreto, enviado)
        # Nunca el estado del equipaje, el corte ni la identidad del llamador.
        for campo in ("equipaje_id", "corte_utc", "aeropuerto", "canal", "rol"):
            self.assertNotIn(campo, cuerpo)
        self.assertNotIn("SCL01", enviado)

    def test_la_pregunta_enviada_se_recorta_a_350_caracteres(self) -> None:
        self.assertEqual(LIMITE_ENVIO, 350)
        transporte = TransporteFalso(respuesta_con_clave("DOC-003"))
        self.clasificar("no salió en la cinta " * 40, entorno_encendido(), transporte)
        contenido = transporte.unica.cuerpo["messages"][1]["content"]  # type: ignore[attr-defined]
        self.assertEqual(len(contenido), LIMITE_ENVIO)
        self.assertEqual(contenido, ("no salió en la cinta " * 40)[:LIMITE_ENVIO])

    def test_catalogo_y_documentos_cargados_son_la_unica_fuente_del_catalogo(self) -> None:
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        self.clasificar("¿Cómo reporto una maleta no recibida?", entorno_encendido(), transporte)
        sistema = transporte.unica.cuerpo["messages"][0]["content"]  # type: ignore[attr-defined]
        self.assertIn(CLASIFICACION_ESTADO, sistema)
        self.assertIn(CLASIFICACION_FUERA, sistema)
        for documento in self.documentos:
            self.assertIn(documento, sistema)


# ---------------------------------------------------------------------------
# 3. Forma real de la respuesta: ``choices[0].message.content``
# ---------------------------------------------------------------------------


class TestFormaDeLaRespuesta(BaseClasificador):
    """Solo se acepta el ``intent`` JSON y en el catálogo cerrado."""

    def _clasificar_texto(self, contenido: str):
        return self.clasificar(
            "¿Qué documentos necesito para reportar un equipaje?",
            entorno_encendido(),
            TransporteFalso(respuesta_con_texto(contenido)),
        )

    def test_el_objeto_json_con_la_clave_se_acepta(self) -> None:
        for contenido in (
            '{"intent": "DOC-002"}',
            '{ "intent" : "DOC-002" }',
            '\n{"intent": "DOC-002"}\n',
            '{"intent": "ESTADO", "motivo": "ignorado"}',
        ):
            with self.subTest(contenido=contenido):
                resultado = self._clasificar_texto(contenido)
                self.assertEqual(resultado.modo, MODO_CLASIFICADOR_EXTERNO)
                self.assertIn(resultado.clave, ("DOC-002", CLASIFICACION_ESTADO))
                self.assertIsNone(resultado.motivo)

    def test_el_texto_libre_se_rechaza_sin_excepcion(self) -> None:
        resultado = self._clasificar_texto(
            "No encontré información sobre su equipaje: acuda al mostrador de "
            "atención al cliente con su documento de viaje."
        )
        self.assertEqual(resultado.modo, MODO_RESPALDO_ESTRUCTURADO)
        self.assertIsNone(resultado.clave)
        self.assertEqual(resultado.motivo, MOTIVO_TEXTO_LIBRE)

    def test_el_texto_libre_con_una_clave_dentro_tambien_se_rechaza(self) -> None:
        resultado = self._clasificar_texto(
            "La clave es DOC-002, pero su equipaje está en SCL."
        )
        self.assertEqual(resultado.modo, MODO_RESPALDO_ESTRUCTURADO)
        self.assertIsNone(resultado.clave)
        self.assertEqual(resultado.motivo, MOTIVO_TEXTO_LIBRE)

    def test_json_con_una_clave_fuera_del_catalogo_se_rechaza(self) -> None:
        for contenido in (
            '{"intent": "PERDIDO"}',
            '{"intent": 42}',
            '{"intent": ""}',
            '{"clave": "DOC-002"}',
            '["DOC-002"]',
        ):
            with self.subTest(contenido=contenido):
                resultado = self._clasificar_texto(contenido)
                self.assertEqual(resultado.modo, MODO_RESPALDO_ESTRUCTURADO)
                self.assertIsNone(resultado.clave)
                self.assertEqual(resultado.motivo, MOTIVO_RESPUESTA_INVALIDA)

    def test_un_cuerpo_que_no_es_chat_completion_se_rechaza(self) -> None:
        for cuerpo in (
            json.dumps({"intent": "ESTADO"}),
            json.dumps({"choices": []}),
            json.dumps({"choices": [{"message": {"content": 42}}]}),
            json.dumps({"choices": [{"message": "DOC-002"}]}),
        ):
            with self.subTest(cuerpo=cuerpo):
                resultado = self.clasificar(
                    "¿Dónde está mi equipaje?",
                    entorno_encendido(),
                    TransporteFalso(RespuestaProveedor(estado=200, cuerpo=cuerpo)),
                )
                self.assertEqual(resultado.modo, MODO_RESPALDO_ESTRUCTURADO)
                self.assertEqual(resultado.motivo, MOTIVO_RESPUESTA_INVALIDA)


# ---------------------------------------------------------------------------
# 4. Cada clase de fallo cae en RESPALDO_ESTRUCTURADO
# ---------------------------------------------------------------------------


class TestClasesDeFallo(BaseClasificador):
    """Proveedor caído, lento, confundido o inventando: se responde igual."""

    def _respaldo(self, transporte: TransporteFalso) -> None:
        resultado = self.clasificar(PREGUNTA, entorno_encendido(), transporte)
        self.assertEqual(resultado.modo, MODO_RESPALDO_ESTRUCTURADO)
        self.assertIsNone(resultado.clave)
        self.assertIsNotNone(resultado.motivo)
        self.assertEqual(transporte.llamadas, 1)

    def test_estado_no_2xx_es_respaldo(self) -> None:
        for estado in (401, 403, 500, 503):
            with self.subTest(estado=estado):
                self._respaldo(
                    TransporteFalso(
                        RespuestaProveedor(estado=estado, cuerpo="sin servicio")
                    )
                )

    def test_json_roto_es_respaldo(self) -> None:
        self._respaldo(
            TransporteFalso(RespuestaProveedor(estado=200, cuerpo="<html>error</html>"))
        )

    def test_clave_fuera_del_catalogo_es_respaldo(self) -> None:
        for cuerpo in (
            json.dumps({"choices": [{"message": {"content": "PERDIDO"}}]}),
            json.dumps({"choices": [{"message": {"content": "{\"intent\": \"PERDIDO\"}"}}]}),
            json.dumps({"choices": [{"message": {"content": "{\"intent\": 42}"}}]}),
            json.dumps({"choices": [{"message": {"content": ""}}]}),
            json.dumps({"choices": []}),
            json.dumps({"estado": "DOC-001"}),
        ):
            with self.subTest(cuerpo=cuerpo):
                self._respaldo(TransporteFalso(RespuestaProveedor(estado=200, cuerpo=cuerpo)))

    def test_timeout_es_respaldo(self) -> None:
        self._respaldo(TransporteFalso(error=TimeoutError("vencido")))

    def test_fallo_de_transporte_es_respaldo(self) -> None:
        self._respaldo(TransporteFalso(error=OSError("sin ruta al host")))

    def test_respuesta_sin_forma_es_respaldo(self) -> None:
        self._respaldo(TransporteFalso(object()))

    def test_el_fallo_no_se_cachea(self) -> None:
        transporte = TransporteFalso(error=TimeoutError("vencido"))
        for _ in range(2):
            resultado = self.clasificar(PREGUNTA, entorno_encendido(), transporte)
            self.assertEqual(resultado.modo, MODO_RESPALDO_ESTRUCTURADO)
        self.assertEqual(transporte.llamadas, 2)


# ---------------------------------------------------------------------------
# 5. Transporte real: cabeceras exactas del cuaderno (sin sockets)
# ---------------------------------------------------------------------------


class TestTransporteYCabeceras(unittest.TestCase):
    """El ``POST`` real publica las cabeceras de ``deepseek_intencion``."""

    def test_cabeceras_cuerpo_y_timeout_del_post(self) -> None:
        capturado: dict[str, object] = {}

        class Respuesta:
            status = 200

            def read(self) -> bytes:
                return b'{"choices": [{"message": {"content": "{\\"intent\\": \\"ESTADO\\"}"}}]}'

            def __enter__(self) -> "Respuesta":
                return self

            def __exit__(self, *_: object) -> bool:
                return False

        def urlopen_falso(peticion: object, timeout: float | None = None) -> Respuesta:
            capturado["peticion"] = peticion
            capturado["timeout"] = timeout
            return Respuesta()

        solicitud = SolicitudProveedor(
            url=URL_DEFECTO,
            modelo=MODELO_POR_DEFECTO,
            cuerpo={"model": MODELO_POR_DEFECTO},
            timeout_segundos=TIMEOUT_POR_DEFECTO,
            clave=CLAVE_FALSA,
        )
        with mock.patch.object(urllib.request, "urlopen", urlopen_falso):
            respuesta = transporte_http(solicitud)

        self.assertEqual(respuesta.estado, 200)
        self.assertEqual(capturado["timeout"], TIMEOUT_POR_DEFECTO)
        peticion = capturado["peticion"]
        self.assertEqual(peticion.get_header("Authorization"), f"Bearer {CLAVE_FALSA}")  # type: ignore[attr-defined]
        self.assertEqual(peticion.get_header("Content-type"), "application/json")  # type: ignore[attr-defined]
        self.assertEqual(peticion.get_header("User-agent"), "latam-equipaje-colab/1.0")  # type: ignore[attr-defined]
        self.assertEqual(peticion.get_method(), "POST")  # type: ignore[attr-defined]
        self.assertEqual(peticion.full_url, URL_DEFECTO)  # type: ignore[attr-defined]
        self.assertEqual(json.loads(peticion.data), {"model": MODELO_POR_DEFECTO})  # type: ignore[attr-defined]
        self.assertEqual(AGENTE, "latam-equipaje-colab/1.0")


# ---------------------------------------------------------------------------
# 6. URL base: https, saneada y validada antes de cualquier petición
# ---------------------------------------------------------------------------


class TestUrlBase(BaseClasificador):
    """La URL base se valida una vez y un valor inválido nunca produce petición."""

    def _error(self, url: str) -> ErrorConfiguracionClasificador:
        with self.assertRaises(ErrorConfiguracionClasificador) as capturado:
            leer_configuracion(entorno_encendido(**{VARIABLE_BASE_URL: url}))
        return capturado.exception

    def test_http_no_es_https(self) -> None:
        error = self._error("http://proveedor.invalid/v1")
        self.assertEqual(error.motivo, "esquema_no_https")
        self.assertEqual(error.campo, VARIABLE_BASE_URL)
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        resultado = self.clasificar(
            PREGUNTA,
            entorno_encendido(**{VARIABLE_BASE_URL: "http://proveedor.invalid/v1"}),
            transporte,
        )
        self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
        self.assertEqual(transporte.llamadas, 0)

    def test_credenciales_consulta_y_fragmento_se_rechazan(self) -> None:
        casos = {
            "https://usuario:secreto@proveedor.invalid/v1": "con_credenciales",
            "https://proveedor.invalid/v1?clave=secreto": "con_consulta",
            "https://proveedor.invalid/v1#fragmento": "con_fragmento",
            "https:///v1": "sin_host",
            "proveedor.invalid/v1": "url_invalida",
        }
        for url, motivo in casos.items():
            with self.subTest(url=url):
                error = self._error(url)
                self.assertEqual(error.motivo, motivo)
                # Saneado: el error nombra el campo y el motivo, nunca el valor.
                self.assertNotIn(url, str(error))
                self.assertNotIn("secreto", str(error))
                self.assertNotIn("usuario", str(error))

    def test_una_url_invalida_no_emite_ninguna_peticion(self) -> None:
        transporte = TransporteFalso(respuesta_con_clave("ESTADO"))
        resultado = self.clasificar(
            PREGUNTA,
            entorno_encendido(**{VARIABLE_BASE_URL: "ftp://proveedor.invalid/v1"}),
            transporte,
        )
        self.assertEqual(resultado.modo, MODO_ESTRUCTURADO)
        self.assertEqual(transporte.llamadas, 0)

    def test_la_url_valida_compone_el_endpoint_de_chat_una_sola_vez(self) -> None:
        self.assertEqual(
            leer_configuracion(entorno_encendido()).url, URL_CHAT
        )
        self.assertEqual(
            leer_configuracion(
                entorno_encendido(**{VARIABLE_BASE_URL: f"{URL_FALSA}/"})
            ).url,
            URL_CHAT,
        )
        self.assertEqual(
            leer_configuracion(
                entorno_encendido(**{VARIABLE_BASE_URL: URL_CHAT})
            ).url,
            URL_CHAT,
        )

    def test_la_clave_del_proveedor_nunca_se_expone(self) -> None:
        configuracion = leer_configuracion(entorno_encendido())
        self.assertNotIn(CLAVE_FALSA, repr(configuracion))
        self.assertNotIn(CLAVE_FALSA, str(configuracion))


# ---------------------------------------------------------------------------
# 7. Enmascarado: identificadores y datos de contacto
# ---------------------------------------------------------------------------


class TestEnmascarado(unittest.TestCase):
    """Todo código del vocabulario §2, correo y teléfono se sustituye."""

    def test_codigos_del_vocabulario(self) -> None:
        casos = {
            "mi maleta BAG-000040": f"mi maleta {REEMPLAZO_CODIGO}",
            "el vuelo VUE-0001": f"el vuelo {REEMPLAZO_CODIGO}",
            "la alerta ALT-000123": f"la alerta {REEMPLAZO_CODIGO}",
            "mi consulta CON-00007": f"mi consulta {REEMPLAZO_CODIGO}",
            "bag 000040": f"{REEMPLAZO_CODIGO}",
            "BAG\u2011000040": REEMPLAZO_CODIGO,
        }
        for texto, esperado in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(pregunta_enmascarada(texto), esperado)

    def test_correos_y_telefonos(self) -> None:
        casos = {
            "escribe a pasajero@example.com": f"escribe a {REEMPLAZO_CORREO}",
            "mi correo es ana.perez+viaje@sub.example.org por favor": (
                f"mi correo es {REEMPLAZO_CORREO} por favor"
            ),
            "llámame al +56 9 1234 5678": f"llámame al {REEMPLAZO_TELEFONO}",
            "llámame al 56912345678": f"llámame al {REEMPLAZO_TELEFONO}",
            "llámame al (2) 2345 6789": f"llámame al {REEMPLAZO_TELEFONO}",
            "llámame al +56-9-1234-5678": f"llámame al {REEMPLAZO_TELEFONO}",
        }
        for texto, esperado in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(pregunta_enmascarada(texto), esperado)

    def test_los_dos_marcadores_son_los_del_cuaderno(self) -> None:
        self.assertEqual(REEMPLAZO_CODIGO, "[código]")
        self.assertEqual(REEMPLAZO_CORREO, "[dato]")
        self.assertEqual(REEMPLAZO_TELEFONO, "[dato]")

    def test_el_texto_sin_identificadores_no_cambia(self) -> None:
        pregunta = "  ¿Dónde   está  mi maleta?  "
        self.assertEqual(pregunta_enmascarada(pregunta), "¿Dónde está mi maleta?")
        self.assertEqual(
            pregunta_enmascarada("¿Qué significa un escaneo faltante?"),
            "¿Qué significa un escaneo faltante?",
        )

    def test_una_pregunta_ausente_no_falla(self) -> None:
        self.assertEqual(pregunta_enmascarada(None), "")
