#!/usr/bin/env python3
"""Pruebas del orquestador explícito del Copiloto (T36 · S6.2 · ``AGENT.md`` §5.2/§6.2).

El camino de pasajeros ya recorría cinco pasos repartidos en capas —validación,
permisos, herramientas, recuperación y respuesta— sin que nada los nombrara ni
los registrara. Esta suite fija el orquestador **fino** que los hace explícitos:
los ejecuta en orden, anota el resultado de cada uno y registra la traza por
``traza_id``, sin cambiar la respuesta.

Reglas que esta suite fija:

- **Cinco pasos en orden.** ``validar_peticion``, ``resolver_canal``,
  ``clasificar_intencion``, ``recuperar_documento`` y ``componer_segmentos``,
  siempre en ese orden y con resultado del catálogo cerrado ``ejecutado``,
  ``omitido``, ``negado`` o ``respaldo``.
- **Camino feliz**: los cinco pasos quedan ``ejecutado`` y la composición es
  **idéntica** a la capa pura ya commiteada
  (:func:`app.servicios.copiloto_estado.componer_respuesta_mixta`), así que el
  sobre de §4.1 y los campos de §5.2 no cambian.
- **Guarda de canal**: el paso 2 queda ``negado`` y los pasos 3–5 ``omitido``
  (dos pasos anotados, el resto omitido), el proveedor externo **no** se
  consulta y la negativa es la misma que compone la capa commiteada.
- **Clasificador opcional**: con el proveedor apagado —o con configuración
  inválida— su paso queda ``omitido`` con motivo y el modo sigue siendo
  ``ESTRUCTURADO``; con el proveedor caído el paso queda ``respaldo`` y el modo
  ``RESPALDO_ESTRUCTURADO``.
- **Recuperación**: cuando no hay cita defendible por umbral y margen, el paso
  ``recuperar_documento`` queda ``negado`` y la respuesta sigue siendo la de
  §6.2 (solo estado, sin cita). La recuperación usa la misma función y los
  mismos valores que la capa commiteada.
- **Registro**: la traza se registra con ``traza_id`` en el seam de ``logging``
  del módulo, a nivel ``INFO`` fuera de producción y ``DEBUG`` en producción, y
  nunca contiene la pregunta, un token, un código de equipaje ni puntajes.

Todo se ejerce con entradas **sintéticas**: la base documental local aprobada
se lee de solo lectura, el estado del equipaje se construye en la prueba y el
proveedor externo se sustituye por un transporte falso. No hay base de datos,
ni red, ni credenciales, ni git.

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/copiloto -v
"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
import unittest
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_REPO = Path(__file__).resolve().parents[3]
BASE_CONOCIMIENTO = RAIZ_REPO / "datasets" / "agentes" / "base_conocimiento.json"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios import orquestador  # noqa: E402  (import tras fijar sys.path)
from app.servicios.clasificador import (  # noqa: E402
    VARIABLE_BASE_URL,
    VARIABLE_CLAVE,
    VARIABLE_INTERRUPTOR,
    VARIABLE_MODELO,
    RespuestaProveedor,
)
from app.servicios.copiloto import (  # noqa: E402
    MODO_CLASIFICADOR_EXTERNO,
    MODO_ESTRUCTURADO,
    MODO_RESPALDO_ESTRUCTURADO,
    PeticionInvalida,
)
from app.servicios.copiloto_estado import componer_respuesta_mixta  # noqa: E402
from app.servicios.documentos import (  # noqa: E402
    MARGEN_MINIMO,
    UMBRAL_SIMILITUD,
    cargar_base_conocimiento_archivo,
    recuperar,
)
from app.servicios.estado import EstadoEquipaje, Escaneo  # noqa: E402

#: Código de equipaje del escenario sintético (§2).
EQUIPAJE = "BAG-000040"
#: Pregunta que la recuperación local sí cita (alias curado de ``DOC-001``).
PREGUNTA = f"¿Dónde está mi maleta {EQUIPAJE}?"
#: Pregunta que ninguna guarda de canal rechaza y que no alcanza el umbral.
PREGUNTA_SIN_CITA = "zzz qqq www"
#: Pregunta que la guarda de términos internos rechaza antes de citar.
PREGUNTA_GUARDA = f"¿Cuál es el puntaje de riesgo de mi maleta {EQUIPAJE}?"
#: Marca centinela: si aparece en la traza, la pregunta se filtró.
CENTINELA = "zorroazul"
#: Pregunta con la marca y con formas de token y de teléfono: nada de eso puede
#: llegar a la traza.
PREGUNTA_SENSIBLE = f"{PREGUNTA} {CENTINELA} eyJhbGciOiJIUzI1NiJ9 56912345678"
#: Token de mentira, con la forma de un JWT firmado.
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMTExMTExMSJ9.firma-de-prueba"
#: Teléfono de mentira: identificador personal que tampoco se registra.
TELEFONO = "56912345678"
#: Corte documentado de la semilla (§5.2, ejemplo).
CORTE = "2026-07-01T17:36:00Z"
#: Escaneo confirmado del caso histórico (§5.2, ejemplo).
EVENTO = "EVT-0000226"
#: ``traza_id`` sintético de la petición: lo fija el sobre (§4.2).
TRAZA = "3d9f1c44-8b27-4e6a-a1f5-6c0b2d7e9a58"

#: Proveedor externo encendido con configuración de mentira (nunca hay red: el
#: transporte siempre es falso y la URL no se resuelve).
ENTORNO_ENCENDIDO = {
    VARIABLE_INTERRUPTOR: "1",
    VARIABLE_CLAVE: "clave-de-prueba-sin-valor",
    VARIABLE_BASE_URL: "https://proveedor.invalid/v1",
    VARIABLE_MODELO: "modelo-de-prueba",
}
#: Proveedor apagado: sin interruptor y sin clave (§6.2 punto 4).
ENTORNO_APAGADO: dict[str, str] = {}
#: Proveedor encendido pero con la URL base inválida (errata de despliegue).
ENTORNO_URL_INVALIDA = {**ENTORNO_ENCENDIDO, VARIABLE_BASE_URL: "http://sin-https.invalid"}

#: Resultados del catálogo cerrado de la traza.
RESULTADOS = {"ejecutado", "omitido", "negado", "respaldo"}
#: Claves de cada paso de la traza: nada más, nada de la petición.
CLAVES_PASO = {"nombre", "resultado", "motivo"}

_BASE = None


def base_documental():
    """Base de conocimiento local aprobada, cargada una sola vez (§6.2)."""

    global _BASE
    if _BASE is None:
        _BASE = cargar_base_conocimiento_archivo(BASE_CONOCIMIENTO)
    return _BASE


def estado_sintetico() -> EstadoEquipaje:
    """Estado **ya autorizado** de ``BAG-000040`` al corte documentado."""

    escaneo = Escaneo(
        evento_id=EVENTO,
        tipo_evento="CHECKIN",
        nodo_id="SCL01",
        aeropuerto="SCL",
        fecha_hora_utc="2026-07-01T17:16:00Z",
        tecnologia="QR",
    )
    return EstadoEquipaje(
        equipaje_id=EQUIPAJE,
        vuelo_id="VUE-0001",
        corte_utc=CORTE,
        ultimo_escaneo=escaneo,
        historial=(escaneo,),
        incidencia=None,
    )


def respuesta_de_clave(clave: str = "DOC-001") -> RespuestaProveedor:
    """Respuesta válida del proveedor: elige una clave del catálogo cerrado."""

    return RespuestaProveedor(
        estado=200,
        cuerpo=json.dumps(
            {"choices": [{"message": {"content": json.dumps({"intent": clave})}}]}
        ),
    )


class TransporteFalso:
    """Transporte inyectado: registra la solicitud y devuelve lo preparado."""

    def __init__(self, respuesta: RespuestaProveedor | None = None) -> None:
        self.solicitudes: list[object] = []
        self._respuesta = respuesta

    def __call__(self, solicitud: object) -> RespuestaProveedor:
        self.solicitudes.append(solicitud)
        if self._respuesta is None:
            raise AssertionError("la traza no debía consultar al proveedor externo")
        return self._respuesta


class TransporteRoto(TransporteFalso):
    """Transporte que falla como un proveedor caído (transporte, no 2xx)."""

    def __init__(self, estado: int = 503) -> None:
        super().__init__(RespuestaProveedor(estado=estado, cuerpo=""))


@contextlib.contextmanager
def registros():
    """Captura los registros del seam con su nivel, sin imprimir nada."""

    capturados: list[logging.LogRecord] = []

    class Manejador(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            capturados.append(record)

    manejador = Manejador()
    logger = logging.getLogger(orquestador.REGISTRO)
    nivel_anterior = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(manejador)
    try:
        yield capturados
    finally:
        logger.removeHandler(manejador)
        logger.setLevel(nivel_anterior)


class BaseOrquestador(unittest.TestCase):
    """Utilidades comunes: orquestar, componer y leer la traza."""

    def orquestar(self, **cambios: object) -> orquestador.ConsultaOrquestada:
        parametros: dict[str, object] = {
            "pregunta": PREGUNTA,
            "equipaje_id": EQUIPAJE,
            "corte_utc": None,
            "base_documental": base_documental,
            "transporte": None,
            "entorno": ENTORNO_APAGADO,
            "traza_id": TRAZA,
        }
        parametros.update(cambios)
        return orquestador.orquestar_consulta(**parametros)

    def componer(
        self, consulta: orquestador.ConsultaOrquestada, estado: EstadoEquipaje | None = None
    ) -> orquestador.RespuestaOrquestada:
        return orquestador.componer_respuesta(consulta, estado or estado_sintetico())

    def datos_commiteados(
        self,
        pregunta: str,
        estado: EstadoEquipaje | None = None,
        modo: str = MODO_ESTRUCTURADO,
    ) -> dict[str, object]:
        """``datos`` que produce la capa pura ya commiteada, con la misma forma."""

        estado = estado or estado_sintetico()
        compuesta = componer_respuesta_mixta(
            base_documental(),
            pregunta,
            equipaje_id=EQUIPAJE,
            estado=estado,
            modo=modo,
        )
        return {
            "intencion": compuesta.intencion,
            "corte_utc": estado.corte_utc,
            "requiere_humano": compuesta.requiere_humano,
            "segmentos": [dict(segmento) for segmento in compuesta.segmentos],
            "modo": compuesta.modo,
        }

    def resultados(self, traza: orquestador.Traza) -> list[str]:
        return [paso.resultado for paso in traza.pasos]

    def afirmar_traza_completa(self, traza: orquestador.Traza) -> None:
        """Cinco pasos, en el orden del catálogo y con resultado del catálogo."""

        self.assertEqual([paso.nombre for paso in traza.pasos], list(orquestador.PASOS))
        for paso in traza.pasos:
            self.assertIn(paso.resultado, RESULTADOS)
            self.assertTrue(paso.motivo.strip())


# ---------------------------------------------------------------------------
# 1. Camino feliz: cinco pasos ejecutados
# ---------------------------------------------------------------------------


class TestCaminoFeliz(BaseOrquestador):
    """Sin guarda, con proveedor y con cita: los cinco pasos se ejecutan."""

    def _consulta(self) -> orquestador.ConsultaOrquestada:
        transporte = TransporteFalso(respuesta_de_clave("DOC-001"))
        consulta = self.orquestar(
            transporte=transporte, entorno=ENTORNO_ENCENDIDO
        )
        self.assertEqual(len(transporte.solicitudes), 1)
        return consulta

    def test_cinco_pasos_ejecutados_en_orden(self) -> None:
        respuesta = self.componer(self._consulta())

        self.afirmar_traza_completa(respuesta.traza)
        self.assertEqual(self.resultados(respuesta.traza), ["ejecutado"] * 5)

    def test_la_composicion_es_la_de_la_capa_commiteada(self) -> None:
        respuesta = self.componer(self._consulta())

        self.assertEqual(
            respuesta.datos,
            self.datos_commiteados(PREGUNTA, modo=MODO_CLASIFICADOR_EXTERNO),
        )

    def test_los_campos_de_la_respuesta_no_cambian(self) -> None:
        respuesta = self.componer(self._consulta())

        self.assertEqual(
            set(respuesta.datos),
            {"intencion", "corte_utc", "requiere_humano", "segmentos", "modo"},
        )
        self.assertEqual(respuesta.datos["modo"], MODO_CLASIFICADOR_EXTERNO)
        self.assertEqual(respuesta.datos["intencion"], "MIXTA")

    def test_el_paso_de_recuperacion_usa_el_umbral_y_el_margen_commiteados(self) -> None:
        consulta = self._consulta()

        self.assertEqual(
            consulta.recuperacion, recuperar(base_documental(), PREGUNTA.strip())
        )
        self.assertEqual((UMBRAL_SIMILITUD, MARGEN_MINIMO), (0.24, 0.06))


# ---------------------------------------------------------------------------
# 2. Guarda de canal: dos pasos anotados, el resto omitido
# ---------------------------------------------------------------------------


class TestGuardaDeCanal(BaseOrquestador):
    """La guarda de §6.2 decide antes de citar y antes del proveedor."""

    def _consulta(self) -> orquestador.ConsultaOrquestada:
        return self.orquestar(
            pregunta=PREGUNTA_GUARDA,
            transporte=TransporteFalso(respuesta_de_clave()),
            entorno=ENTORNO_ENCENDIDO,
        )

    def test_registra_dos_pasos_y_omite_el_resto(self) -> None:
        respuesta = self.componer(self._consulta())

        self.afirmar_traza_completa(respuesta.traza)
        self.assertEqual(
            self.resultados(respuesta.traza),
            ["ejecutado", "negado", "omitido", "omitido", "omitido"],
        )
        self.assertIn("TERMINOS_INTERNOS", respuesta.traza.pasos[1].motivo)
        for paso in respuesta.traza.pasos[2:]:
            self.assertIn("guarda de canal", paso.motivo)

    def test_la_guarda_no_consulta_al_proveedor_externo(self) -> None:
        transporte = TransporteFalso()
        consulta = self.orquestar(
            pregunta=PREGUNTA_GUARDA, transporte=transporte, entorno=ENTORNO_ENCENDIDO
        )
        respuesta = self.componer(consulta)

        self.assertEqual(transporte.solicitudes, [])
        self.assertEqual(consulta.modo, MODO_ESTRUCTURADO)
        self.assertEqual(respuesta.traza.pasos[2].resultado, orquestador.OMITIDO)

    def test_la_negativa_sigue_siendo_la_commiteada(self) -> None:
        respuesta = self.componer(self._consulta())

        self.assertEqual(respuesta.datos, self.datos_commiteados(PREGUNTA_GUARDA))
        self.assertEqual(respuesta.datos["intencion"], "FUERA_DE_ALCANCE")
        self.assertTrue(respuesta.datos["requiere_humano"])
        self.assertIsNone(respuesta.datos["segmentos"][0]["fuente"])


# ---------------------------------------------------------------------------
# 3. Clasificador opcional: apagado, inválido y caído
# ---------------------------------------------------------------------------


class TestClasificador(BaseOrquestador):
    """El paso 3 solo se ejecuta si la configuración lo permite (§6.2)."""

    def test_apagado_omite_el_paso(self) -> None:
        transporte = TransporteFalso(respuesta_de_clave())
        consulta = self.orquestar(transporte=transporte, entorno=ENTORNO_APAGADO)
        respuesta = self.componer(consulta)

        paso = respuesta.traza.pasos[2]
        self.assertEqual(paso.nombre, orquestador.PASO_CLASIFICADOR)
        self.assertEqual(paso.resultado, orquestador.OMITIDO)
        self.assertIn("apagado", paso.motivo)
        self.assertEqual(consulta.modo, MODO_ESTRUCTURADO)
        self.assertEqual(transporte.solicitudes, [])

    def test_configuracion_invalida_omite_el_paso(self) -> None:
        transporte = TransporteFalso(respuesta_de_clave())
        consulta = self.orquestar(
            transporte=transporte, entorno=ENTORNO_URL_INVALIDA
        )
        respuesta = self.componer(consulta)

        paso = respuesta.traza.pasos[2]
        self.assertEqual(paso.resultado, orquestador.OMITIDO)
        self.assertIn("configuración", paso.motivo)
        self.assertEqual(consulta.modo, MODO_ESTRUCTURADO)
        self.assertEqual(transporte.solicitudes, [])

    def test_fallo_del_proveedor_marca_respaldo(self) -> None:
        transporte = TransporteRoto(estado=503)
        consulta = self.orquestar(
            transporte=transporte, entorno=ENTORNO_ENCENDIDO
        )
        respuesta = self.componer(consulta)

        paso = respuesta.traza.pasos[2]
        self.assertEqual(paso.resultado, orquestador.RESPALDO)
        self.assertIn("recuperación local", paso.motivo)
        self.assertEqual(consulta.modo, MODO_RESPALDO_ESTRUCTURADO)
        self.assertEqual(len(transporte.solicitudes), 1)
        # El respaldo no impide citar: la recuperación local sigue su curso.
        self.assertEqual(respuesta.traza.pasos[3].resultado, orquestador.EJECUTADO)
        self.assertEqual(respuesta.datos["intencion"], "MIXTA")


# ---------------------------------------------------------------------------
# 4. Recuperación: sin cita defendible
# ---------------------------------------------------------------------------


class TestRecuperacion(BaseOrquestador):
    """Umbral y margen de §6.2: sin cita, el paso de recuperación queda negado."""

    def test_sin_cita_marca_negado(self) -> None:
        consulta = self.orquestar(pregunta=PREGUNTA_SIN_CITA)
        respuesta = self.componer(consulta)

        paso = respuesta.traza.pasos[3]
        self.assertEqual(paso.nombre, orquestador.PASO_RECUPERACION)
        self.assertEqual(paso.resultado, orquestador.NEGADO)
        self.assertIn("umbral", paso.motivo)
        self.assertIsNone(consulta.recuperacion)
        self.assertEqual(respuesta.datos["intencion"], "ESTADO")
        self.assertEqual(
            [segmento["tipo"] for segmento in respuesta.datos["segmentos"]], ["ESTADO"]
        )

    def test_con_cita_el_paso_queda_ejecutado(self) -> None:
        respuesta = self.componer(self.orquestar())

        self.assertEqual(respuesta.traza.pasos[3].resultado, orquestador.EJECUTADO)
        self.assertIn("umbral", respuesta.traza.pasos[3].motivo)


# ---------------------------------------------------------------------------
# 5. Registro de la traza: seam de logging, por traza_id y por entorno
# ---------------------------------------------------------------------------


class TestRegistroDeLaTraza(BaseOrquestador):
    """La traza se registra con ``traza_id``, nunca en el cuerpo HTTP."""

    def _traza_registrada(self, entorno: dict[str, str]) -> logging.LogRecord:
        consulta = self.orquestar(entorno={**ENTORNO_APAGADO, **entorno})
        with registros() as capturados:
            self.componer(consulta)
        self.assertEqual(len(capturados), 1, "una sola traza por respuesta")
        return capturados[0]

    def test_se_registra_con_la_traza_id(self) -> None:
        registro = self._traza_registrada({})

        mensaje = registro.getMessage()
        self.assertIn(TRAZA, mensaje)
        self.assertEqual(registro.name, orquestador.REGISTRO)
        for indice, nombre in enumerate(orquestador.PASOS, start=1):
            self.assertIn(f"{indice}:{nombre}=", mensaje)

    def test_local_y_demo_registran_en_info(self) -> None:
        for entorno in (None, "local", "demo", "LOCAL", " demo "):
            with self.subTest(entorno=entorno):
                valores = {} if entorno is None else {orquestador.VARIABLE_ENTORNO: entorno}
                registro = self._traza_registrada(valores)
                self.assertEqual(registro.levelno, logging.INFO)
                self.assertEqual(orquestador.nivel_de_registro(valores), logging.INFO)

    def test_produccion_registra_en_debug(self) -> None:
        valores = {orquestador.VARIABLE_ENTORNO: "produccion"}
        registro = self._traza_registrada(valores)

        self.assertEqual(registro.levelno, logging.DEBUG)
        self.assertEqual(orquestador.nivel_de_registro(valores), logging.DEBUG)
        self.assertIn(TRAZA, registro.getMessage())

    def test_el_nivel_no_lo_lee_el_cuerpo_ni_la_traza(self) -> None:
        respuesta = self.componer(self.orquestar())

        # El seam es de registro: la traza no viaja en ``datos`` (§4.1).
        self.assertNotIn("traza", json.dumps(respuesta.datos, ensure_ascii=False))


# ---------------------------------------------------------------------------
# 6. La traza nunca lleva la pregunta, un token ni un equipaje
# ---------------------------------------------------------------------------


class TestTrazaSinDatosSensibles(BaseOrquestador):
    """Motivos y nombres son constantes: nada de la petición los toca."""

    def _traza_de(self, **cambios: object) -> orquestador.Traza:
        consulta = self.orquestar(**cambios)
        return self.componer(consulta).traza

    def _escenarios(self) -> list[orquestador.Traza]:
        return [
            self._traza_de(
                pregunta=PREGUNTA_SENSIBLE,
                transporte=TransporteFalso(respuesta_de_clave()),
                entorno=ENTORNO_ENCENDIDO,
            ),
            self._traza_de(pregunta=PREGUNTA_GUARDA),
            self._traza_de(pregunta=PREGUNTA_SIN_CITA),
            self._traza_de(
                pregunta=PREGUNTA_SENSIBLE,
                transporte=TransporteRoto(),
                entorno=ENTORNO_ENCENDIDO,
            ),
        ]

    def test_ninguna_traza_lleva_la_pregunta_ni_identificadores(self) -> None:
        for traza in self._escenarios():
            with self.subTest(traza=traza.como_texto()):
                texto = json.dumps(traza.como_dict(), ensure_ascii=False)
                texto += traza.como_texto()
                self.assertNotIn(CENTINELA, texto)
                self.assertNotIn("BAG-", texto)
                self.assertNotIn(EQUIPAJE, texto)
                self.assertNotIn("eyJ", texto)
                self.assertNotIn(TOKEN, texto)
                self.assertNotIn(TELEFONO, texto)
                self.assertNotIn("maleta", texto)

    def test_ningun_motivo_lleva_puntajes(self) -> None:
        for traza in self._escenarios():
            for paso in traza.como_dict():
                with self.subTest(paso=paso["nombre"]):
                    self.assertEqual(set(paso), CLAVES_PASO)
                    self.assertNotRegex(paso["motivo"], r"\d")
                    self.assertNotIn(".", paso["motivo"])

    def test_la_traza_es_estructurada_y_ordenada(self) -> None:
        for traza in self._escenarios():
            with self.subTest(traza=traza.como_texto()):
                self.afirmar_traza_completa(traza)
                self.assertEqual(
                    [paso["nombre"] for paso in traza.como_dict()],
                    list(orquestador.PASOS),
                )


# ---------------------------------------------------------------------------
# 7. Conservación: la validación de §5.2 no cambia
# ---------------------------------------------------------------------------


class TestPeticionInvalida(BaseOrquestador):
    """El paso 1 conserva la frontera pública que tenía la ruta."""

    def _rechazo(self, **cambios: object) -> PeticionInvalida:
        with self.assertRaises(PeticionInvalida) as capturado:
            self.orquestar(**cambios)
        return capturado.exception

    def test_pregunta_vacia(self) -> None:
        error = self._rechazo(pregunta="   ")

        self.assertEqual(error.detalle, {"campo": "pregunta", "motivo": "vacia"})

    def test_equipaje_con_formato_invalido(self) -> None:
        error = self._rechazo(equipaje_id="BAG-40")

        self.assertEqual(error.detalle, {"campo": "equipaje_id", "motivo": "formato"})

    def test_equipaje_distinto_del_nombrado(self) -> None:
        error = self._rechazo(pregunta="¿Dónde está mi maleta BAG-000041?")

        self.assertEqual(
            error.detalle, {"campo": "pregunta", "motivo": "equipaje_distinto"}
        )

    def test_dos_equipajes_en_la_pregunta(self) -> None:
        error = self._rechazo(pregunta="¿Y BAG-000040 con BAG-000041?")

        self.assertEqual(
            error.detalle, {"campo": "pregunta", "motivo": "equipajes_multiples"}
        )

    def test_una_peticion_rechazada_no_registra_traza(self) -> None:
        with registros() as capturados:
            with self.assertRaises(PeticionInvalida):
                self.orquestar(pregunta="   ")
        self.assertEqual(capturados, [])


if __name__ == "__main__":
    unittest.main()
