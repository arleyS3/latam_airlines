#!/usr/bin/env python3
"""Métricas publicadas del modelo predictivo (T25 · S7·S8).

Ejercita con la app **real** de ``app.main`` y un Postgres 16 desechable la
capacidad de lectura que esta unidad agrega: ``GET /api/v1/modelo/metricas``,
servida desde la auditoría ``public.metricas_modelo`` de
``012_metricas_modelo.sql`` y desde la única función acotada
``public.metricas_modelo_ultimas()``.

Reglas que fija la suite, todas verificables desde HTTP y desde la base:

- sin ninguna publicación la ruta responde ``404 NO_ENCONTRADO`` con el sobre
  único, **sin** ``ETag`` y sin inventar métricas;
- tras registrar la fila de auditoría (el mismo código que usa
  ``api/ml/publicar.py``) la ruta devuelve **únicamente** las métricas del lote
  publicado: modelo, versión, umbral, partición, tamaños de las tres
  particiones, F2 y AP de validación, puntajes publicados, evidencias
  registradas, ``calculado_en`` del servidor y la bandera
  ``puntajes_legibles``;
- repetir el registro del **mismo** lote no duplica la fila ni cambia
  ``calculado_en`` (``ON CONFLICT DO NOTHING`` sobre
  ``(modelo, version_modelo, particion, umbral)``);
- ``operador`` y ``presentador`` leen; ``pasajero`` recibe ``403 SIN_PERMISO``
  **antes** de abrir conexión y la función acotada le devuelve ``NULL`` por
  ausencia de privilegio (no es un oráculo de existencia);
- la respuesta no lleva datos por fila: ni ``equipaje_id``/``vuelo_id``, ni
  puntajes, ni umbrales de maletas, ni marcas internas;
- ``ETag``/``304`` hace el viaje de ida y vuelta con el mismo ``ETag``,
  ``X-Traza-Id`` y sin cuerpo;
- la bandera coincide con la evidencia real: es ``true`` cuando el escenario
  tiene puntaje publicado con evidencia observada y una alerta visible al
  corte, y ``false`` cuando el almacén no tiene la tabla del puntaje;
- la auditoría es de solo anexado, ``calculado_en`` lo fija el servidor, RLS
  está activa y ``api_app`` no tiene privilegios de tabla (solo ``EXECUTE``
  sobre la función).

La base del corte la aporta ``pruebas/rampa_http`` + ``pruebas/rampa_db`` y la
de esta unidad agrega ``012_metricas_modelo.sql``. Sin red, sin credenciales y
sin instalar nada: si Docker o la imagen local no están, la prueba se omite con
motivo explícito.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/modelo_http -v
"""

from __future__ import annotations

import io
import os
import sys
import time
import unittest
from contextlib import redirect_stderr
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

import importlib.util

_ESPECIFICACION = importlib.util.spec_from_file_location(
    "modelo_http_soporte", Path(__file__).resolve().parent / "soporte.py"
)
if _ESPECIFICACION is None or _ESPECIFICACION.loader is None:  # pragma: no cover
    raise ImportError("no se pudo cargar el soporte de modelo_http")
soporte = importlib.util.module_from_spec(_ESPECIFICACION)
sys.modules["modelo_http_soporte"] = soporte
_ESPECIFICACION.loader.exec_module(soporte)

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi.testclient import TestClient

    from app.contrato import PREFIJO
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

RUTA = f"{PREFIJO}/modelo/metricas"
RECURSO = "modelo.metricas"
VERSION_DATOS = "semilla-2026-11-18"
CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
CLAVES_DATOS = [
    "modelo",
    "version_modelo",
    "umbral",
    "particion",
    "filas_entrenamiento",
    "filas_validacion",
    "filas_prueba",
    "f2_validacion",
    "ap_validacion",
    "puntajes_publicados",
    "evidencias_registradas",
    "calculado_en",
    "puntajes_legibles",
]
#: Claves que jamás pueden viajar en ``datos``: son datos por fila (por maleta).
CLAVES_PROHIBIDAS = (
    "equipaje_id",
    "vuelo_id",
    "alerta_id",
    "puntajes",
    "supera_umbral",
    "txid_insercion",
    "observado_en",
    "disponible_desde",
)
MENSAJE_NO_ENCONTRADO = "No existe el recurso solicitado."


