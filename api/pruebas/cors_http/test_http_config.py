#!/usr/bin/env python3
"""Pruebas HTTP de CORS, cabeceras de seguridad y tope de cuerpo (T23 · S3/S5).

Ejercitan la app **real** de ``app.main.crear_app`` por HTTP, con JWT sintéticos
firmados de verdad (claves efímeras de ``pruebas/autenticacion``) y **sin base
de datos**: el pool es perezoso y la suite no define ``DATABASE_URL``, así que
cualquier camino que intente abrir el almacén se detecta en la propia prueba.

Reglas que fija esta suite, todas observables desde HTTP:

- ``LATAM_ORIGENES_PERMITIDOS`` habilita CORS solo para esos orígenes: un origen
  listado se refleja en ``Access-Control-Allow-Origin`` (con credenciales y los
  validadores expuestos), uno desconocido no recibe ninguna cabecera de permiso
  y la lista vacía deja el servicio sin CORS (nunca ``*``);
- el preflight de un origen permitido responde con ``GET``/``POST``/``OPTIONS``,
  las cabeceras ``Authorization``, ``Idempotency-Key``, ``If-None-Match`` y
  ``Content-Type``, y una caché breve;
- ``X-Content-Type-Options: nosniff`` y ``Referrer-Policy: no-referrer`` viajan
  en éxitos y en sobres de error, y ``Strict-Transport-Security`` solo con
  ``ENTORNO=produccion``;
- ``LATAM_CUERPO_MAXIMO_BYTES`` rechaza un cuerpo mayor con el sobre único,
  ``400 PETICION_INVALIDA`` y ``detalle {campo: cuerpo, motivo: demasiado_grande}``
  **antes** de la ruta y **antes** de cualquier uso del pool; un cuerpo en el
  límite o menor sigue llegando a la ruta;
- el pool commiteado fija ``statement_timeout`` por conexión/transacción con un
  valor por defecto documentado, para que una consulta lenta no cuelgue la
  petición.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/cors_http -v

Si falta una dependencia del servicio o Docker para la prueba de la base
desechable, la suite se omite con motivo explícito: no se instala ni se
descarga nada.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import time
import unittest
import uuid
from pathlib import Path
from types import ModuleType

import soporte  # noqa: E402  (el directorio de la prueba está en sys.path)

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_PRUEBAS = RAIZ_API / "pruebas"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
MENSAJE_PETICION_INVALIDA = (
    "La petición no cumple el contrato: revisa los campos indicados en detalle."
)
SALUD = "/api/v1/salud"
COPILOTO = "/api/v1/copiloto/consultas"
AVANZAR = "/api/v1/simulacion/avanzar"
INEXISTENTE = "/api/v1/no-existe"

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )


def _entorno_local(**variables: str | None) -> dict[str, str | None]:
    """Entorno base de la suite: local, sin base y con los orígenes de prueba."""

    base: dict[str, str | None] = {
        "ENTORNO": "local",
        "DATABASE_URL": None,
        "LATAM_ORIGENES_PERMITIDOS": soporte.ORIGEN_PERMITIDO,
        "LATAM_CUERPO_MAXIMO_BYTES": None,
    }
    base.update(variables)
    return base


def _config_http() -> ModuleType:
    """Módulo de configuración HTTP, importado al usarlo (falla si no existe)."""

    import app.http_config as modulo

    return modulo


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CorsTest(unittest.TestCase):
    """CORS restringido a la lista del entorno, sin comodines."""

    def test_el_origen_permitido_se_refleja_en_la_respuesta(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            respuesta = TestClient(app).get(
                SALUD, headers={"Origin": soporte.ORIGEN_PERMITIDO}
            )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(
            respuesta.headers.get("access-control-allow-origin"),
            soporte.ORIGEN_PERMITIDO,
        )
        self.assertEqual(
            respuesta.headers.get("access-control-allow-credentials"), "true"
        )
        self.assertIn("origin", respuesta.headers.get("vary", "").lower())
        expuestas = respuesta.headers.get("access-control-expose-headers", "").lower()
        self.assertIn("etag", expuestas)
        self.assertIn("x-traza-id", expuestas)

    def test_el_origen_desconocido_no_recibe_cabecera_de_permiso(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            respuesta = TestClient(app).get(
                SALUD, headers={"Origin": soporte.ORIGEN_DESCONOCIDO}
            )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertNotIn("access-control-allow-origin", respuesta.headers)
        self.assertNotIn("access-control-allow-credentials", respuesta.headers)
        self.assertNotIn(
            "*",
            respuesta.headers.get("access-control-allow-origin", ""),
        )

    def test_el_preflight_responde_con_metodos_y_cabeceras_permitidas(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            respuesta = TestClient(app).options(
                COPILOTO,
                headers={
                    "Origin": soporte.ORIGEN_PERMITIDO,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": ", ".join(
                        soporte.CABECERAS_PERMITIDAS
                    ),
                },
            )

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(
            respuesta.headers.get("access-control-allow-origin"),
            soporte.ORIGEN_PERMITIDO,
        )
        metodos = {
            metodo.strip()
            for metodo in respuesta.headers.get(
                "access-control-allow-methods", ""
            ).split(",")
        }
        self.assertTrue({"GET", "POST", "OPTIONS"} <= metodos, metodos)
        cabeceras = {
            cabecera.strip().lower()
            for cabecera in respuesta.headers.get(
                "access-control-allow-headers", ""
            ).split(",")
        }
        self.assertTrue(
            {cabecera.lower() for cabecera in soporte.CABECERAS_PERMITIDAS}
            <= cabeceras,
            cabeceras,
        )
        max_age = respuesta.headers.get("access-control-max-age")
        self.assertIsNotNone(max_age, respuesta.headers)
        self.assertGreater(int(max_age), 0)
        # Caché breve: nunca un día entero.
        self.assertLessEqual(int(max_age), 3600)

    def test_el_preflight_de_un_origen_desconocido_no_lo_permite(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            respuesta = TestClient(app).options(
                COPILOTO,
                headers={
                    "Origin": soporte.ORIGEN_DESCONOCIDO,
                    "Access-Control-Request-Method": "POST",
                },
            )

        self.assertNotIn("access-control-allow-origin", respuesta.headers)
        self.assertNotEqual(
            respuesta.headers.get("access-control-allow-origin"),
            soporte.ORIGEN_DESCONOCIDO,
        )

    def test_sin_origenes_configurados_no_hay_cors(self) -> None:
        with soporte.app_con(
            **_entorno_local(LATAM_ORIGENES_PERMITIDOS="")
        ) as (app, _claves):
            cliente = TestClient(app)
            simple = cliente.get(
                SALUD, headers={"Origin": soporte.ORIGEN_PERMITIDO}
            )
            preflight = cliente.options(
                COPILOTO,
                headers={
                    "Origin": soporte.ORIGEN_PERMITIDO,
                    "Access-Control-Request-Method": "POST",
                },
            )

        self.assertNotIn("access-control-allow-origin", simple.headers)
        self.assertNotIn("access-control-allow-origin", preflight.headers)
        self.assertNotIn("access-control-allow-credentials", preflight.headers)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CabecerasSeguridadTest(unittest.TestCase):
    """Cabeceras de endurecimiento, presentes también en los sobres de error."""

    def _assert_cabeceras(self, respuesta: object) -> None:
        self.assertEqual(
            respuesta.headers.get("x-content-type-options"), "nosniff"
        )
        self.assertEqual(respuesta.headers.get("referrer-policy"), "no-referrer")

    def test_las_cabeceras_viajan_en_una_respuesta_de_exito(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            respuesta = TestClient(app).get(SALUD)

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self._assert_cabeceras(respuesta)

    def test_las_cabeceras_viajan_en_un_sobre_de_error_de_ruta(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            respuesta = TestClient(app).get(INEXISTENTE)

        self.assertEqual(respuesta.status_code, 404, respuesta.text)
        self.assertIs(respuesta.json()["ok"], False)
        self._assert_cabeceras(respuesta)

    def test_las_cabeceras_viajan_en_un_sobre_de_error_de_metodo(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            # ``/simulacion/avanzar`` solo admite POST: el método incorrecto es
            # error del catálogo (§4.3) y también lleva las cabeceras.
            respuesta = TestClient(app).get(AVANZAR)

        self.assertEqual(respuesta.status_code, 400, respuesta.text)
        self.assertIs(respuesta.json()["ok"], False)
        self.assertEqual(respuesta.json()["error"]["codigo"], "PETICION_INVALIDA")
        self._assert_cabeceras(respuesta)

    def test_hsts_solo_se_publica_en_produccion(self) -> None:
        with soporte.app_con(**_entorno_local()) as (app, _claves):
            local = TestClient(app).get(SALUD)
        with soporte.app_con(**_entorno_local(ENTORNO="produccion")) as (app, _claves):
            produccion = TestClient(app).get(SALUD)

        self.assertNotIn("strict-transport-security", local.headers)
        hsts = produccion.headers.get("strict-transport-security")
        self.assertIsNotNone(hsts, produccion.headers)
        self.assertIn("max-age=", hsts)
        self.assertGreater(int(hsts.split("max-age=")[1].split(";")[0]), 0)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class LimiteCuerpoTest(unittest.TestCase):
    """El cuerpo excedido se rechaza antes de la ruta y antes del almacén."""

    def test_el_cuerpo_excedido_se_rechaza_sin_tocar_el_pool(self) -> None:
        jwt = None
        with soporte.app_con(
            **_entorno_local(LATAM_CUERPO_MAXIMO_BYTES=str(soporte.CUERPO_MAXIMO_PRUEBA))
        ) as (app, claves):
            jwt = soporte.token(claves)
            cliente = TestClient(app)
            respuesta = cliente.post(
                AVANZAR,
                content=b"x" * (soporte.CUERPO_MAXIMO_PRUEBA + 1),
                headers={
                    **soporte.cabecera(jwt),
                    "Idempotency-Key": str(uuid.uuid4()),
                    "Origin": soporte.ORIGEN_PERMITIDO,
                },
            )
            pool_creado = getattr(app.state, "pool_db", None)

        self.assertIsNotNone(jwt)
        self.assertEqual(respuesta.status_code, 400, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], "PETICION_INVALIDA")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJE_PETICION_INVALIDA)
        self.assertEqual(
            sobre["error"]["detalle"], {"campo": "cuerpo", "motivo": "demasiado_grande"}
        )
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers.get("x-traza-id"), sobre["meta"]["traza_id"])
        self.assertEqual(
            respuesta.headers.get("access-control-allow-origin"),
            soporte.ORIGEN_PERMITIDO,
        )
        self.assertIsNone(pool_creado, "el rechazo no debe crear el pool")
        self.assertIsNone(os.environ.get("DATABASE_URL"))

    def test_el_cuerpo_excedido_sin_content_length_tambien_se_rechaza(self) -> None:
        """Sin ``Content-Length`` el *streaming* se cuenta y también se corta.

        ``TestClient`` entrega el cuerpo en un solo mensaje, así que el caso se
        ejerce sobre la interfaz ASGI del *middleware* real: el cuerpo llega en
        trozos y el interior de la app nunca se ejecuta.
        """

        import asyncio
        import json

        from app.http_config import LimiteCuerpoMiddleware

        with soporte.app_con(
            **_entorno_local(LATAM_CUERPO_MAXIMO_BYTES=str(soporte.CUERPO_MAXIMO_PRUEBA))
        ) as (app, _claves):
            ejecutadas: list[bool] = []

            async def interior(scope: object, receive: object, send: object) -> None:
                ejecutadas.append(True)

            middleware = LimiteCuerpoMiddleware(
                interior, maximo=soporte.CUERPO_MAXIMO_PRUEBA
            )
            trozos = iter(
                [
                    b"x" * (soporte.CUERPO_MAXIMO_PRUEBA // 2),
                    b"y" * (soporte.CUERPO_MAXIMO_PRUEBA),
                ]
            )

            async def recibir() -> dict[str, object]:
                trozo = next(trozos, None)
                if trozo is None:
                    return {"type": "http.request", "body": b"", "more_body": False}
                return {"type": "http.request", "body": trozo, "more_body": True}

            mensajes: list[dict[str, object]] = []

            async def enviar(mensaje: dict[str, object]) -> None:
                mensajes.append(mensaje)

            alcance = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": AVANZAR,
                "raw_path": AVANZAR.encode("ascii"),
                "query_string": b"",
                "root_path": "",
                "headers": [(b"host", b"testserver")],
                "client": ("127.0.0.1", 1234),
                "server": ("testserver", 80),
                "app": app,
            }
            asyncio.run(middleware(alcance, recibir, enviar))

        inicio = next(m for m in mensajes if m["type"] == "http.response.start")
        self.assertEqual(inicio["status"], 400)
        self.assertEqual(ejecutadas, [], "la ruta interior no debe ejecutarse")
        cuerpo = b"".join(
            m.get("body", b"")
            for m in mensajes
            if m["type"] == "http.response.body"
        )
        sobre = json.loads(cuerpo)
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertEqual(sobre["error"]["codigo"], "PETICION_INVALIDA")
        self.assertEqual(
            sobre["error"]["detalle"],
            {"campo": "cuerpo", "motivo": "demasiado_grande"},
        )

    def test_un_cuerpo_en_el_limite_sigue_llegando_a_la_ruta(self) -> None:
        with soporte.app_con(
            **_entorno_local(LATAM_CUERPO_MAXIMO_BYTES=str(soporte.CUERPO_MAXIMO_PRUEBA))
        ) as (app, claves):
            respuesta = TestClient(app).post(
                AVANZAR,
                content=b"x" * soporte.CUERPO_MAXIMO_PRUEBA,
                headers={
                    **soporte.cabecera(soporte.token(claves)),
                    "Idempotency-Key": str(uuid.uuid4()),
                },
            )
            pool_creado = getattr(app.state, "pool_db", None)

        self.assertEqual(respuesta.status_code, 400, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "PETICION_INVALIDA")
        # La ruta sí se ejecutó: la validación del cuerpo enumera los campos
        # (el cuerpo no era JSON) en lugar de rechazarlo por tamaño.
        self.assertIn("campos", respuesta.json()["error"]["detalle"])
        self.assertIsNone(pool_creado, "la validación ocurre antes del almacén")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ConfiguracionHttpTest(unittest.TestCase):
    """La configuración se lee solo del entorno, con valores por defecto seguros."""

    def test_el_tope_de_cuerpo_por_defecto_es_acotado(self) -> None:
        with soporte.entorno(LATAM_CUERPO_MAXIMO_BYTES=None):
            self.assertEqual(_config_http().cuerpo_maximo_bytes(), 64 * 1024)

    def test_el_tope_de_cuerpo_se_lee_del_entorno(self) -> None:
        with soporte.entorno(LATAM_CUERPO_MAXIMO_BYTES="2048"):
            self.assertEqual(_config_http().cuerpo_maximo_bytes(), 2048)

    def test_un_tope_invalido_o_no_positivo_vuelve_al_defecto(self) -> None:
        for valor in ("0", "-5", "muchos", ""):
            with soporte.entorno(LATAM_CUERPO_MAXIMO_BYTES=valor):
                self.assertEqual(
                    _config_http().cuerpo_maximo_bytes(),
                    64 * 1024,
                    valor,
                )

    def test_solo_se_aceptan_origenes_https_sin_comodin(self) -> None:
        with soporte.entorno(
            LATAM_ORIGENES_PERMITIDOS=(
                " https://web.example , *, http://inseguro.example, "
                "https://otro.example/ "
            )
        ):
            origenes = _config_http().origenes_permitidos()

        self.assertEqual(origenes, ("https://web.example", "https://otro.example"))

    def test_una_lista_vacia_no_habilita_ningun_origen(self) -> None:
        for valor in ("", "   ", None):
            with soporte.entorno(LATAM_ORIGENES_PERMITIDOS=valor):
                self.assertEqual(_config_http().origenes_permitidos(), ())


class StatementTimeoutTest(unittest.TestCase):
    """El pool commiteado acota cada sentencia con un valor documentado."""

    def setUp(self) -> None:
        from app.db import pool

        self.pool = pool

    def test_el_pool_fija_un_statement_timeout_documentado(self) -> None:
        try:
            import psycopg_pool  # noqa: F401
        except ModuleNotFoundError as error:  # pragma: no cover
            self.skipTest(f"falta {error.name}; no se instala nada")

        self.assertEqual(self.pool.TIEMPO_MAXIMO_SENTENCIA_MS, 5000)
        configurado = self.pool.crear_pool("postgresql://u@127.0.0.1:1/db")
        try:
            self.assertIsNone(configurado.kwargs.get("prepare_threshold"))
            self.assertIn(
                f"statement_timeout={self.pool.TIEMPO_MAXIMO_SENTENCIA_MS}",
                configurado.kwargs.get("options", ""),
            )
        finally:
            configurado.close()

    def test_una_sentencia_lenta_se_cancela_en_vez_de_colgar(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "cors_http_pg_local", RAIZ_PRUEBAS / "estado_db" / "pg_local.py"
        )
        if spec is None or spec.loader is None:  # pragma: no cover
            self.skipTest("no se pudo cargar el arnés de Postgres local")
        pg_local: ModuleType = importlib.util.module_from_spec(spec)
        sys.modules["cors_http_pg_local"] = pg_local
        spec.loader.exec_module(pg_local)

        if not pg_local.docker_disponible():
            self.skipTest(
                "sin Docker operativo o sin la imagen local "
                f"{pg_local.IMAGEN}: no se instala nada"
            )

        import psycopg

        postgres = pg_local.PostgresLocal()
        try:
            postgres.iniciar()
            configurado = self.pool.crear_pool(
                postgres.dsn(usuario=pg_local.USUARIO), tiempo_maximo_ms=200
            )
            try:
                configurado.open(wait=True, timeout=10)
                inicio = time.monotonic()
                with self.assertRaises(psycopg.errors.QueryCanceled):
                    with configurado.connection() as conexion:
                        conexion.execute("select pg_sleep(2)")
                transcurrido = time.monotonic() - inicio
            finally:
                configurado.close()
        finally:
            postgres.detener()

        self.assertLess(transcurrido, 2.0, "la sentencia no se canceló a tiempo")


if __name__ == "__main__":
    unittest.main()
