#!/usr/bin/env python3
"""Perfil retrospectivo por vuelo (T26 · S7).

Ejercita con la app **real** de ``app.main`` y un Postgres 16 desechable las dos
piezas de la unidad:

- ``GET /api/v1/vuelos/{vuelo_id}/perfil``, servida desde el único lector
  acotado ``public.perfil_vuelo_de(text)`` de ``013_perfil_vuelo.sql``;
- ``api/ml/cargar_perfiles.py``, el cargador del CSV que exporta
  ``api/ml/kmeans.py``.

Reglas que fija la suite, todas verificables desde HTTP, desde la CLI y desde la
base:

- un almacén sin perfiles responde ``404 NO_ENCONTRADO`` con el sobre único,
  **sin** ``ETag`` y sin inventar datos;
- un vuelo sin perfil y un vuelo inexistente producen **el mismo** ``404``: la
  ruta no es un oráculo de existencia;
- tras cargar el CSV el perfil es visible para ``operador`` y ``presentador``,
  con los únicos campos del contrato y el aviso que documenta que es
  retrospectivo y **no** un puntaje de riesgo;
- ``pasajero`` recibe ``403 SIN_PERMISO`` **antes** de abrir conexión y el
  lector acotado le devuelve ``NULL`` (falla cerrado, no sondea existencia);
- repetir la carga del mismo archivo no inserta nada (``ON CONFLICT DO
  NOTHING``) y un vuelo fuera del catálogo **falla el archivo completo**: no hay
  carga parcial silenciosa;
- ``ETag``/``304`` hace el viaje de ida y vuelta con el mismo valor y sin
  cuerpo;
- la respuesta de un vuelo no filtra el perfil de ningún otro vuelo;
- la tabla ``interno.perfil_vuelo`` es de solo anexado, ``calculado_en`` lo fija
  el servidor, ``api_app`` no tiene privilegios de tabla y solo ejecuta el
  lector.

La base del corte la aporta ``pruebas/rampa_http`` + ``pruebas/rampa_db`` y esta
unidad agrega ``013_perfil_vuelo.sql``. Sin red, sin credenciales y sin instalar
nada: si Docker o la imagen local no están, la prueba se omite con motivo
explícito.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/perfiles_http -v
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

_ESPECIFICACION = importlib.util.spec_from_file_location(
    "perfiles_http_soporte", Path(__file__).resolve().parent / "soporte.py"
)
if _ESPECIFICACION is None or _ESPECIFICACION.loader is None:  # pragma: no cover
    raise ImportError("no se pudo cargar el soporte de perfiles_http")
soporte = importlib.util.module_from_spec(_ESPECIFICACION)
sys.modules["perfiles_http_soporte"] = soporte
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

RUTA = f"{PREFIJO}/vuelos/{{vuelo_id}}/perfil"
RECURSO = "vuelos.perfil"
VERSION_DATOS = "semilla-2026-11-18"
CLAVES_SOBRE = ["ok", "datos", "error", "meta", "avisos"]
CLAVES_DATOS = [
    "vuelo_id",
    "perfil",
    "etiqueta",
    "silueta",
    "version_modelo",
    "lote",
    "calculado_en",
]
#: Claves que jamás pueden viajar en ``datos``: esto no es un puntaje de riesgo.
CLAVES_PROHIBIDAS = ("riesgo", "puntaje", "procedencia", "supera_umbral")
MENSAJE_NO_ENCONTRADO = "No existe el recurso solicitado."
MENSAJE_SIN_PERMISO = "Tu rol no permite esta operación sobre este recurso."
#: Aviso que documenta el alcance retrospectivo del recurso (§6.1).
AVISO_RETROSPECTIVO = "PERFIL_RETROSPECTIVO"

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
        return soporte.token(self.CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)

    def _cabecera(self, rol: str, aeropuerto: str | None = None) -> dict[str, str]:
        return soporte.cabecera(self._token(rol, aeropuerto))


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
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

    def test_la_ruta_publica_bearer_limite_y_tipo_en_el_openapi(self) -> None:
        app = soporte.crear_app(self.CLAVES)
        documento = TestClient(app).get(f"{PREFIJO}/openapi.json").json()

        operacion = documento["paths"][RUTA]["get"]
        self.assertEqual(operacion["security"], [{"SupabaseJwt": []}])
        self.assertIn("429", operacion["responses"])
        self.assertIn("404", operacion["responses"])
        self.assertIn("Sobre_PerfilVuelo_", documento["components"]["schemas"])
        # El contrato documenta el alcance retrospectivo, no un puntaje de riesgo.
        descripcion = operacion["description"].lower()
        self.assertIn("retrospectiv", descripcion)
        self.assertIn("no es un puntaje de riesgo", descripcion)

    def test_sin_token_responde_401_sin_base(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(RUTA.replace("{vuelo_id}", "VUE-0001"))

        self.assertEqual(respuesta.status_code, 401)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertEqual(sobre["error"]["codigo"], "NO_AUTENTICADO")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)

    def test_el_pasajero_recibe_403_sin_abrir_conexion(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(
                RUTA.replace("{vuelo_id}", "VUE-0001"),
                headers=self._cabecera("pasajero"),
            )

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(sobre["error"]["codigo"], "SIN_PERMISO")
        self.assertEqual(sobre["error"]["mensaje"], MENSAJE_SIN_PERMISO)
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})

    def test_un_vuelo_fuera_de_formato_es_peticion_invalida(self) -> None:
        with self.cliente_sin_base() as cliente:
            respuesta = cliente.get(
                RUTA.replace("{vuelo_id}", "VUELO-1"),
                headers=self._cabecera("operador", "SCL"),
            )

        self.assertIn(respuesta.status_code, (400, 422), respuesta.text)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class _ConBase(unittest.TestCase, _Identidades):
    """Postgres desechable del corte más ``013``, compartido por las clases."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.CLAVES = soporte.autenticacion.Claves()
        cls.PG = soporte.PostgresLocal()
        cls.PG.iniciar()
        cls.TEMPORAL = soporte.directorio_temporal()
        try:
            soporte.preparar(cls.PG)
        except Exception:
            cls.PG.detener()
            raise

    @classmethod
    def tearDownClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        cls.PG.detener()
        # El directorio temporal es del sistema, nunca del árbol de trabajo, y
        # la prueba elimina solo lo que ella misma creó.
        shutil.rmtree(cls.TEMPORAL, ignore_errors=True)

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

    def afirmar_sobre_de_exito(self, respuesta: Any) -> dict[str, Any]:
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertEqual(sobre["meta"]["version_datos"], VERSION_DATOS)
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertEqual(list(sobre["datos"]), CLAVES_DATOS)
        # El aviso documenta en el propio cuerpo que el recurso es retrospectivo.
        self.assertEqual(len(sobre["avisos"]), 1)
        self.assertEqual(sobre["avisos"][0]["codigo"], AVISO_RETROSPECTIVO)
        self.assertEqual(sobre["avisos"][0]["nivel"], "info")
        return sobre

    def cargar_filas(self, nombre: str, filas: list[dict[str, str]], base: str | None = None):
        """Escribe el CSV en el directorio temporal y lo carga con la CLI real."""

        ruta = soporte.escribir_csv(self.TEMPORAL / f"{nombre}.csv", filas)
        return soporte.cargar(ruta, dsn=soporte.dsn_publicador(self.PG, base or soporte.BASE))


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class PerfilHttp(_ConBase):
    """Lectura del perfil retrospectivo por HTTP, con perfiles ya cargados."""

    CON_PERFIL = soporte.VUELOS_ESCENARIO[0]
    OTRO_CON_PERFIL = soporte.VUELOS_ESCENARIO[1]

    @classmethod
    def setUpClass(cls) -> None:  # noqa: N802 (gancho de unittest)
        super().setUpClass()
        cls.CARGA = soporte.cargar(
            soporte.escribir_csv(
                cls.TEMPORAL / "escenario.csv",
                [
                    # Un archivo es un solo lote: comparte k, silueta y protocolo.
                    soporte.perfil(cls.CON_PERFIL, perfil=1, cluster=0, silueta=0.612345),
                    soporte.perfil(
                        cls.OTRO_CON_PERFIL,
                        perfil=3,
                        cluster=2,
                        etiqueta="tiempo_medio_faja_min por debajo de la media",
                        silueta=0.612345,
                    ),
                ],
            ),
            dsn=soporte.dsn_publicador(cls.PG),
        )

    def test_el_escenario_de_la_clase_se_cargo(self) -> None:
        self.assertEqual(self.CARGA.returncode, 0, self.CARGA.stderr)
        self.assertEqual(soporte.contar_perfiles(self.PG), 2)

    def test_sin_perfiles_responde_404_sin_etag(self) -> None:
        base = soporte.crear_base_vacia(self.PG)
        soporte.sembrar_vuelo(self.PG, self.CON_PERFIL, base)

        with self.cliente(base) as cliente:
            respuesta = cliente.get(
                RUTA.replace("{vuelo_id}", self.CON_PERFIL),
                headers=self._cabecera("operador", "SCL"),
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

    def test_operador_y_presentador_leen_el_perfil_cargado(self) -> None:
        with self.cliente() as cliente:
            operador = cliente.get(
                RUTA.replace("{vuelo_id}", self.CON_PERFIL),
                headers=self._cabecera("operador", "SCL"),
            )
            presentador = cliente.get(
                RUTA.replace("{vuelo_id}", self.CON_PERFIL),
                headers=self._cabecera("presentador"),
            )

        for respuesta in (operador, presentador):
            with self.subTest(estado=respuesta.status_code):
                datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
                self.assertEqual(datos["vuelo_id"], self.CON_PERFIL)
                self.assertEqual(datos["perfil"], 1)
                self.assertEqual(
                    datos["etiqueta"], "retraso_salida_min por encima de la media"
                )
                self.assertAlmostEqual(datos["silueta"], 0.612345, places=6)
                self.assertEqual(
                    datos["version_modelo"],
                    "kmeans++/semilla42/n_init50/sklearn1.9.1",
                )
                self.assertRegex(datos["lote"], r"^kmeans-[0-9a-f]{16}$")
                self.assertRegex(
                    datos["calculado_en"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
                )

    def test_vuelo_sin_perfil_y_vuelo_inexistente_son_indistinguibles(self) -> None:
        with self.cliente() as cliente:
            sin_perfil = cliente.get(
                RUTA.replace("{vuelo_id}", soporte.VUELO_SIN_PERFIL),
                headers=self._cabecera("operador", "SCL"),
            )
            inexistente = cliente.get(
                RUTA.replace("{vuelo_id}", soporte.VUELO_DESCONOCIDO),
                headers=self._cabecera("operador", "SCL"),
            )

        self.assertEqual(sin_perfil.status_code, 404, sin_perfil.text)
        self.assertEqual(inexistente.status_code, 404, inexistente.text)
        volatile = ("traza_id", "generado_en")
        primero = sin_perfil.json()
        segundo = inexistente.json()
        for sobre in (primero, segundo):
            sobre["meta"].pop("traza_id")
            sobre["meta"].pop("generado_en")
            sobre["error"].pop("traza_id")
        self.assertEqual(primero, segundo)
        self.assertEqual(inexistente.json()["error"]["mensaje"], MENSAJE_NO_ENCONTRADO)

    def test_el_pasajero_no_lee_por_ausencia_de_privilegio(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                RUTA.replace("{vuelo_id}", self.CON_PERFIL),
                headers=self._cabecera("pasajero"),
            )

        self.assertEqual(respuesta.status_code, 403, respuesta.text)
        self.assertEqual(respuesta.json()["error"]["codigo"], "SIN_PERMISO")
        self.assertNotIn("etag", {clave.lower() for clave in respuesta.headers})
        self.assertIsNone(
            soporte.leer_perfil(
                self.PG, self.CON_PERFIL, soporte.claims("pasajero")
            )
        )
        self.assertIsNone(soporte.leer_perfil(self.PG, self.CON_PERFIL, {}))

    def test_etag_ida_y_vuelta(self) -> None:
        cabecera = self._cabecera("operador", "SCL")
        url = RUTA.replace("{vuelo_id}", self.CON_PERFIL)

        with self.cliente() as cliente:
            primera = cliente.get(url, headers=cabecera)
            validador = primera.headers.get("etag")
            segunda = cliente.get(url, headers={**cabecera, "If-None-Match": validador or ""})

        self.afirmar_sobre_de_exito(primera)
        self.assertTrue(validador, "la lectura autorizada no publicó ETag")
        self.assertEqual(segunda.status_code, 304, segunda.text)
        self.assertEqual(segunda.content, b"")
        self.assertEqual(segunda.headers.get("etag"), validador)
        self.assertTrue(segunda.headers.get("x-traza-id"))
        self.assertIn("private", segunda.headers.get("cache-control", ""))

    def test_no_filtra_el_perfil_de_otros_vuelos(self) -> None:
        with self.cliente() as cliente:
            respuesta = cliente.get(
                RUTA.replace("{vuelo_id}", self.CON_PERFIL),
                headers=self._cabecera("operador", "SCL"),
            )

        datos = self.afirmar_sobre_de_exito(respuesta)["datos"]
        self.assertEqual(datos["vuelo_id"], self.CON_PERFIL)
        self.assertNotIn(self.OTRO_CON_PERFIL, respuesta.text)
        for clave in CLAVES_PROHIBIDAS:
            with self.subTest(clave=clave):
                self.assertNotIn(clave, datos)
        # El vuelo ajeno tiene perfil, pero solo se lee pidiéndolo por su id.
        ajeno = soporte.leer_perfil(self.PG, self.OTRO_CON_PERFIL, soporte.claims("presentador"))
        self.assertEqual(ajeno["vuelo_id"], self.OTRO_CON_PERFIL)
        self.assertEqual(ajeno["perfil"], 3)
        self.assertIsNone(
            soporte.leer_perfil(self.PG, soporte.VUELO_SIN_PERFIL, soporte.claims("presentador"))
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class CargadorYAlmacen(_ConBase):
    """Carga idempotente, archivo completo y guardas del almacén."""

    def test_carga_repetida_no_inserta_nada(self) -> None:
        vuelo = soporte.VUELOS_ESCENARIO[2]
        filas = [soporte.perfil(vuelo)]
        antes = soporte.contar_perfiles(self.PG)

        primera = self.cargar_filas("idempotente", filas)
        despues_primera = soporte.contar_perfiles(self.PG)
        segunda = self.cargar_filas("idempotente", filas)
        despues_segunda = soporte.contar_perfiles(self.PG)

        self.assertEqual(primera.returncode, 0, primera.stderr)
        self.assertEqual(soporte.resumen(primera)["insertados"], 1)
        self.assertEqual(despues_primera, antes + 1)
        self.assertEqual(segunda.returncode, 0, segunda.stderr)
        self.assertEqual(soporte.resumen(segunda)["insertados"], 0)
        self.assertEqual(despues_segunda, despues_primera)
        # El lote identifica el contenido del archivo: la repetición no lo cambia.
        self.assertEqual(soporte.resumen(primera)["lote"], soporte.resumen(segunda)["lote"])
        self.assertRegex(soporte.resumen(primera)["lote"], r"^kmeans-[0-9a-f]{16}$")
        self.assertEqual(soporte.perfil_guardado(self.PG, vuelo)[0], vuelo)

    def test_un_vuelo_fuera_del_catalogo_falla_el_archivo_completo(self) -> None:
        validos = soporte.VUELOS_ESCENARIO[3:5]
        antes = soporte.contar_perfiles(self.PG)
        proceso = self.cargar_filas(
            "desconocido",
            [
                soporte.perfil(validos[0], perfil=2, cluster=1),
                soporte.perfil(soporte.VUELO_DESCONOCIDO, perfil=1, cluster=0),
                soporte.perfil(validos[1], perfil=4, cluster=3),
            ],
        )

        self.assertEqual(proceso.returncode, 2, proceso.stdout)
        self.assertEqual(proceso.stdout, "", "un archivo inválido no publica plan parcial")
        self.assertIn(soporte.VUELO_DESCONOCIDO, proceso.stderr)
        # Ninguna carga parcial silenciosa: las filas válidas del mismo archivo
        # tampoco se insertan.
        self.assertEqual(soporte.contar_perfiles(self.PG), antes)
        self.assertEqual(soporte.perfil_guardado(self.PG, validos[0]), [])

    def test_el_lote_seco_no_escribe(self) -> None:
        vuelo = soporte.VUELOS_ESCENARIO[5]
        ruta = soporte.escribir_csv(
            self.TEMPORAL / "seco.csv", [soporte.perfil(vuelo)]
        )
        antes = soporte.contar_perfiles(self.PG)

        proceso = soporte.cargar(ruta, seco=True)

        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        plan = soporte.resumen(proceso)
        self.assertEqual(plan["modo"], "seco")
        self.assertEqual(plan["filas_validas"], 1)
        self.assertEqual(plan["escrituras"], 0)
        self.assertIsNone(plan["insertados"])
        self.assertRegex(plan["lote"], r"^kmeans-[0-9a-f]{16}$")
        self.assertEqual(soporte.contar_perfiles(self.PG), antes)

    def test_rechaza_un_archivo_dentro_de_datasets(self) -> None:
        proceso = soporte.cargar(
            soporte.RAIZ_REPO / "datasets" / "derivados" / "perfil_vuelo.csv",
            dsn=soporte.dsn_publicador(self.PG),
        )

        self.assertEqual(proceso.returncode, 2, proceso.stdout)
        self.assertIn("datasets", proceso.stderr)

    def test_el_dsn_solo_se_acepta_por_entorno(self) -> None:
        ruta = soporte.escribir_csv(
            self.TEMPORAL / "dsn.csv", [soporte.perfil(soporte.VUELOS_ESCENARIO[6])]
        )

        sin_entorno = soporte.cargar(ruta)
        por_argumento = soporte.cargar(
            ruta, extra=("--dsn", soporte.dsn_publicador(self.PG))
        )

        self.assertEqual(sin_entorno.returncode, 3, sin_entorno.stdout)
        self.assertIn(soporte.VARIABLE_DSN, sin_entorno.stderr)
        self.assertEqual(por_argumento.returncode, 2, por_argumento.stdout)

    def test_la_migracion_es_independiente_y_el_lector_falla_cerrado(self) -> None:
        base = soporte.crear_base_independiente(self.PG)
        vuelo = soporte.VUELOS_ESCENARIO[7]
        soporte.sembrar_vuelo(self.PG, vuelo, base)
        carga = soporte.cargar(
            soporte.escribir_csv(self.TEMPORAL / "minima.csv", [soporte.perfil(vuelo)]),
            dsn=soporte.dsn_publicador(self.PG, base),
        )
        self.assertEqual(carga.returncode, 0, carga.stderr)

        self.assertEqual(
            soporte.leer_perfil(self.PG, vuelo, soporte.claims("operador", "SCL"), base)[
                "vuelo_id"
            ],
            vuelo,
        )
        self.assertIsNone(soporte.leer_perfil(self.PG, vuelo, soporte.claims("pasajero"), base))
        self.assertIsNone(soporte.leer_perfil(self.PG, soporte.VUELO_DESCONOCIDO, soporte.claims("operador", "SCL"), base))

    def test_la_tabla_es_solo_anexado_y_el_lector_es_la_unica_capacidad(self) -> None:
        declarado = "2000-01-01T00:00:00Z"
        vuelo = soporte.VUELOS_ESCENARIO[8]
        insertado = self.PG.psql(
            "insert into interno.perfil_vuelo (vuelo_id, perfil, etiqueta, silueta, "
            "version_modelo, lote, calculado_en) values "
            f"('{vuelo}', 2, 'etiqueta de prueba', 0.5, 'v1', 'lote-prueba', "
            f"'{declarado}');"
        )
        self.assertEqual(insertado.codigo, 0, insertado.error)

        self.assertNotEqual(
            self.PG.escalar(
                "select to_char(calculado_en at time zone 'UTC', "
                "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') from interno.perfil_vuelo "
                f"where vuelo_id = '{vuelo}'"
            ),
            declarado,
            "calculado_en lo fija el servidor, no el escritor",
        )
        for sentencia in (
            f"update interno.perfil_vuelo set perfil = 1 where vuelo_id = '{vuelo}';",
            f"delete from interno.perfil_vuelo where vuelo_id = '{vuelo}';",
        ):
            with self.subTest(sentencia=sentencia):
                resultado = self.PG.psql(
                    "\\set VERBOSITY verbose\nbegin;\n" + sentencia + "\nrollback;"
                )
                self.assertNotEqual(resultado.codigo, 0)
                self.assertIn("23514", resultado.error)

        self.assertEqual(
            self.PG.escalar(
                "select relrowsecurity from pg_class c "
                "join pg_namespace n on n.oid = c.relnamespace "
                "where n.nspname = 'interno' and c.relname = 'perfil_vuelo'"
            ),
            "t",
        )
        for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            with self.subTest(privilegio=privilegio):
                self.assertEqual(
                    self.PG.escalar(
                        "select has_table_privilege('api_app', "
                        f"'interno.perfil_vuelo', '{privilegio}')"
                    ),
                    "f",
                )
        self.assertEqual(
            self.PG.escalar(
                "select has_function_privilege('api_app', "
                "'public.perfil_vuelo_de(text)', 'EXECUTE')"
            ),
            "t",
        )
        self.assertEqual(
            self.PG.escalar(
                "select has_function_privilege('api_app', "
                "'interno.perfil_vuelo_solo_anexa()', 'EXECUTE')"
            ),
            "f",
        )
        # Un vuelo desconocido no deja insertar un perfil: la FK es real.
        colgado = self.PG.psql(
            "insert into interno.perfil_vuelo (vuelo_id, perfil, etiqueta, silueta, "
            "version_modelo, lote, calculado_en) values "
            f"('{soporte.VUELO_DESCONOCIDO}', 1, 'x', 0.1, 'v1', 'lote-prueba', now());"
        )
        self.assertNotEqual(colgado.codigo, 0)


if __name__ == "__main__":
    unittest.main()