def _silencio() -> Any:
    """Silencia el mensaje de uso de argparse: la prueba mira el código, no el texto."""

    return redirect_stderr(io.StringIO())
MENSAJE_SIN_PERMISO = "Tu rol no permite esta operación sobre este recurso."

#: Sujetos sintéticos; la base solo usa el ``sub`` como principal del límite.
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"
PASAJERO = "77777777-7777-4777-8777-777777777777"


class _Identidades:
    """Ayudantes de identidad compartidos; no es una prueba por sí mismo."""

    CLAVES: Any = None

    def _token(self, rol: str, aeropuerto: str | None = None) -> str:
        sub = {
            "operador": OPERADOR,
            "presentador": PRESENTADOR,
            "pasajero": PASAJERO,
        }[rol]
        return soporte.token(
            self.CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto
        )

    def _claims(self, rol: str, aeropuerto: str | None = None) -> dict[str, Any]:
        app_metadata: dict[str, str] = {"rol": rol}
        if aeropuerto is not None:
            app_metadata["aeropuerto"] = aeropuerto
        sub = {
            "operador": OPERADOR,
            "presentador": PRESENTADOR,
            "pasajero": PASAJERO,
        }[rol]
        return {"sub": sub, "app_metadata": app_metadata}


class ContratoSinBase(unittest.TestCase, _Identidades):
    """Pruebas de contrato que no abren base ni Docker."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.CLAVES = soporte.autenticacion.Claves()

    @contextmanager
    def cliente_sin_base(self) -> Iterator[Any]:
        """App real con el ``DATABASE_URL`` retirado del entorno."""

        previo = os.environ.pop("DATABASE_URL", None)
        try:
            app = soporte.crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is not None:
                os.environ["DATABASE_URL"] = previo

    def test_la_ruta_publica_bearer_y_limite_en_el_openapi(self) -> None:
        # PRESERVE del contrato: toda ruta protegida declara el esquema y el 429.
        app = soporte.crear_app(self.CLAVES)
        documento = TestClient(app).get(f"{PREFIJO}/openapi.json").json()

        operacion = documento["paths"][RUTA]["get"]
        self.assertEqual(operacion["security"], [{"SupabaseJwt": []}])
        self.assertIn("429", operacion["responses"])
        self.assertIn("Sobre_MetricasModelo_", documento["components"]["schemas"])

    def test_sin_token_responde_401_sin_base(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(RUTA)

        self.assertEqual(respuesta.status_code, 401)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertEqual(sobre["error"]["codigo"], "NO_AUTENTICADO")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)

    def test_el_pasajero_recibe_403_sin_abrir_conexion(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(
                RUTA, headers={"Authorization": f"Bearer {self._token('pasajero')}"}
            )

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(sobre["error"]["codigo"], "SIN_PERMISO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJE_SIN_PERMISO)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})

    def test_los_flags_del_publicador_son_excluyentes(self) -> None:
        parser = soporte.publicar.construir_parser()

        # La auditoría es opt-in: sin la bandera, el publicador no la registra.
        self.assertIs(parser.parse_args([]).metricas, False)
        self.assertIs(parser.parse_args(["--metricas"]).metricas, True)
        # La escapatoria explícita deja el paso fuera sin tocar la base.
        self.assertIs(parser.parse_args(["--sin-metricas"]).metricas, False)
        with self.assertRaises(SystemExit) as rechazo, _silencio():
            parser.parse_args(["--metricas", "--sin-metricas"])
        self.assertEqual(rechazo.exception.code, 2)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class _ConBase(unittest.TestCase, _Identidades):
    """Postgres desechable del corte más ``012``, compartido por las clases.

    No declara pruebas propias: las clases concretas las agregan sobre el mismo
    almacén.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.CLAVES = soporte.autenticacion.Claves()
        cls.PG = soporte.PostgresLocal()
        cls.PG.iniciar()
        try:
            soporte.preparar(cls.PG)
            soporte.preparar_riesgo(cls.PG)
        except Exception:
            cls.PG.detener()
            raise

    @classmethod
    def tearDownClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        cls.PG.detener()

    @contextmanager
    def cliente(self, base: str | None = None) -> Iterator[Any]:
        """App real con el ``DATABASE_URL`` de la base indicada (§8)."""

        previo = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = self.PG.dsn(base=base or soporte.BASE)
        try:
            app = soporte.crear_app(self.CLAVES)
            with TestClient(app) as cliente:
                yield cliente
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo

    # -- lecturas del contrato -------------------------------------------
    def afirmar_sobre_de_exito(self, respuesta: Any) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["avisos"], [])
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertEqual(sobre["meta"]["version_datos"], VERSION_DATOS)
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(list(sobre["datos"]), CLAVES_DATOS)
        return sobre

