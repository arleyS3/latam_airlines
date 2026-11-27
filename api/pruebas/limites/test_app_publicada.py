#!/usr/bin/env python3
"""El servicio real instala el límite por principal en sus rutas (T10 · §8 · S3/S5).

La decisión pura vive en ``app/seguridad/limites.py`` y el adaptador FastAPI en
``app/seguridad/limites_http.py``; esta suite fija el **cableado publicado**:

- ``app.main.crear_app`` sirve las diez rutas protegidas del corte más la salud
  pública, y el OpenAPI solo gana las respuestas ``429`` documentadas de cada
  ruta protegida: la salud sigue sin límite y sin esquema de seguridad;
- toda ruta protegida responde ``401 NO_AUTENTICADO`` sin token **antes** de
  cobrar cupo: un llamador no autenticado no aparece en el limitador;
- cada ruta cobra el cubo que le toca: las lecturas (estado de equipaje,
  listado, detalle y what-if de cierre de rampa) comparten ``LECTURA`` (240/min), el Copiloto usa
  su propio cubo (60/min) y ``POST /simulacion/avanzar`` cobra el cubo
  compartido de lectura (decisión documentada en ``app/routers/simulacion.py``:
  el limitador commiteado solo define los cubos ``copiloto`` y ``lectura``);
- un cubo agotado no libera ni consume el otro, y dos apps nunca comparten
  cupos: el estado es una instancia de ``Limitador`` por app;
- el rechazo publica el ``429 LIMITE_EXCEDIDO`` del catálogo §4.3 con el sobre
  de cinco claves, el mismo ``traza_id`` en ``error``/``meta``/``X-Traza-Id`` y
  un ``Retry-After`` entero positivo.

Los caminos funcionales usan tokens reales (claves EC efímeras y JWKS simulado
de ``pruebas/autenticacion``) y un Postgres 16 desechable en Docker con el
escenario sintético de ``pruebas/copiloto_http/soporte.py`` (reutilizado en solo
lectura): el estado de equipaje y el listado de rampa responden ``200`` y el
detalle de una alerta ausente responde ``404``, siempre después de cobrar.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/limites -v
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator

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
    from fastapi.testclient import TestClient

    from app.contrato import PREFIJO
    from app.main import RECURSOS, crear_app
    from app.seguridad.configuracion import ConfiguracionJwt
    from app.seguridad.jwks import CacheJwks
    from app.seguridad.jwt import VerificadorJwt
    from app.seguridad.limites import LIMITE_COPILOTO, LIMITE_LECTURA
    from app.seguridad.limites_http import (
        ATRIBUTO_LIMITADOR,
        CABECERA_REINTENTO,
        LimiteExcedido,
    )

    #: Escenario sintético y Postgres desechable de las pruebas del Copiloto.
    soporte = _cargar(
        "limites_app_soporte",
        RAIZ_PRUEBAS / "copiloto_http" / "soporte.py",
    )
    autenticacion = soporte.autenticacion
    CONFIGURACION = ConfiguracionJwt(
        jwks_url=autenticacion.JWKS_URL, emisor=autenticacion.EMISOR
    )
except ModuleNotFoundError as error:  # pragma: no cover - entorno sin stack
    if error.name not in {"fastapi", "httpx", "jwt", "cryptography", "psycopg"}:
        raise
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )
else:
    MOTIVO_OMISION = ""

# -- contrato publicado, fijado literal (independiente del código) -----------

RUTA_SALUD = f"{PREFIJO}/salud"
RUTA_ESTADO = f"{PREFIJO}/equipajes/{{codigo}}/estado"
RUTA_LISTA = f"{PREFIJO}/rampa/alertas"
RUTA_DETALLE = f"{PREFIJO}/rampa/alertas/{{alerta_id}}"
RUTA_DECISION = f"{PREFIJO}/rampa/alertas/{{alerta_id}}/decision"
#: What-if de cierre de tramos (S12): lectura sobre el grafo del aeropuerto.
RUTA_RUTA = f"{PREFIJO}/rampa/ruta"
RUTA_COPILOTO = f"{PREFIJO}/copiloto/consultas"
RUTA_SIMULACION = f"{PREFIJO}/simulacion/avanzar"
#: Métricas publicadas del modelo (T25): lectura de auditoría, sin datos por fila.
RUTA_METRICAS = f"{PREFIJO}/modelo/metricas"
#: Perfil retrospectivo por vuelo (T26): lectura del lote K-Means, sin riesgo.
RUTA_PERFIL = f"{PREFIJO}/vuelos/{{vuelo_id}}/perfil"
#: Agregado de decisiones del panel (T3): lectura acotada, sin filas.
RUTA_PANEL = f"{PREFIJO}/panel/decisiones"

#: Las diez rutas protegidas del corte (§5) más el healthcheck público (§4).
RUTAS_PROTEGIDAS = (
    RUTA_ESTADO,
    RUTA_LISTA,
    RUTA_DETALLE,
    RUTA_DECISION,
    RUTA_RUTA,
    RUTA_COPILOTO,
    RUTA_SIMULACION,
    RUTA_METRICAS,
    RUTA_PERFIL,
    RUTA_PANEL,
)
RUTAS_PUBLICADAS = {RUTA_SALUD, *RUTAS_PROTEGIDAS}
#: ``meta.recurso`` de cada ruta (§4.2).
RECURSOS_ESPERADOS = {
    RUTA_SALUD: "salud.estado",
    RUTA_ESTADO: "equipajes.estado",
    RUTA_LISTA: "rampa.alertas",
    RUTA_DETALLE: "rampa.alerta",
    RUTA_DECISION: "rampa.decision",
    RUTA_RUTA: "rampa.ruta",
    RUTA_COPILOTO: "copiloto.consultas",
    RUTA_SIMULACION: "simulacion.avanzar",
    RUTA_METRICAS: "modelo.metricas",
    RUTA_PERFIL: "vuelos.perfil",
    RUTA_PANEL: "panel.decisiones",
}
#: Rutas que cobran el cubo compartido de lectura (§8).
RUTAS_LECTURA = (
    RUTA_ESTADO,
    RUTA_LISTA,
    RUTA_DETALLE,
    RUTA_DECISION,
    RUTA_RUTA,
    RUTA_METRICAS,
    RUTA_PERFIL,
    RUTA_PANEL,
)
#: Estado esperado de cada lectura del escenario (detalle y decisión no existen).
ESTADOS_LECTURA = {
    RUTA_ESTADO: 200,
    RUTA_LISTA: 200,
    RUTA_DETALLE: 404,
    RUTA_DECISION: 404,
    # El grafo del escenario tiene los nodos de SCL: el what-if responde 200.
    RUTA_RUTA: 200,
    # La base del escenario del Copiloto no aplica ``012_metricas_modelo.sql``:
    # sin el lector de la auditoría la ruta falla cerrada con el error de
    # dependencia del catálogo (nunca con un 200 inventado).
    RUTA_METRICAS: 503,
    # Lo mismo con ``013_perfil_vuelo.sql``: sin el lector del perfil la ruta
    # responde ``503``, nunca un perfil inventado.
    RUTA_PERFIL: 503,
    # El escenario del Copiloto no aplica ``011_decision_alerta.sql``: sin la
    # tabla de decisiones el panel agrega cero filas y responde ``200`` con
    # conteos en cero, nunca un ``404`` ni un cuerpo a medias.
    RUTA_PANEL: 200,
}

#: Ruta materializada de la lectura con parámetros.
URL_ESTADO = f"{PREFIJO}/equipajes/BAG-000040/estado"
URL_DETALLE = f"{PREFIJO}/rampa/alertas/ALT-99999"
URL_DECISION = f"{PREFIJO}/rampa/alertas/ALT-99999/decision"
URL_PERFIL = f"{PREFIJO}/vuelos/VUE-0001/perfil"
#: Operador del escenario (``SCL``): what-if entre nodos de su aeropuerto.
URL_RUTA = f"{PREFIJO}/rampa/ruta?origen=SCL02&destino=SCL06"
#: Corte de la referencia histórica commiteada (T09) para ``BAG-000040``.
CORTE = "2026-07-01T17:36:00Z"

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
MENSAJES = {
    "NO_AUTENTICADO": "Falta el token de acceso o no es válido.",
    "SIN_PERMISO": "Tu rol no permite esta operación sobre este recurso.",
    "LIMITE_EXCEDIDO": "Se superó el límite de consultas. Reintenta más tarde.",
}

#: Operador del escenario: su aeropuerto es ``SCL`` (§8).
OPERADOR = "99999999-9999-4999-8999-999999999999"
#: ``Idempotency-Key`` de cada consulta del Copiloto: UUID v4 distinto.
CABECERA_IDEMPOTENCIA = "Idempotency-Key"


def _url(ruta: str) -> str:
    """Ruta publicada → ruta materializada que la prueba pide."""

    return {
        RUTA_ESTADO: URL_ESTADO,
        RUTA_DETALLE: URL_DETALLE,
        RUTA_DECISION: URL_DECISION,
        RUTA_PERFIL: URL_PERFIL,
        RUTA_RUTA: URL_RUTA,
    }.get(ruta, ruta)


def _crear_app(claves: Any) -> Any:
    """App **real** del servicio con el verificador de las claves efímeras.

    No agrega routers: lo que la app publica es exactamente lo que
    ``app/main.py`` cablea. El JWKS se sirve con una función inyectada y el
    reloj del caché es falso, así que no hay red ni Supabase detrás.
    """

    aplicacion = crear_app()
    cache = CacheJwks(
        CONFIGURACION,
        obtener=autenticacion.JwksSimulado(claves.jwks()),
        reloj=autenticacion.RelojFalso(),
    )
    aplicacion.state.verificador_jwt = VerificadorJwt(CONFIGURACION, cache)
    return aplicacion


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Base(unittest.TestCase):
    """Postgres desechable compartido, una app nueva por prueba y tokens reales."""

    CLAVES: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.CLAVES = autenticacion.Claves()

    def setUp(self) -> None:
        self.token = autenticacion.token(
            self.CLAVES,
            sub=OPERADOR,
            app_metadata={"rol": "operador", "aeropuerto": "SCL"},
        )
        self.token_pasajero = autenticacion.token(
            self.CLAVES,
            sub=soporte.P1,
            app_metadata={"rol": "pasajero"},
        )

    # -- clientes --------------------------------------------------------
    @contextmanager
    def cliente(self, *, dsn: Any = "contenedor") -> Iterator[Any]:
        """App real + ``TestClient`` con el ``DATABASE_URL`` de la prueba."""

        previo = os.environ.get("DATABASE_URL")
        publicado = self._dsn() if dsn == "contenedor" else dsn
        try:
            if publicado is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = str(publicado)
            app = _crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo

    def _dsn(self) -> str:
        raise unittest.SkipTest("sin Postgres desechable disponible")

    # -- peticiones ------------------------------------------------------
    def cabecera(self, token: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token if token is None else token}"}

    def limitador(self, cliente: Any) -> Any:
        limitador = getattr(cliente.app.state, ATRIBUTO_LIMITADOR, None)
        self.assertIsNotNone(
            limitador,
            "la app publicada no instaló su limitador al construir el servicio",
        )
        return limitador

    def _get(self, cliente: Any, ruta: str, *, token: str | None = None) -> Any:
        return cliente.get(_url(ruta), headers=self.cabecera(token))

    def _post_copiloto(
        self, cliente: Any, *, clave: str | None = None, token: str | None = None
    ) -> Any:
        return cliente.post(
            RUTA_COPILOTO,
            headers={
                **self.cabecera(self.token_pasajero if token is None else token),
                CABECERA_IDEMPOTENCIA: clave or str(uuid.uuid4()),
            },
            json={
                "pregunta": "¿Dónde está mi equipaje BAG-000040?",
                "equipaje_id": "BAG-000040",
                "canal": "APP",
                "corte_utc": CORTE,
            },
        )

    def _post_simulacion(self, cliente: Any, *, token: str | None = None) -> Any:
        return cliente.post(
            RUTA_SIMULACION,
            headers={
                **self.cabecera(token),
                CABECERA_IDEMPOTENCIA: str(uuid.uuid4()),
            },
            json={"pasos": 1},
        )

    # -- aserciones ------------------------------------------------------
    def afirmar_no_autenticado(self, respuesta: Any, *, ruta: str) -> None:
        """``401`` del catálogo con sobre único y sin datos del llamador."""

        self.assertEqual(respuesta.status_code, 401, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(list(sobre["error"]), CLAVES_ERROR)
        self.assertEqual(sobre["error"]["codigo"], "NO_AUTENTICADO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES["NO_AUTENTICADO"])
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        self.assertEqual(sobre["meta"]["recurso"], RECURSOS_ESPERADOS[ruta])
        self.assertEqual(sobre["avisos"], [])
        for prohibido in ("Authorization", "Traceback", "limites_http"):
            self.assertNotIn(prohibido, respuesta.text)

    def afirmar_limite_excedido(self, respuesta: Any, *, ruta: str) -> dict[str, Any]:
        """``429 LIMITE_EXCEDIDO`` del catálogo con ``Retry-After`` coherente."""

        self.assertEqual(respuesta.status_code, 429, respuesta.text)
        self.assertEqual(respuesta.headers["content-type"], "application/json")
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(list(sobre["error"]), CLAVES_ERROR)
        self.assertEqual(sobre["error"]["codigo"], "LIMITE_EXCEDIDO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJES["LIMITE_EXCEDIDO"])
        self.assertEqual(sobre["error"]["detalle"], {})
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSOS_ESPERADOS[ruta])
        self.assertEqual(sobre["meta"]["origen"], "servicio")
        self.assertEqual(sobre["meta"]["version_datos"], "no_aplica")
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        self.assertEqual(sobre["avisos"], [])
        reintento = respuesta.headers[CABECERA_REINTENTO]
        self.assertRegex(reintento, r"^[1-9][0-9]*$")
        self.assertLessEqual(int(reintento), 60)
        for prohibido in (self.token, "Traceback", "limites_http", "Authorization"):
            self.assertNotIn(prohibido, respuesta.text)
        return sobre

    def afirmar_sin_cupo(self, cliente: Any) -> None:
        """El limitador de la app no registró ningún cobro."""

        limitador = self.limitador(cliente)
        self.assertEqual(limitador.eventos_en_memoria, 0)
        self.assertEqual(limitador.principales_activos, 0)

    def consumir_lectura(self, cliente: Any, veces: int) -> None:
        """Gasta ``veces`` permisos del cubo compartido de lectura."""

        for numero in range(veces):
            ruta = RUTAS_LECTURA[numero % len(RUTAS_LECTURA)]
            respuesta = self._get(cliente, ruta)
            self.assertEqual(
                respuesta.status_code,
                ESTADOS_LECTURA[ruta],
                f"lectura {numero + 1} en {ruta}: {respuesta.text}",
            )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ContratoPublicado(Base):
    """El servicio publicado anuncia las diez rutas y documenta sus 429."""

    def test_la_app_real_publica_diez_rutas_protegidas_y_la_salud(self) -> None:
        publicada = TestClient(crear_app())

        rutas = publicada.get(f"{PREFIJO}/openapi.json").json()["paths"]

        self.assertEqual(set(rutas), RUTAS_PUBLICADAS)
        # El registro de ``meta.recurso`` y el documento no pueden divergir.
        self.assertEqual(set(RECURSOS), RUTAS_PUBLICADAS)
        self.assertEqual(RECURSOS, RECURSOS_ESPERADOS)

    def test_cada_ruta_protegida_documenta_429_y_la_salud_no(self) -> None:
        publicada = TestClient(crear_app())
        documento = publicada.get(f"{PREFIJO}/openapi.json").json()

        for ruta in RUTAS_PROTEGIDAS:
            operacion = next(iter(documento["paths"][ruta].values()))
            self.assertIn("429", operacion["responses"], ruta)
            self.assertNotIn("security", documento["paths"][RUTA_SALUD].get("get", {}))
        self.assertNotIn("429", documento["paths"][RUTA_SALUD]["get"]["responses"])

    def test_la_salud_publica_no_consume_cupo(self) -> None:
        with self.cliente(dsn=None) as cliente:
            for _ in range(LIMITE_LECTURA + 20):
                respuesta = cliente.get(RUTA_SALUD)
                self.assertEqual(respuesta.status_code, 200, respuesta.text)
            self.afirmar_sin_cupo(cliente)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AutenticacionPrecedeAlCobro(Base):
    """Sin identidad verificada no hay cubo: la guarda corre antes del cobro."""

    def test_toda_ruta_protegida_responde_401_sin_cobrar(self) -> None:
        with self.cliente(dsn=None) as cliente:
            for ruta in RUTAS_PROTEGIDAS:
                if ruta in (RUTA_COPILOTO, RUTA_SIMULACION):
                    respuesta = cliente.post(_url(ruta), json={})
                else:
                    respuesta = cliente.get(_url(ruta))
                self.afirmar_no_autenticado(respuesta, ruta=ruta)
            self.afirmar_sin_cupo(cliente)

    def test_un_token_con_firma_alterada_tampoco_cobra(self) -> None:
        alterado = autenticacion.firma_alterada(self.token)
        with self.cliente(dsn=None) as cliente:
            respuesta = self._get(cliente, RUTA_LISTA, token=alterado)
            self.afirmar_no_autenticado(respuesta, ruta=RUTA_LISTA)
            self.afirmar_sin_cupo(cliente)

    def test_una_identidad_con_rol_fuera_de_vocabulario_no_cobra(self) -> None:
        sin_rol = autenticacion.token(self.CLAVES, quitar=("app_metadata",))
        with self.cliente(dsn=None) as cliente:
            respuesta = self._post_copiloto(cliente, token=sin_rol)

            self.assertEqual(respuesta.status_code, 403, respuesta.text)
            self.assertEqual(respuesta.json()["error"]["codigo"], "SIN_PERMISO")
            self.afirmar_sin_cupo(cliente)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CuboCompartidoDeLectura(Base):
    """Las lecturas agotan un solo cubo y el avance cobra el mismo."""

    @classmethod
    def setUpClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        super().setUpClass()
        cls.PG = soporte.PostgresLocal()
        cls.PG.iniciar()
        try:
            soporte.preparar(cls.PG)
        except Exception:
            cls.PG.detener()
            raise

    @classmethod
    def tearDownClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        cls.PG.detener()

    def _dsn(self) -> str:
        return self.PG.dsn()

    def test_las_lecturas_comparten_cubo_y_el_429_lo_demuestra(self) -> None:
        with self.cliente() as cliente:
            self.consumir_lectura(cliente, LIMITE_LECTURA)
            self.assertEqual(
                self.limitador(cliente).eventos_en_memoria, LIMITE_LECTURA
            )

            for ruta in RUTAS_LECTURA:
                self.afirmar_limite_excedido(self._get(cliente, ruta), ruta=ruta)

            # El avance manual es una mutación del operador: cobra el cubo
            # compartido de lectura (decisión documentada en el router).
            self.afirmar_limite_excedido(
                self._post_simulacion(cliente), ruta=RUTA_SIMULACION
            )

            # El cubo del Copiloto sigue intacto: agotar lectura no lo consume.
            respuesta = self._post_copiloto(cliente)
            self.assertEqual(respuesta.status_code, 200, respuesta.text)

        # Un cubo agotado en una app no afecta a otra instancia del servicio.
        with self.cliente() as otra:
            respuesta = self._get(otra, RUTA_LISTA)
            self.assertEqual(respuesta.status_code, 200, respuesta.text)
            self.assertEqual(self.limitador(otra).eventos_en_memoria, 1)

    def test_cada_app_tiene_su_propio_limitador(self) -> None:
        with self.cliente() as primera, self.cliente() as segunda:
            respuesta = self._get(primera, RUTA_LISTA)
            self.assertEqual(respuesta.status_code, 200, respuesta.text)

            self.assertIsNot(self.limitador(primera), self.limitador(segunda))
            self.assertEqual(self.limitador(primera).eventos_en_memoria, 1)
            self.afirmar_sin_cupo(segunda)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CuboDeCopiloto(Base):
    """El Copiloto tiene su cubo de 60/min y lo agota él solo."""

    @classmethod
    def setUpClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        super().setUpClass()
        cls.PG = soporte.PostgresLocal()
        cls.PG.iniciar()
        try:
            soporte.preparar(cls.PG)
        except Exception:
            cls.PG.detener()
            raise

    @classmethod
    def tearDownClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        cls.PG.detener()

    def _dsn(self) -> str:
        return self.PG.dsn()

    def test_agotar_el_copiloto_responde_429_y_no_toca_la_lectura(self) -> None:
        with self.cliente() as cliente:
            for numero in range(LIMITE_COPILOTO):
                respuesta = self._post_copiloto(cliente)
                self.assertEqual(
                    respuesta.status_code,
                    200,
                    f"consulta {numero + 1}: {respuesta.text}",
                )

            self.afirmar_limite_excedido(
                self._post_copiloto(cliente), ruta=RUTA_COPILOTO
            )
            # La lectura no comparte el cubo del Copiloto.
            respuesta = self._get(cliente, RUTA_LISTA)
            self.assertEqual(respuesta.status_code, 200, respuesta.text)

            # Un rechazo no agranda el estado del limitador.
            self.assertEqual(
                self.limitador(cliente).eventos_en_memoria, LIMITE_COPILOTO + 1
            )

        with self.cliente() as otra:
            respuesta = self._post_copiloto(otra)
            self.assertEqual(respuesta.status_code, 200, respuesta.text)


if __name__ == "__main__":
    unittest.main()
