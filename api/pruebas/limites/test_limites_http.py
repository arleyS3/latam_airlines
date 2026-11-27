#!/usr/bin/env python3
"""Pruebas HTTP del límite de peticiones por principal (T10 · §8 · S3/S5).

La decisión pura vive en ``app/seguridad/limites.py`` (commit ``5debee0``). Esta
suite fija el **adaptador FastAPI** que la enchufa a las rutas ya autenticadas,
sin redefinir el contrato ni la identidad:

- la identidad la entrega ``identidad_actual`` (JWT ya verificado, §8); una
  petición sin token, con token inválido o con rol fuera de vocabulario se
  rechaza **antes** de cobrar cupo;
- todas las rutas de lectura comparten un solo cubo de 240/min y Copiloto tiene
  el suyo de 60/min: agotar uno no consume el otro;
- la frontera es exacta: con el reloj inyectado, el permiso ``t`` libera en
  ``t + 60`` y no antes;
- un rechazo no ejecuta el manejador de la ruta ni agrega estado al limitador;
- el rechazo publica el ``429 LIMITE_EXCEDIDO`` del catálogo §4.3 con el sobre
  de cinco claves, el mismo ``traza_id`` en ``error``/``meta``/``X-Traza-Id`` y
  un ``Retry-After`` entero positivo coherente con la decisión;
- el estado es una instancia de ``Limitador`` por app (``app.state``): dos apps
  nunca comparten cupos y el módulo no crea un singleton global;
- el servicio publicado instala su limitador al construirse (``T10`` ya cableó
  ``instalar_limites`` en ``app/main.py``), así que sus sondas son las únicas
  rutas ajenas al contrato y nunca aparecen en el OpenAPI publicado.

Las rutas de sonda existen **solo** dentro de la instancia de app que arma cada
prueba: el servicio publicado sigue con las rutas de ``app.main.RECURSOS``. La
prueba reemplaza el limitador instalado por el servicio por uno con reloj falso
para fijar las fronteras de la ventana sin esperar; el manejador de ``429`` es
el que la app ya registró. El JWKS se sirve con una función inyectada y las
claves EC se generan en memoria (``pruebas/autenticacion/soporte.py``, importado
de solo lectura): sin red, sin credenciales y sin base de datos.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/limites -v
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_PRUEBAS = RAIZ_API / "pruebas"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))


def _cargar(nombre: str, ruta: Path) -> ModuleType:
    """Carga un módulo de apoyo commiteado sin copiarlo ni modificarlo."""

    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    if especificacion is None or especificacion.loader is None:  # pragma: no cover
        raise ImportError(f"no se pudo cargar {ruta}")
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi import Request
    from fastapi.testclient import TestClient

    from app.contrato import PREFIJO
    from app.main import RECURSOS, crear_app
    from app.seguridad.configuracion import ConfiguracionJwt
    from app.seguridad.jwks import CacheJwks
    from app.seguridad.jwt import VerificadorJwt
    from app.seguridad.limites import LIMITE_COPILOTO, LIMITE_LECTURA, Limitador
    from app.seguridad.limites_http import (
        ATRIBUTO_LIMITADOR,
        CABECERA_REINTENTO,
        IdentidadConCopiloto,
        IdentidadConLectura,
        LimiteExcedido,
        instalar_limites,
        limitador_de,
    )

    #: Firmas efímeras, JWKS simulado y tokens reales de las pruebas de §8.
    autenticacion = _cargar(
        "limites_http_autenticacion",
        RAIZ_PRUEBAS / "autenticacion" / "soporte.py",
    )
    CONFIGURACION = ConfiguracionJwt(
        jwks_url=autenticacion.JWKS_URL, emisor=autenticacion.EMISOR
    )
except ModuleNotFoundError as error:  # pragma: no cover - entorno sin stack
    if error.name not in {"fastapi", "httpx", "jwt", "cryptography"}:
        raise
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )
else:
    MOTIVO_OMISION = ""


# -- vocabulario de la prueba ------------------------------------------------

RUTA_LECTURA_A = f"{PREFIJO}/sonda-limite-lectura-a"
RUTA_LECTURA_B = f"{PREFIJO}/sonda-limite-lectura-b"
RUTA_COPILOTO = f"{PREFIJO}/sonda-limite-copiloto"
RECURSOS_SONDA = {
    RUTA_LECTURA_A: "sonda.lectura_a",
    RUTA_LECTURA_B: "sonda.lectura_b",
    RUTA_COPILOTO: "sonda.copiloto",
}

#: Sujeto sustituto para sondear que la identidad cruda no se lee.
OTRO_SUB = "22222222-2222-4222-8222-222222222222"

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
CLAVES_ERROR = ["codigo", "mensaje", "detalle", "traza_id"]
CLAVES_META = [
    "traza_id",
    "api",
    "recurso",
    "generado_en",
    "corte_utc",
    "origen",
    "version_datos",
]
MENSAJE_LIMITE = "Se superó el límite de consultas. Reintenta más tarde."
MENSAJE_NO_AUTENTICADO = "Falta el token de acceso o no es válido."
MENSAJE_SIN_PERMISO = "Tu rol no permite esta operación sobre este recurso."


# -- sondas: solo existen en la app que arma cada prueba ---------------------


def _sonda_lectura_a(identidad: IdentidadConLectura, request: Request) -> dict[str, Any]:
    request.app.state.llamadas["lectura_a"] += 1
    return {"recurso": "lectura_a", "sub": identidad.sub}


def _sonda_lectura_b(identidad: IdentidadConLectura, request: Request) -> dict[str, Any]:
    request.app.state.llamadas["lectura_b"] += 1
    return {"recurso": "lectura_b", "sub": identidad.sub}


def _sonda_copiloto(identidad: IdentidadConCopiloto, request: Request) -> dict[str, Any]:
    request.app.state.llamadas["copiloto"] += 1
    return {"recurso": "copiloto", "sub": identidad.sub}


@dataclass
class Entorno:
    """App aislada de una prueba: sus rutas de sonda y su limitador propio."""

    app: Any
    cliente: Any
    limitador: Any
    llamadas: dict[str, int]
    reloj: Any


def _armar(
    claves: Any, *, instalar: bool = True, reloj: Any = None
) -> Entorno:
    """App real + sondas limitadas + verificador inyectado (sin red ni base)."""

    reloj = autenticacion.RelojFalso(inicio=0.0) if reloj is None else reloj
    app = crear_app()
    cache = CacheJwks(
        CONFIGURACION,
        obtener=autenticacion.JwksSimulado(claves.jwks()),
        reloj=autenticacion.RelojFalso(),
    )
    app.state.verificador_jwt = VerificadorJwt(CONFIGURACION, cache)
    #: Contador de manejadores ejecutados: un rechazo no debe incrementarlo.
    app.state.llamadas = {"lectura_a": 0, "lectura_b": 0, "copiloto": 0}
    app.add_api_route(RUTA_LECTURA_A, _sonda_lectura_a, methods=["GET"])
    app.add_api_route(RUTA_LECTURA_B, _sonda_lectura_b, methods=["GET"])
    app.add_api_route(RUTA_COPILOTO, _sonda_copiloto, methods=["GET"])
    app.state.recursos.update(RECURSOS_SONDA)
    # El servicio ya instala su limitador al construir la app: la prueba lo
    # reemplaza por uno con reloj falso (mismo manejador ya registrado) para
    # fijar las fronteras de la ventana sin depender del reloj real.
    app.state.limitador_peticiones = Limitador(reloj=reloj)
    limitador = instalar_limites(app) if instalar else None
    return Entorno(
        app=app,
        cliente=TestClient(app, raise_server_exceptions=False),
        limitador=limitador,
        llamadas=app.state.llamadas,
        reloj=reloj,
    )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Base(unittest.TestCase):
    """Utilidades comunes: claves efímeras, token vigente y peticiones."""

    claves: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.claves = autenticacion.Claves()

    def setUp(self) -> None:
        self.token = self._token()
        self.entorno = _armar(self.claves)
        self.app = self.entorno.app
        self.cliente = self.entorno.cliente
        self.limitador = self.entorno.limitador
        self.llamadas = self.entorno.llamadas
        self.reloj = self.entorno.reloj

    def _token(self, **cambios: Any) -> str:
        """JWT válido de operador por defecto; cada campo se puede cambiar."""

        app_metadata = cambios.pop(
            "app_metadata", {"rol": "operador", "aeropuerto": "SCL"}
        )
        cambios.setdefault("sub", autenticacion.SUB_OPERADOR)
        return autenticacion.token(
            self.claves, app_metadata=app_metadata, **cambios
        )

    def _get(
        self,
        ruta: str,
        *,
        token: str | None = None,
        cabecera: str | None = None,
        params: dict[str, str] | None = None,
        cabeceras: dict[str, str] | None = None,
        cliente: Any = None,
    ) -> Any:
        encabezados = {"Authorization": f"Bearer {self.token if token is None else token}"}
        if cabecera is not None:
            encabezados = {"Authorization": cabecera}
        if cabeceras:
            encabezados.update(cabeceras)
        return (cliente or self.cliente).get(
            ruta, headers=encabezados, params=params
        )

    def _consumir(self, ruta: str, veces: int) -> None:
        """Pide ``veces`` veces y exige que todas se permitan."""

        for numero in range(veces):
            respuesta = self._get(ruta)
            self.assertEqual(
                respuesta.status_code, 200, f"petición {numero + 1}: {respuesta.text}"
            )

    def _afirmar_rechazo(
        self,
        respuesta: Any,
        *,
        ruta: str = RUTA_COPILOTO,
        token: str | None = None,
    ) -> dict:
        """El 429 del catálogo §4.3 con sobre, traza y ``Retry-After``."""

        self.assertEqual(respuesta.status_code, 429, respuesta.text)
        self.assertEqual(respuesta.headers["content-type"], "application/json")
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(list(sobre["error"]), CLAVES_ERROR)
        self.assertEqual(sobre["error"]["codigo"], "LIMITE_EXCEDIDO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJE_LIMITE)
        self.assertEqual(sobre["error"]["detalle"], {})
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSOS_SONDA[ruta])
        self.assertEqual(sobre["meta"]["origen"], "servicio")
        self.assertEqual(sobre["meta"]["version_datos"], "no_aplica")
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        self.assertEqual(sobre["avisos"], [])
        reintento = respuesta.headers[CABECERA_REINTENTO]
        self.assertRegex(reintento, r"^[1-9][0-9]*$")
        self.assertLessEqual(int(reintento), 60)
        if token is not None:
            self.assertNotIn(token, respuesta.text)
        for fuga in ("Traceback", "limites_http", "Authorization"):
            self.assertNotIn(fuga, respuesta.text)
        return sobre


class InstalacionPorApp(Base):
    """Seam explícito: estado y manejador viven en la app, no en el módulo."""

    def test_instalar_limites_registra_estado_y_manejador(self) -> None:
        self.assertIs(getattr(self.app.state, ATRIBUTO_LIMITADOR), self.limitador)
        self.assertIn(LimiteExcedido, self.app.exception_handlers)

    def test_instalar_limites_es_idempotente(self) -> None:
        self.assertIs(instalar_limites(self.app), self.limitador)
        self.assertIs(getattr(self.app.state, ATRIBUTO_LIMITADOR), self.limitador)

    def test_la_app_publicada_instala_su_limitador_al_construirse(self) -> None:
        publicada = crear_app()

        # T10: el cableado publicado instala el estado y el manejador una vez.
        self.assertIsInstance(getattr(publicada.state, ATRIBUTO_LIMITADOR), Limitador)
        self.assertIn(LimiteExcedido, publicada.exception_handlers)
        self.assertNotIn("/api/v1/sonda-limite-lectura-a", publicada.openapi()["paths"])

    def test_limitador_de_inicializa_una_vez_y_reutiliza(self) -> None:
        app = crear_app()

        primero = limitador_de(app)

        self.assertIsInstance(primero, Limitador)
        self.assertIs(limitador_de(app), primero)

    def test_no_se_reemplaza_un_limitador_ya_instalado(self) -> None:
        with self.assertRaises(ValueError):
            instalar_limites(self.app, limitador=Limitador())
        self.assertIs(getattr(self.app.state, ATRIBUTO_LIMITADOR), self.limitador)

    def test_dos_apps_tienen_limitadores_distintos(self) -> None:
        otro = _armar(self.claves)

        self.assertIsNot(otro.limitador, self.limitador)
        self.assertIs(getattr(otro.app.state, ATRIBUTO_LIMITADOR), otro.limitador)


class AutenticacionNoConsumeCupo(Base):
    """La identidad se verifica antes de cobrar: sin identidad no hay cupo."""

    def _afirmar_sin_cupo(self) -> None:
        self.assertEqual(self.limitador.eventos_en_memoria, 0)
        self.assertEqual(self.limitador.principales_activos, 0)
        self.assertEqual(self.llamadas, {"lectura_a": 0, "lectura_b": 0, "copiloto": 0})

    def test_sin_token_responde_401_sin_consumir(self) -> None:
        respuesta = self._get(RUTA_LECTURA_A, cabecera="")

        self.assertEqual(respuesta.status_code, 401, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "NO_AUTENTICADO")
        self.assertEqual(respuesta.json()["error"]["mensaje"], MENSAJE_NO_AUTENTICADO)
        self._afirmar_sin_cupo()

    def test_token_con_firma_alterada_responde_401_sin_consumir(self) -> None:
        alterado = autenticacion.firma_alterada(self.token)

        respuesta = self._get(RUTA_COPILOTO, token=alterado)

        self.assertEqual(respuesta.status_code, 401, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "NO_AUTENTICADO")
        self.assertNotIn(alterado, respuesta.text)
        self._afirmar_sin_cupo()

    def test_token_sin_rol_responde_403_sin_consumir(self) -> None:
        sin_rol = autenticacion.token(self.claves, quitar=("app_metadata",))

        respuesta = self._get(RUTA_COPILOTO, token=sin_rol)

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "SIN_PERMISO")
        self.assertEqual(respuesta.json()["error"]["mensaje"], MENSAJE_SIN_PERMISO)
        self._afirmar_sin_cupo()

    def test_la_identidad_cruda_de_la_peticion_no_crea_cupo(self) -> None:
        respuesta = self._get(
            RUTA_LECTURA_A,
            params={"sub": OTRO_SUB, "principal": OTRO_SUB},
            cabeceras={"X-Sub": OTRO_SUB, "X-Principal": OTRO_SUB},
        )
        segundo = self._get(
            RUTA_LECTURA_A,
            params={"sub": "otro-mas", "principal": "otro-mas"},
            cabeceras={"X-Sub": "otro-mas", "X-Principal": "otro-mas"},
        )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(segundo.status_code, 200, segundo.text)
        # Un solo principal: el ``sub`` verificado, no las pistas crudas.
        self.assertEqual(self.limitador.principales_activos, 1)
        self.assertEqual(self.limitador.eventos_en_memoria, 2)
        for pista in (OTRO_SUB, "otro-mas"):
            self.assertNotIn(pista, respuesta.text)
            self.assertNotIn(pista, segundo.text)


class CubosSeparados(Base):
    """Lectura comparte un cubo; Copiloto tiene el suyo (§8)."""

    def test_las_rutas_de_lectura_comparten_el_cubo(self) -> None:
        self._consumir(RUTA_LECTURA_A, LIMITE_LECTURA // 2)
        self._consumir(RUTA_LECTURA_B, LIMITE_LECTURA // 2)

        rechazo = self._get(RUTA_LECTURA_B)

        self._afirmar_rechazo(rechazo, ruta=RUTA_LECTURA_B)
        self.assertEqual(self.llamadas["lectura_a"], LIMITE_LECTURA // 2)
        self.assertEqual(self.llamadas["lectura_b"], LIMITE_LECTURA // 2)
        # El rechazo no ejecuta el manejador ni agrega estado.
        self.assertEqual(self.limitador.eventos_en_memoria, LIMITE_LECTURA)
        self.assertEqual(self.limitador.principales_activos, 1)

    def test_copiloto_separa_su_cubo_de_lectura(self) -> None:
        self._consumir(RUTA_COPILOTO, LIMITE_COPILOTO)

        rechazo = self._get(RUTA_COPILOTO)

        self._afirmar_rechazo(rechazo)
        self.assertEqual(self.llamadas["copiloto"], LIMITE_COPILOTO)
        self.assertEqual(self.limitador.eventos_en_memoria, LIMITE_COPILOTO)
        # Agotar Copiloto no devuelve ni consume cupo de lectura.
        self._consumir(RUTA_LECTURA_A, LIMITE_LECTURA)
        self.assertEqual(self.limitador.eventos_en_memoria, LIMITE_COPILOTO + LIMITE_LECTURA)

    def test_agotar_lectura_no_afecta_copiloto(self) -> None:
        self._consumir(RUTA_LECTURA_A, LIMITE_LECTURA)

        self._afirmar_rechazo(self._get(RUTA_LECTURA_A), ruta=RUTA_LECTURA_A)

        permitida = self._get(RUTA_COPILOTO)
        self.assertEqual(permitida.status_code, 200, permitida.text)
        self.assertEqual(permitida.json()["recurso"], "copiloto")

    def test_frontera_exacta_de_copiloto(self) -> None:
        self._consumir(RUTA_COPILOTO, LIMITE_COPILOTO)

        self.reloj.avanzar(59.999)
        self._afirmar_rechazo(self._get(RUTA_COPILOTO))

        self.reloj.avanzar(0.001)
        self._consumir(RUTA_COPILOTO, 1)
        self.assertEqual(self.llamadas["copiloto"], LIMITE_COPILOTO + 1)

    def test_frontera_exacta_de_lectura(self) -> None:
        self._consumir(RUTA_LECTURA_A, LIMITE_LECTURA)

        self.reloj.avanzar(59.999)
        self._afirmar_rechazo(self._get(RUTA_LECTURA_B), ruta=RUTA_LECTURA_B)

        self.reloj.avanzar(0.001)
        respuesta = self._get(RUTA_LECTURA_B)
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(self.llamadas["lectura_b"], 1)


class SobreDelRechazo(Base):
    """El 429 es el del contrato, con traza y ``Retry-After`` de la decisión."""

    def test_retry_after_es_entero_positivo_y_coherente(self) -> None:
        self._consumir(RUTA_COPILOTO, LIMITE_COPILOTO)
        self.reloj.avanzar(20.0)

        rechazo = self._get(RUTA_COPILOTO)

        sobre = self._afirmar_rechazo(rechazo, token=self.token)
        # El permiso más antiguo (t = 0) vence en t = 60: faltan 40 s.
        self.assertEqual(rechazo.headers[CABECERA_REINTENTO], "40")
        self.assertEqual(sobre["meta"]["recurso"], RECURSOS_SONDA[RUTA_COPILOTO])

    def test_el_rechazo_no_reutiliza_la_traza_de_otra_peticion(self) -> None:
        self._consumir(RUTA_COPILOTO, LIMITE_COPILOTO)
        permitida = self.cliente.get(f"{PREFIJO}/salud")
        rechazo = self._get(RUTA_COPILOTO)

        self._afirmar_rechazo(self._get(RUTA_COPILOTO))
        self.assertEqual(rechazo.status_code, 429)
        self.assertNotEqual(
            rechazo.headers["x-traza-id"], permitida.headers["x-traza-id"]
        )


class AislamientoPorApp(Base):
    """El cupo es estado de la app: dos apps no lo comparten."""

    def test_agotar_una_app_no_afecta_a_la_otra(self) -> None:
        self._consumir(RUTA_COPILOTO, LIMITE_COPILOTO)
        self._afirmar_rechazo(self._get(RUTA_COPILOTO))

        otra = _armar(self.claves)
        respuesta = self._get(RUTA_COPILOTO, cliente=otra.cliente)

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(otra.llamadas["copiloto"], 1)
        self.assertEqual(otra.limitador.eventos_en_memoria, 1)
        self.assertIsNot(otra.limitador, self.limitador)


class ComportamientoPrevio(Base):
    """PRESERVE: las sondas no cambian el servicio ni la decisión commiteada."""

    def test_la_app_publicada_no_gana_rutas(self) -> None:
        publicada = TestClient(crear_app())

        rutas = publicada.get(f"{PREFIJO}/openapi.json").json()["paths"]

        self.assertEqual(sorted(rutas), sorted(RECURSOS))

    def test_el_limitador_commiteado_sigue_usando_lectura_por_defecto(self) -> None:
        reloj = autenticacion.RelojFalso(inicio=0.0)
        limitador = Limitador(reloj=reloj)

        for _ in range(LIMITE_LECTURA):
            self.assertTrue(limitador.permitir(autenticacion.SUB_OPERADOR).permitido)
        self.assertFalse(limitador.permitir(autenticacion.SUB_OPERADOR).permitido)


if __name__ == "__main__":
    unittest.main()