@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class MetricasHttp(_ConBase):
    """Base del corte con ``012``: publicar, leer y revalidar la auditoría."""

    # -- camino vacío ----------------------------------------------------
    def test_sin_publicaciones_responde_404_sin_etag(self) -> None:
        base = soporte.crear_base_vacia(self.PG)

        with self.cliente(base) as cliente:
            respuesta = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('operador', 'SCL')}"},
            )

        self.assertEqual(respuesta.status_code, 404, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], False)
        self.assertIsNone(sobre["datos"])
        self.assertEqual(sobre["error"]["codigo"], "NO_ENCONTRADO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJE_NO_ENCONTRADO)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})

    def test_la_migracion_es_independiente_de_las_demas_unidades(self) -> None:
        # La base no tiene ``alerta`` (003) ni las tablas del puntaje (005/007):
        # la lectura funciona igual y la bandera falla cerrada en ``false``.
        base = soporte.crear_base_minima(self.PG)
        self.assertTrue(
            soporte.registrar(
                self.PG, soporte.metricas(version="v-independiente-1"), base
            )
        )

        datos = soporte.leer_funcion(
            self.PG, self._claims("operador", "SCL"), base
        )

        self.assertEqual(datos["version_modelo"], "v-independiente-1")
        self.assertIs(datos["puntajes_legibles"], False)

    # -- lectura de la auditoría -----------------------------------------
    def test_tras_publicar_devuelve_las_metricas_del_lote(self) -> None:
        fila = soporte.metricas(version="v-lectura-1", umbral=-0.123456)
        self.assertTrue(soporte.registrar(self.PG, fila, soporte.BASE))

        with self.cliente() as cliente:
            respuesta = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('operador', 'SCL')}"},
            )

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.assertEqual(datos["modelo"], soporte.MODELO_RIESGO)
        self.assertEqual(datos["version_modelo"], "v-lectura-1")
        self.assertEqual(datos["particion"], soporte.publicar.PARTICION)
        self.assertAlmostEqual(datos["umbral"], -0.123456, places=6)
        self.assertEqual(datos["filas_entrenamiento"], 120)
        self.assertEqual(datos["filas_validacion"], 40)
        self.assertEqual(datos["filas_prueba"], 16)
        self.assertAlmostEqual(datos["f2_validacion"], 0.712345, places=6)
        self.assertAlmostEqual(datos["ap_validacion"], 0.54321, places=6)
        self.assertEqual(datos["puntajes_publicados"], 16)
        self.assertEqual(datos["evidencias_registradas"], 16)
        self.assertRegex(datos["calculado_en"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        # Sin la tabla del puntaje en esta base, no hay puntaje legible.
        self.assertIs(datos["puntajes_legibles"], False)

    def test_repetir_la_publicacion_no_duplica_la_fila(self) -> None:
        fila = soporte.metricas(version="v-idempotente-1")

        self.assertTrue(soporte.registrar(self.PG, fila, soporte.BASE))
        primera = soporte.leer_funcion(
            self.PG, self._claims("presentador"), soporte.BASE
        )
        self.assertFalse(soporte.registrar(self.PG, fila, soporte.BASE))
        segunda = soporte.leer_funcion(
            self.PG, self._claims("presentador"), soporte.BASE
        )

        self.assertEqual(
            int(
                self.PG.escalar(
                    "select count(*) from public.metricas_modelo "
                    "where version_modelo = 'v-idempotente-1'",
                    base=soporte.BASE,
                )
            ),
            1,
        )
        # La repetición no reescribe la auditoría: el instante no cambia.
        self.assertEqual(primera, segunda)

    def test_devuelve_el_ultimo_lote_publicado(self) -> None:
        base = soporte.crear_base_vacia(self.PG)
        soporte.registrar(self.PG, soporte.metricas(version="v-primero-1"), base)
        # La auditoría ordena por ``calculado_en`` (``now()`` de la transacción):
        # una transacción posterior tiene un instante posterior.
        time.sleep(0.02)
        soporte.registrar(self.PG, soporte.metricas(version="v-segundo-1"), base)

        datos = soporte.leer_funcion(
            self.PG, self._claims("presentador"), base
        )

        self.assertEqual(datos["version_modelo"], "v-segundo-1")
        self.assertEqual(
            int(
                self.PG.escalar(
                    "select count(*) from public.metricas_modelo", base=base
                )
            ),
            2,
        )

    def test_operador_y_presentador_leen_la_auditoria(self) -> None:
        soporte.registrar(self.PG, soporte.metricas(version="v-roles-1"), soporte.BASE)

        with self.cliente() as cliente:
            operador = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('operador', 'SCL')}"},
            )
            presentador = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('presentador')}"},
            )

        for respuesta in (operador, presentador):
            with self.subTest(estado=respuesta.status_code):
                self.afirmar_sobre_de_exito(respuesta)

    def test_el_pasajero_no_lee_por_ausencia_de_privilegio(self) -> None:
        soporte.registrar(self.PG, soporte.metricas(version="v-pasajero-1"), soporte.BASE)

        with self.cliente() as cliente:
            respuesta = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('pasajero')}"},
            )

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "SIN_PERMISO")
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        # La función acotada también falla cerrada sin los claims de lectura.
        self.assertIsNone(
            soporte.leer_funcion(
                self.PG, self._claims("pasajero"), soporte.BASE
            )
        )

    def test_no_publica_datos_por_fila(self) -> None:
        soporte.registrar(self.PG, soporte.metricas(version="v-sin-filas-1"), soporte.BASE)

        with self.cliente() as cliente:
            respuesta = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('operador', 'SCL')}"},
            )

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        for clave in CLAVES_PROHIBIDAS:
            with self.subTest(clave=clave):
                self.assertNotIn(f'"{clave}"', respuesta.text)
                self.assertNotIn(clave, datos)
        # Ni identificadores por fila ni el umbral de una maleta: el umbral que
        # viaja es el del lote publicado, una sola vez.
        for prefijo in ("BAG-", "VUE-", "ALT-"):
            self.assertNotIn(prefijo, respuesta.text)
        self.assertEqual(respuesta.text.count('"umbral"'), 1)

    def test_etag_ida_y_vuelta(self) -> None:
        soporte.registrar(self.PG, soporte.metricas(version="v-etag-1"), soporte.BASE)
        cabecera = {"Authorization": f"Bearer {self._token('operador', 'SCL')}"}

        with self.cliente() as cliente:
            primera = cliente.get(RUTA, headers=cabecera)
            validador = primera.headers.get("etag")
            segunda = cliente.get(
                RUTA, headers={**cabecera, "If-None-Match": validador or ""}
            )

        self.afirmar_sobre_de_exito(primera)
        self.assertTrue(validador, "la lectura autorizada no publicó ETag")
        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        self.assertEqual(segunda.headers.get("etag"), validador)
        self.assertTrue(segunda.headers.get("x-traza-id"))
        self.assertIn("private", segunda.headers.get("cache-control", ""))

    # -- invariantes del almacén -----------------------------------------
    def test_la_auditoria_es_solo_anexado_y_con_instante_del_servidor(self) -> None:
        declarado = "2000-01-01T00:00:00Z"
        insertado = self.PG.psql(
            "insert into public.metricas_modelo (modelo, version_modelo, umbral, "
            "particion, filas_entrenamiento, filas_validacion, filas_prueba, "
            "f2_validacion, ap_validacion, puntajes_publicados, "
            "evidencias_registradas, calculado_en) values "
            f"('{soporte.MODELO_RIESGO}', 'v-instante-1', 0.5, 'prueba', "
            f"48, 16, 16, 0.7, 0.5, 16, 16, '{declarado}');",
            base=soporte.BASE,
        )
        self.assertEqual(insertado.codigo, 0, insertado.error)

        self.assertNotEqual(
            self.PG.escalar(
                "select to_char(calculado_en at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') from public.metricas_modelo "
                "where version_modelo = 'v-instante-1'",
                base=soporte.BASE,
            ),
            declarado,
            "calculado_en lo fija el servidor, no el escritor",
        )
        for sentencia in (
            "update public.metricas_modelo set umbral = 0 "
            "where version_modelo = 'v-instante-1';",
            "delete from public.metricas_modelo where version_modelo = 'v-instante-1';",
        ):
            with self.subTest(sentencia=sentencia):
                resultado = self.PG.psql(
                    "\\set VERBOSITY verbose\nbegin;\n"
                    + sentencia
                    + "\nrollback;",
                    base=soporte.BASE,
                )
                self.assertNotEqual(resultado.codigo, 0)
                self.assertIn("23514", resultado.error)

    def test_rls_activa_y_api_app_solo_ejecuta_el_lector(self) -> None:
        self.assertEqual(
            self.PG.escalar(
                "select relrowsecurity from pg_class c "
                "join pg_namespace n on n.oid = c.relnamespace "
                "where n.nspname = 'public' and c.relname = 'metricas_modelo'",
                base=soporte.BASE,
            ),
            "t",
        )
        for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            with self.subTest(privilegio=privilegio):
                self.assertEqual(
                    self.PG.escalar(
                        "select has_table_privilege('api_app', "
                        f"'public.metricas_modelo', '{privilegio}')",
                        base=soporte.BASE,
                    ),
                    "f",
                )
        self.assertEqual(
            self.PG.escalar(
                "select has_function_privilege('api_app', "
                "'public.metricas_modelo_ultimas()', 'EXECUTE')",
                base=soporte.BASE,
            ),
            "t",
        )
        self.assertEqual(
            self.PG.escalar(
                "select has_function_privilege('api_app', "
                "'public.metricas_modelo_solo_anexa()', 'EXECUTE')",
                base=soporte.BASE,
            ),
            "f",
        )

@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class PuntajesLegibles(_ConBase):
    """La bandera refleja la evidencia real de publicación del puntaje."""

    def test_la_bandera_es_verdadera_con_puntaje_publicado_y_alerta_al_corte(
        self,
    ) -> None:
        lote = soporte.publicar.Lote(
            modelo=soporte.MODELO_RIESGO,
            version_modelo=soporte.VERSION_RIESGO,
            umbral=soporte.UMBRAL_RIESGO,
            puntajes=(),
            filas_entrenamiento=120,
            filas_validacion=40,
            filas_prueba=16,
            f2_validacion=0.712345,
            ap_validacion=0.54321,
        )
        fila = soporte.metricas_del_lote(self.PG, lote, soporte.BASE_RIESGO)
        # Los conteos salen del almacén, no de una declaración del lote.
        self.assertEqual(fila.puntajes_publicados, 1)
        self.assertEqual(fila.evidencias_registradas, 1)
        self.assertTrue(soporte.registrar(self.PG, fila, soporte.BASE_RIESGO))

        with self.cliente(soporte.BASE_RIESGO) as cliente:
            respuesta = cliente.get(
                RUTA,
                headers={"Authorization": f"Bearer {self._token('operador', 'LIM')}"},
            )

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.assertIs(datos["puntajes_legibles"], True)
        self.assertEqual(datos["version_modelo"], soporte.VERSION_RIESGO)

        # Paridad con el lector acotado ya commiteado: la alerta sintética
        # observada resuelve la variante disponible para su operador (§5.4).
        variante = soporte.leer_riesgo(
            self.PG,
            soporte.ALERTA_OBSERVADA,
            self._claims("operador", "LIM"),
            soporte.BASE_RIESGO,
        )
        self.assertIsNotNone(variante)
        self.assertIs(variante["disponible"], True)
        # Sin dato por fila tampoco en esta base.
        for prefijo in ("BAG-", "VUE-", "ALT-"):
            self.assertNotIn(prefijo, respuesta.text)


if __name__ == "__main__":
    unittest.main()
