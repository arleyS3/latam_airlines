#!/usr/bin/env python3
"""Pruebas HTTP del avance de simulación (T13 · S3·S5·S8).

Ejercitan la ruta **publicada** ``POST /api/v1/simulacion/avanzar`` (§5.5) con
la app real de ``app.main``, la verificación JWT commiteada de
``app.seguridad`` y un almacén Postgres desechable con ``001``–``004`` y el rol
de acceso no privilegiado ``api_login`` (miembro de ``api_app``).

Reglas que fija esta suite, todas verificables desde HTTP:

- el sobre único de §4.1 con sus cinco claves en orden, ``meta`` de siete
  claves, ``meta.recurso`` ``simulacion.avanzar``, ``meta.origen`` ``postgres``,
  ``meta.corte_utc`` ``null`` (§4.2) y ``datos`` con los ocho campos de §5.5;
- el avance real de un intervalo de 5 minutos con el reloj y
  ``proximo_paso_utc`` leídos de la función commiteada;
- la ruta llama a la **única** entrada de generación
  (``public.avanzar_simulacion_generador``, ``010_generador.sql``): un avance
  manual **inserta filas** nuevas, los contadores ``eventos_generados`` y
  ``alertas_generadas`` igualan esas filas insertadas y las filas de la semilla
  quedan intactas;
- repetición de ``Idempotency-Key`` con el mismo cuerpo: mismo ``datos`` con
  ``idempotente: true`` y sin segunda escritura del reloj; la misma clave con
  otra carga es ``409 CONFLICTO_IDEMPOTENCIA``; el mismo instante expresado en
  otra zona horaria es la misma carga (§5.5, §7.4);
- ``TERMINAL`` congela el reloj: no-op idempotente, ``paso`` sin cambios y
  ``proximo_paso_utc: null``;
- la ruta no escribe la semilla ni ``interno.verdad_simulacion``;
- la matriz de §8: ``pasajero`` y ``presentador`` no avanzan, el ``operador``
  necesita su aeropuerto y un ``sub`` que la base pueda usar como alcance, y
  ninguna petición rechazada escribe ni mueve el reloj;
- validación estricta de ``pasos`` (1–100000, entero), de ``hasta_utc`` (UTC
  con zona) y de ``Idempotency-Key`` (UUID v4 canónico) antes de la base;
- almacén ausente, inalcanzable o con credencial privilegiada dan
  ``503 DEPENDENCIA_NO_DISPONIBLE`` saneado, sin DSN, rol ni nombre de tabla;
- ``POST`` no publica validador de caché (§4.2: ``ETag`` es de ``GET``).

Ejecución (necesita Docker local con la imagen y las dependencias del
servicio; no se instala ni se descarga nada)::

    api/.venv/bin/python -m unittest discover -s api/pruebas/simulacion_http -v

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

P1 = "11111111-1111-4111-8111-111111111111"
OPERADOR = "99999999-9999-4999-8999-999999999999"
PRESENTADOR = "88888888-8888-4888-8888-888888888888"

RUTA = "/api/v1/simulacion/avanzar"
RECURSO = "simulacion.avanzar"
SIMULACION = soporte.SIMULACION
VERSION_DATOS = "semilla-2026-11-18"
CABECERA = "Idempotency-Key"

#: Claves v4 distintas por prueba: la idempotencia es por alcance + clave.
CLAVE_AVANCE = "0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a"
CLAVE_INTERVALO = "6c7d8e9f-0a1b-4c2d-9e3f-4a5b6c7d8e9f"
CLAVE_REPETICION = "5b2f7c1d-9a3e-4c6b-8d0f-2e4a6b8c0d1f"
CLAVE_CONFLICTO = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
CLAVE_TERMINAL = "7c8d9e0f-1a2b-4c3d-9e4f-5a6b7c8d9e0f"
CLAVE_TERMINAL_NOOP = "2f3a4b5c-6d7e-4f8a-9b0c-1d2e3f4a5b6c"
CLAVE_ZONA = "3a4b5c6d-7e8f-4a9b-8c0d-1e2f3a4b5c6d"
CLAVE_MAYUSCULAS = "4b5c6d7e-8f9a-4b0c-9d1e-2f3a4b5c6d7e"
CLAVE_VIVO = "8f9a0b1c-2d3e-4f4a-9b5c-6d7e8f9a0b1c"

#: Nombres y orden de las claves del contrato (§4.1, §4.2, §5.5).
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
    "simulacion_id",
    "paso",
    "reloj_utc",
    "estado",
    "idempotente",
    "eventos_generados",
    "alertas_generadas",
    "proximo_paso_utc",
]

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
    "ERROR_INTERNO": (
        "Ocurrió un error no esperado. Informa el identificador de traza."
    ),
}
ESTADOS = {
    "PETICION_INVALIDA": 400,
    "NO_AUTENTICADO": 401,
    "SIN_PERMISO": 403,
    "CONFLICTO_IDEMPOTENCIA": 409,
    "DEPENDENCIA_NO_DISPONIBLE": 503,
    "ERROR_INTERNO": 500,
}
FECHA_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

#: Aviso fijo de §5.5: las cifras salen del escenario de demostración.
AVISO = {
    "codigo": "EJEMPLO_ILUSTRATIVO",
    "nivel": "info",
    "mensaje": (
        "Cifras del escenario de demostración; no provienen de una ejecución "
        "productiva del simulador."
    ),
}

#: Tablas de la semilla que el avance no puede tocar (§7.4).
TABLAS_SEMILLA = (
    "vuelo",
    "evento_escaneo",
    "alerta",
    "incidencia",
    "caso_busqueda",
    "equipaje",
)
#: Tablas con marca de procedencia (``010``): lo generado sí crece.
TABLAS_GENERADAS = TABLAS_SEMILLA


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
    _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


class BaseSimulacion(unittest.TestCase):
    """Cliente HTTP real por prueba, con su pool y su base scratch propia."""

    #: Base scratch de la clase (se crea en el contenedor desechable).
    BASE_PRUEBA = "latam_sim_http"
    #: Centinela: «usa el DSN de la base de la clase».
    CONTENEDOR = object()

    @classmethod
    def setUpClass(cls) -> None:  # noqa: N802 (API de unittest)
        if _ERROR_ARRANQUE is not None:
            raise RuntimeError(_ERROR_ARRANQUE)
        assert _PG is not None
        try:
            soporte.preparar(_PG, cls.BASE_PRUEBA)
        except Exception as error:  # noqa: BLE001
            raise RuntimeError(str(error)) from None
        cls.dsn_base = _PG.dsn(base=cls.BASE_PRUEBA)

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.base = self.BASE_PRUEBA
        self.dsn = self.dsn_base

    # -- clientes --------------------------------------------------------
    @contextmanager
    def cliente(self, *, dsn: str | None | object = CONTENEDOR) -> Iterator[Any]:
        """App nueva + ``TestClient`` y ``DATABASE_URL`` de la prueba.

        ``dsn`` por defecto es el de la base scratch; ``None`` simula un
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

    # -- credenciales ----------------------------------------------------
    def credencial(
        self, sub: str, rol: str, aeropuerto: str | None = None
    ) -> dict[str, str]:
        return soporte.cabecera(
            soporte.token(CLAVES, sub=sub, rol=rol, aeropuerto=aeropuerto)
        )

    def operador(self, aeropuerto: str = "SCL") -> dict[str, str]:
        return self.credencial(OPERADOR, "operador", aeropuerto)

    def pasajero(self, sub: str = P1) -> dict[str, str]:
        return self.credencial(sub, "pasajero", "SCL")

    def presentador(self) -> dict[str, str]:
        return self.credencial(PRESENTADOR, "presentador")

    def cabeceras(self, clave: str | None, base: dict[str, str]) -> dict[str, str]:
        if clave is None:
            return dict(base)
        return {**base, CABECERA: clave}

    # -- estado del almacén (lectura del propietario, no del API) --------
    def reloj(self) -> dict[str, Any]:
        """Reloj actual de la simulación, leído con la conexión propietaria."""

        fila = self.pg.escalar(
            "select paso, "
            "to_char(reloj_utc at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'), "
            "estado, "
            "to_char(fin_utc at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') "
            f"from public.simulacion where simulacion_id = '{SIMULACION}';",
            base=self.base,
        )
        paso, reloj, estado, fin = fila.split("|")
        return {"paso": int(paso), "reloj": reloj, "estado": estado, "fin": fin}

    def ejecuciones(self) -> int:
        return int(
            self.pg.escalar(
                "select count(*) from public.simulacion_ejecucion;", base=self.base
            )
        )

    def contar(self, tabla: str) -> int:
        nombre = tabla if "." in tabla else f"public.{tabla}"
        return int(self.pg.escalar(f"select count(*) from {nombre};", base=self.base))

    def conteos_semilla(self) -> dict[str, int]:
        """Filas de la semilla y ``interno.verdad_simulacion``: no cambian."""

        conteos = {
            tabla: int(
                self.pg.escalar(
                    f"select count(*) from public.{tabla} "
                    "where origen_generacion = 'SEMILLA';",
                    base=self.base,
                )
            )
            for tabla in TABLAS_SEMILLA
        }
        conteos["interno.verdad_simulacion"] = self.contar("interno.verdad_simulacion")
        return conteos

    def conteos_generados(self) -> dict[str, int]:
        """Filas realmente insertadas por el generador vivo (``010``)."""

        return {
            tabla: int(
                self.pg.escalar(
                    f"select count(*) from public.{tabla} "
                    "where origen_generacion = 'GENERADOR';",
                    base=self.base,
                )
            )
            for tabla in TABLAS_GENERADAS
        }

    def retroceder_reloj_vivo(self, minutos: int = 60) -> None:
        """Reancla la ventana viva del generador hacia atrás (estado desechable).

        La ruta manual no inyecta el reloj (solo una sesión confiable puede), así
        que para observar crecimiento real la prueba mueve el reloj vivo como
        propietario: la siguiente llamada materializa franjas nuevas.
        """

        resultado = self.pg.psql(
            "\n".join([
                "insert into public.generador_estado "
                "(simulacion_id, ancla_utc, reloj_utc, paso)",
                f"select '{SIMULACION}',",
                "       date_bin('5 minutes', now(), "
                "'2000-01-01T00:00:00Z'::timestamptz)",
                f"           - interval '{int(minutos)} minutes',",
                "       date_bin('5 minutes', now(), "
                "'2000-01-01T00:00:00Z'::timestamptz)",
                f"           - interval '{int(minutos)} minutes',",
                "       0",
                "on conflict (simulacion_id) do update",
                "   set ancla_utc = excluded.ancla_utc,",
                "       reloj_utc = excluded.reloj_utc,",
                "       paso = excluded.paso;",
            ]),
            base=self.base,
        )
        if resultado.codigo != 0:
            raise RuntimeError(
                f"no se pudo preparar el reloj vivo: {resultado.error.strip()}"
            )

    # -- aserciones del contrato -----------------------------------------
    def afirmar_sobre(self, respuesta: Any) -> dict[str, Any]:
        """Sobre de éxito de §4.1 con las cinco claves, ``meta`` y ``datos``."""

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        sobre = respuesta.json()
        self.assertEqual(list(sobre), CLAVES_SOBRE)
        self.assertIs(sobre["ok"], True)
        self.assertIsNone(sobre["error"])
        self.assertEqual(sobre["avisos"], [AVISO])
        self.assertEqual(list(sobre["meta"]), CLAVES_META)
        self.assertEqual(sobre["meta"]["api"], "v1")
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["meta"]["origen"], "postgres")
        self.assertEqual(sobre["meta"]["version_datos"], VERSION_DATOS)
        self.assertIsNone(sobre["meta"]["corte_utc"])
        self.assertRegex(sobre["meta"]["generado_en"], FECHA_UTC)
        self.assertRegex(sobre["meta"]["traza_id"], r"^[0-9a-f-]{36}$")
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        self.assertEqual(list(sobre["datos"]), CLAVES_DATOS)
        self.assertEqual(sobre["datos"]["simulacion_id"], SIMULACION)
        self.assertIn(sobre["datos"]["estado"], ("EN_CURSO", "TERMINAL"))
        self.assertIsInstance(sobre["datos"]["paso"], int)
        self.assertRegex(sobre["datos"]["reloj_utc"], FECHA_UTC)
        # §4.2: ``ETag`` es de ``GET``; una mutación no publica validador.
        cabeceras = {clave.lower() for clave in respuesta.headers}
        self.assertNotIn("etag", cabeceras)
        self.assertNotIn("cache-control", cabeceras)
        return sobre

    def afirmar_error(
        self,
        respuesta: Any,
        codigo: str,
        *,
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
        self.assertEqual(sobre["meta"]["recurso"], RECURSO)
        self.assertEqual(sobre["error"]["traza_id"], sobre["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], sobre["meta"]["traza_id"])
        if detalle is not None:
            self.assertEqual(sobre["error"]["detalle"], detalle)
        cabeceras = {clave.lower() for clave in respuesta.headers}
        self.assertNotIn("etag", cabeceras)
        return sobre

    # -- peticiones ------------------------------------------------------
    def avanzar(
        self,
        cliente: Any,
        *,
        clave: str | None = CLAVE_AVANCE,
        cuerpo: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return cliente.post(
            RUTA,
            json={"pasos": 1, "hasta_utc": None} if cuerpo is None else cuerpo,
            headers=self.cabeceras(clave, self.operador() if headers is None else headers),
        )


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AvanceIdempotente(BaseSimulacion):
    """§5.5/§7.4: avance real, repetición por clave y conflicto de carga."""

    BASE_PRUEBA = "latam_sim_avance"

    def test_un_avance_mueve_un_intervalo_y_publica_sus_conteos(self) -> None:
        antes = self.reloj()
        ejecuciones = self.ejecuciones()
        generados = self.conteos_generados()

        with self.cliente() as cliente:
            respuesta = self.avanzar(cliente, clave=CLAVE_INTERVALO)

        sobre = self.afirmar_sobre(respuesta)
        datos = sobre["datos"]
        despues = self.reloj()
        self.assertIs(datos["idempotente"], False)
        self.assertEqual(datos["estado"], "EN_CURSO")
        self.assertEqual(datos["paso"], antes["paso"] + 1)
        self.assertEqual(despues["paso"], datos["paso"])
        self.assertEqual(despues["reloj"], datos["reloj_utc"])
        # Un paso es un intervalo de 5 minutos, recortado por el final (§7.4).
        esperado = min(_instante(antes["reloj"]) + timedelta(minutes=5), _instante(antes["fin"]))
        self.assertEqual(datos["reloj_utc"], _iso(esperado))
        siguiente = min(_instante(datos["reloj_utc"]) + timedelta(minutes=5), _instante(antes["fin"]))
        self.assertEqual(datos["proximo_paso_utc"], _iso(siguiente))
        # Los contadores informan las filas que **esta** llamada insertó.
        tras = self.conteos_generados()
        self.assertEqual(
            datos["eventos_generados"],
            tras["evento_escaneo"] - generados["evento_escaneo"],
        )
        self.assertEqual(
            datos["alertas_generadas"], tras["alerta"] - generados["alerta"]
        )
        self.assertEqual(self.ejecuciones(), ejecuciones + 1)

    def test_repetir_la_clave_devuelve_los_mismos_datos_sin_escribir(self) -> None:
        ejecuciones = self.ejecuciones()
        with self.cliente() as cliente:
            primera = self.avanzar(cliente, clave=CLAVE_REPETICION)
            reloj_1 = self.reloj()
            ejecuciones_1 = self.ejecuciones()
            segunda = self.avanzar(cliente, clave=CLAVE_REPETICION)
            reloj_2 = self.reloj()

        sobre_1 = self.afirmar_sobre(primera)
        sobre_2 = self.afirmar_sobre(segunda)
        self.assertIs(sobre_1["datos"]["idempotente"], False)
        self.assertIs(sobre_2["datos"]["idempotente"], True)
        self.assertEqual(
            {**sobre_2["datos"], "idempotente": False}, sobre_1["datos"]
        )
        # La repetición no vuelve a escribir el reloj ni el registro.
        self.assertEqual(ejecuciones_1, ejecuciones + 1)
        self.assertEqual(reloj_1, reloj_2)
        self.assertEqual(self.ejecuciones(), ejecuciones_1)

    def test_la_misma_clave_con_otra_carga_es_409_sin_escribir(self) -> None:
        with self.cliente() as cliente:
            primera = self.avanzar(cliente, clave=CLAVE_CONFLICTO)
            self.afirmar_sobre(primera)
            reloj_1 = self.reloj()
            ejecuciones_1 = self.ejecuciones()
            conflicto = self.avanzar(
                cliente,
                clave=CLAVE_CONFLICTO,
                cuerpo={"pasos": 2, "hasta_utc": None},
            )

        sobre = self.afirmar_error(
            conflicto,
            "CONFLICTO_IDEMPOTENCIA",
            detalle={"campo": CABECERA, "motivo": "cuerpo_distinto"},
        )
        self.assertNotIn(CLAVE_CONFLICTO, json.dumps(sobre))
        self.assertEqual(self.reloj(), reloj_1)
        self.assertEqual(self.ejecuciones(), ejecuciones_1)

    def test_el_mismo_instante_en_otra_zona_horaria_es_la_misma_carga(self) -> None:
        antes = self.reloj()
        tope = _instante(antes["reloj"]) + timedelta(minutes=10)
        # El contrato exige UTC; la huella es del instante, no del texto.
        en_utc = _iso(tope)
        en_otra_zona = tope.astimezone(timezone(timedelta(hours=2))).isoformat()

        with self.cliente() as cliente:
            primera = self.avanzar(
                cliente,
                clave=CLAVE_ZONA,
                cuerpo={"pasos": 1, "hasta_utc": en_utc},
            )
            segunda = self.avanzar(
                cliente,
                clave=CLAVE_ZONA,
                cuerpo={"pasos": 1, "hasta_utc": en_otra_zona},
            )

        sobre_1 = self.afirmar_sobre(primera)
        sobre_2 = self.afirmar_sobre(segunda)
        self.assertIs(sobre_1["datos"]["idempotente"], False)
        self.assertIs(sobre_2["datos"]["idempotente"], True)
        self.assertEqual(
            {**sobre_2["datos"], "idempotente": False}, sobre_1["datos"]
        )

    def test_la_clave_se_normaliza_a_minusculas(self) -> None:
        with self.cliente() as cliente:
            primera = self.avanzar(
                cliente, clave=CLAVE_MAYUSCULAS.upper()
            )
            segunda = self.avanzar(cliente, clave=CLAVE_MAYUSCULAS)

        sobre_1 = self.afirmar_sobre(primera)
        sobre_2 = self.afirmar_sobre(segunda)
        self.assertIs(sobre_1["datos"]["idempotente"], False)
        self.assertIs(sobre_2["datos"]["idempotente"], True)
        self.assertEqual(sobre_1["datos"]["paso"], sobre_2["datos"]["paso"])

    def test_el_avance_no_escribe_la_semilla_ni_la_verdad(self) -> None:
        antes = self.conteos_semilla()
        with self.cliente() as cliente:
            self.afirmar_sobre(self.avanzar(cliente, clave=CLAVE_AVANCE))
            self.afirmar_sobre(self.avanzar(cliente, clave=CLAVE_AVANCE))
        self.assertEqual(self.conteos_semilla(), antes)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AvanceVivo(BaseSimulacion):
    """§7.4: el avance manual genera operación nueva y la semilla no cambia.

    La ventana viva del generador se reancla una hora atrás como propietario
    (estado operativo desechable, nunca semilla) para que un avance manual
    materialice franjas: vuelos, maletas y sus seis escaneos. Los contadores del
    sobre tienen que igualar las filas realmente insertadas, y los conteos de la
    semilla y de ``interno.verdad_simulacion`` quedan iguales.
    """

    BASE_PRUEBA = "latam_sim_vivo"

    def setUp(self) -> None:
        super().setUp()
        self.retroceder_reloj_vivo()

    def test_un_avance_manual_inserta_filas_y_los_contadores_las_reflejan(
        self,
    ) -> None:
        semilla = self.conteos_semilla()
        generados = self.conteos_generados()

        with self.cliente() as cliente:
            respuesta = self.avanzar(cliente, clave=CLAVE_VIVO)

        sobre = self.afirmar_sobre(respuesta)
        datos = sobre["datos"]
        tras = self.conteos_generados()

        self.assertEqual(
            datos["eventos_generados"],
            tras["evento_escaneo"] - generados["evento_escaneo"],
            "eventos_generados iguala los escaneos insertados por la llamada",
        )
        self.assertEqual(
            datos["alertas_generadas"],
            tras["alerta"] - generados["alerta"],
            "alertas_generadas iguala las alertas insertadas por la llamada",
        )
        self.assertGreater(
            tras["evento_escaneo"],
            generados["evento_escaneo"],
            "el avance manual debía insertar escaneos generados",
        )
        self.assertGreater(datos["eventos_generados"], 0)
        self.assertGreater(tras["equipaje"], generados["equipaje"])
        self.assertGreater(tras["vuelo"], generados["vuelo"])
        self.assertEqual(self.conteos_semilla(), semilla)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Privilegios(BaseSimulacion):
    """§8: la guarda rechaza credenciales y configuraciones privilegiadas.

    Cada caso demuestra una comprobación concreta de la guarda: membresía en
    ``service_role`` (la identidad del planificador) o ``authenticator``, sesión
    dueña de la función del avance, permiso de escritura directa sobre el reloj
    y RLS apagada. Todos fallan cerrados con ``503`` saneado, sin mover el reloj
    ni registrar la clave.
    """

    BASE_PRUEBA = "latam_sim_privilegios"
    SQL_FUNCION = (
        "public.avanzar_simulacion(integer, text, text, text, timestamptz)"
    )

    @classmethod
    def setUpClass(cls) -> None:  # noqa: N802 (API de unittest)
        super().setUpClass()
        roles = _PG.psql(
            """
            do $$
            begin
                if not exists (select 1 from pg_roles where rolname = 'service_role') then
                    create role service_role nologin bypassrls;
                end if;
                if not exists (select 1 from pg_roles where rolname = 'cron_login') then
                    create role cron_login login;
                end if;
                if not exists (select 1 from pg_roles where rolname = 'authenticator') then
                    create role authenticator nologin;
                end if;
                if not exists (select 1 from pg_roles where rolname = 'authenticator_login') then
                    create role authenticator_login login;
                end if;
                if not exists (select 1 from pg_roles where rolname = 'dueno_login') then
                    create role dueno_login login;
                end if;
            end $$
            ;
            grant api_app to cron_login, authenticator_login, dueno_login;
            grant service_role to cron_login;
            grant authenticator to authenticator_login;
            grant create on schema public to dueno_login;
            """,
            base=cls.BASE_PRUEBA,
        )
        if roles.codigo != 0:
            raise RuntimeError(f"no se crearon los roles: {roles.error.strip()}")

    def _rechazo_saneado(self, dsn: str) -> None:
        reloj = self.reloj()
        ejecuciones = self.ejecuciones()
        with self.cliente(dsn=dsn) as cliente:
            respuesta = self.avanzar(cliente)

        self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE")
        for secreto in ("api_app", "service_role", "authenticator", "superuser"):
            self.assertNotIn(secreto, respuesta.text)
        self.assertEqual(self.reloj(), reloj)
        self.assertEqual(self.ejecuciones(), ejecuciones)

    def test_una_sesion_del_planificador_es_503(self) -> None:
        # ``cron_login`` disfruta de ``api_app`` pero también de ``service_role``
        # (§7.4): no es la credencial del API.
        self._rechazo_saneado(self.pg.dsn(usuario="cron_login", base=self.base))

    def test_una_sesion_de_postgrest_es_503(self) -> None:
        self._rechazo_saneado(
            self.pg.dsn(usuario="authenticator_login", base=self.base)
        )

    def test_una_sesion_duena_de_la_funcion_es_503(self) -> None:
        cambio = self.pg.psql(
            f"alter function {self.SQL_FUNCION} owner to dueno_login;",
            base=self.base,
        )
        self.assertEqual(cambio.codigo, 0, cambio.error)
        try:
            self._rechazo_saneado(self.pg.dsn(usuario="dueno_login", base=self.base))
        finally:
            devuelto = self.pg.psql(
                f"alter function {self.SQL_FUNCION} owner to postgres;", base=self.base
            )
            self.assertEqual(devuelto.codigo, 0, devuelto.error)

    def test_un_permiso_de_escritura_directa_es_503(self) -> None:
        permiso = self.pg.psql(
            "grant update on public.simulacion to api_app;", base=self.base
        )
        self.assertEqual(permiso.codigo, 0, permiso.error)
        try:
            self._rechazo_saneado(self.dsn)
        finally:
            retirado = self.pg.psql(
                "revoke update on public.simulacion from api_app;", base=self.base
            )
            self.assertEqual(retirado.codigo, 0, retirado.error)

    def test_rls_apagada_es_503(self) -> None:
        apagada = self.pg.psql(
            "alter table public.simulacion disable row level security;",
            base=self.base,
        )
        self.assertEqual(apagada.codigo, 0, apagada.error)
        try:
            self._rechazo_saneado(self.dsn)
        finally:
            encendida = self.pg.psql(
                "alter table public.simulacion enable row level security;",
                base=self.base,
            )
            self.assertEqual(encendida.codigo, 0, encendida.error)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class SimulacionNoInicializada(BaseSimulacion):
    """§4.3/§7.4: un reloj sin inicializar es ``500`` saneado, no un 4xx.

    Corresponde a ``LAT03`` (``api/datos/SIMULACION.md`` §9) y a ``LAT04``/
    ``LAT05``: la simulación debe estar inicializada antes de atender, y eso es
    un fallo de operación, no de la petición. La respuesta no revela el estado
    del motor, la tabla ni el SQL.
    """

    BASE_PRUEBA = "latam_sim_sin_reloj"

    @classmethod
    def setUpClass(cls) -> None:  # noqa: N802 (API de unittest)
        super().setUpClass()
        # El reloj de demostración es estado mutable (no semilla): se retira
        # solo en esta base scratch para ejercitar el estado documentado.
        borrado = _PG.psql(
            "delete from public.simulacion where simulacion_id = 'SIM-PILOTO-2026';",
            base=cls.BASE_PRUEBA,
        )
        if borrado.codigo != 0:
            raise RuntimeError(f"no se pudo preparar LAT03: {borrado.error.strip()}")

    def test_un_reloj_sin_inicializar_es_500_saneado(self) -> None:
        with self.cliente() as cliente:
            respuesta = self.avanzar(cliente)

        self.afirmar_error(respuesta, "ERROR_INTERNO", detalle={})
        for secreto in ("LAT03", "avanzar_simulacion", "psycopg", "public."):
            self.assertNotIn(secreto, respuesta.text)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Terminal(BaseSimulacion):
    """§5.5: al llegar al final el reloj se congela y las llamadas son no-ops."""

    BASE_PRUEBA = "latam_sim_terminal"

    def test_el_estado_terminal_congela_el_reloj(self) -> None:
        antes = self.reloj()
        ejecuciones = self.ejecuciones()

        with self.cliente() as cliente:
            llegada = self.avanzar(
                cliente,
                clave=CLAVE_TERMINAL,
                cuerpo={"pasos": 100000, "hasta_utc": None},
            )
            terminal = self.reloj()
            segunda = self.avanzar(
                cliente,
                clave=CLAVE_TERMINAL_NOOP,
                cuerpo={"pasos": 1, "hasta_utc": None},
            )
            tras_segunda = self.reloj()
            tercera = self.avanzar(
                cliente,
                clave=CLAVE_TERMINAL_NOOP,
                cuerpo={"pasos": 1, "hasta_utc": None},
            )

        sobre_llegada = self.afirmar_sobre(llegada)
        self.assertIs(sobre_llegada["datos"]["idempotente"], False)
        self.assertEqual(sobre_llegada["datos"]["estado"], "TERMINAL")
        self.assertEqual(sobre_llegada["datos"]["reloj_utc"], antes["fin"])
        self.assertEqual(sobre_llegada["datos"]["paso"], terminal["paso"])
        self.assertGreater(terminal["paso"], antes["paso"])
        self.assertIsNone(sobre_llegada["datos"]["proximo_paso_utc"])

        sobre_segunda = self.afirmar_sobre(segunda)
        self.assertIs(sobre_segunda["datos"]["idempotente"], True)
        self.assertEqual(sobre_segunda["datos"]["estado"], "TERMINAL")
        self.assertEqual(sobre_segunda["datos"]["paso"], terminal["paso"])
        self.assertEqual(sobre_segunda["datos"]["reloj_utc"], terminal["reloj"])
        self.assertEqual(sobre_segunda["datos"]["eventos_generados"], 0)
        self.assertEqual(sobre_segunda["datos"]["alertas_generadas"], 0)
        self.assertIsNone(sobre_segunda["datos"]["proximo_paso_utc"])
        self.assertEqual(tras_segunda, terminal)

        sobre_tercera = self.afirmar_sobre(tercera)
        self.assertIs(sobre_tercera["datos"]["idempotente"], True)
        self.assertEqual(sobre_tercera["datos"], sobre_segunda["datos"])
        self.assertEqual(self.reloj(), terminal)
        # Las dos llamadas nuevas registraron su clave, sin mover el reloj.
        self.assertEqual(self.ejecuciones(), ejecuciones + 2)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class AutenticacionYAlcance(BaseSimulacion):
    """§8: identidad y rol de operador antes de la base, sin ninguna escritura."""

    BASE_PRUEBA = "latam_sim_lectura"

    def test_sin_token_es_401_sin_escribir(self) -> None:
        reloj = self.reloj()
        ejecuciones = self.ejecuciones()
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.post(
                RUTA,
                json={"pasos": 1, "hasta_utc": None},
                headers={CABECERA: CLAVE_AVANCE},
            )

        self.afirmar_error(respuesta, "NO_AUTENTICADO")
        self.assertEqual(self.reloj(), reloj)
        self.assertEqual(self.ejecuciones(), ejecuciones)

    def test_la_autenticacion_precede_a_la_validacion(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = cliente.post(
                RUTA,
                json={"pasos": 0, "hasta_utc": "no-es-fecha"},
                headers={CABECERA: "no-es-uuid"},
            )

        self.afirmar_error(respuesta, "NO_AUTENTICADO")

    def test_pasajero_y_presentador_no_avanzan(self) -> None:
        reloj = self.reloj()
        ejecuciones = self.ejecuciones()
        with self.cliente(dsn=None) as cliente:
            pasajero = self.avanzar(cliente, headers=self.pasajero())
            presentador = self.avanzar(cliente, headers=self.presentador())

        self.afirmar_error(pasajero, "SIN_PERMISO", detalle={"rol": "pasajero"})
        self.afirmar_error(presentador, "SIN_PERMISO", detalle={"rol": "presentador"})
        self.assertEqual(self.reloj(), reloj)
        self.assertEqual(self.ejecuciones(), ejecuciones)

    def test_el_operador_sin_aeropuerto_no_avanza(self) -> None:
        reloj = self.reloj()
        with self.cliente(dsn=None) as cliente:
            respuesta = self.avanzar(
                cliente, headers=self.credencial(OPERADOR, "operador")
            )

        self.afirmar_error(respuesta, "SIN_PERMISO", detalle={"rol": "operador"})
        self.assertEqual(self.reloj(), reloj)

    def test_un_sub_que_no_es_uuid_no_avanza(self) -> None:
        reloj = self.reloj()
        ejecuciones = self.ejecuciones()
        with self.cliente() as cliente:
            respuesta = self.avanzar(
                cliente,
                headers=self.credencial("no-es-un-uuid", "operador", "SCL"),
            )

        self.afirmar_error(respuesta, "SIN_PERMISO", detalle={"rol": "operador"})
        self.assertEqual(self.reloj(), reloj)
        self.assertEqual(self.ejecuciones(), ejecuciones)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ValidacionDeEntrada(BaseSimulacion):
    """§5.5: ``pasos``, ``hasta_utc`` e ``Idempotency-Key`` antes de la base."""

    BASE_PRUEBA = "latam_sim_lectura"

    def _antes(self) -> tuple[dict[str, Any], int]:
        return self.reloj(), self.ejecuciones()

    def _sin_escrituras(
        self,
        respuesta: Any,
        codigo: str,
        antes: tuple[dict[str, Any], int],
    ) -> dict[str, Any]:
        sobre = self.afirmar_error(respuesta, codigo)
        self.assertEqual((self.reloj(), self.ejecuciones()), antes)
        return sobre

    def test_sin_idempotency_key_es_400(self) -> None:
        antes = self._antes()
        with self.cliente(dsn=None) as cliente:
            respuesta = self.avanzar(cliente, clave=None)

        sobre = self._sin_escrituras(respuesta, "PETICION_INVALIDA", antes)
        self.assertTrue(sobre["error"]["detalle"])

    def test_una_clave_que_no_es_uuid_es_400(self) -> None:
        antes = self._antes()
        with self.cliente(dsn=None) as cliente:
            respuesta = self.avanzar(cliente, clave="no-es-uuid")

        sobre = self._sin_escrituras(respuesta, "PETICION_INVALIDA", antes)
        self.assertEqual(
            sobre["error"]["detalle"],
            {"campo": CABECERA, "motivo": "no_es_uuid"},
        )
        self.assertNotIn("no-es-uuid", respuesta.text)

    def test_una_clave_que_no_es_v4_es_400(self) -> None:
        # UUID válido, pero de versión 1: §5.5 exige v4.
        clave_v1 = "0d1f6a3c-2b64-1f08-8e15-93c2f0b6d47a"
        antes = self._antes()
        with self.cliente(dsn=None) as cliente:
            respuesta = self.avanzar(cliente, clave=clave_v1)

        sobre = self._sin_escrituras(respuesta, "PETICION_INVALIDA", antes)
        self.assertEqual(
            sobre["error"]["detalle"],
            {"campo": CABECERA, "motivo": "no_es_uuid_v4"},
        )
        self.assertNotIn(clave_v1, respuesta.text)

    def test_pasos_fuera_del_rango_o_de_tipo_es_400(self) -> None:
        casos = (
            {"pasos": 0, "hasta_utc": None},
            {"pasos": 100001, "hasta_utc": None},
            {"pasos": 1.5, "hasta_utc": None},
            {"pasos": "1", "hasta_utc": None},
            {"pasos": True, "hasta_utc": None},
        )
        for cuerpo in casos:
            antes = self._antes()
            with self.subTest(cuerpo=cuerpo), self.cliente(dsn=None) as cliente:
                respuesta = self.avanzar(cliente, cuerpo=cuerpo)
            sobre = self._sin_escrituras(respuesta, "PETICION_INVALIDA", antes)
            self.assertTrue(
                any(
                    "pasos" in campo["campo"]
                    for campo in sobre["error"]["detalle"]["campos"]
                ),
                sobre["error"]["detalle"],
            )

    def test_hasta_utc_sin_zona_o_mal_formado_es_400(self) -> None:
        for hasta in ("2026-07-01T00:00:00", "no-es-fecha", "2026-07-01"):
            antes = self._antes()
            with self.subTest(hasta=hasta), self.cliente(dsn=None) as cliente:
                respuesta = self.avanzar(
                    cliente, cuerpo={"pasos": 1, "hasta_utc": hasta}
                )
            sobre = self._sin_escrituras(respuesta, "PETICION_INVALIDA", antes)
            self.assertTrue(
                any(
                    "hasta_utc" in campo["campo"]
                    for campo in sobre["error"]["detalle"]["campos"]
                ),
                sobre["error"]["detalle"],
            )

    def test_una_clave_de_mas_en_el_cuerpo_es_400(self) -> None:
        antes = self._antes()
        with self.cliente(dsn=None) as cliente:
            respuesta = self.avanzar(
                cliente, cuerpo={"pasos": 1, "hasta_utc": None, "origen": "CRON"}
            )

        self._sin_escrituras(respuesta, "PETICION_INVALIDA", antes)

    def test_un_tope_anterior_al_reloj_es_400_mapeado(self) -> None:
        antes = self.reloj()
        ejecuciones = self.ejecuciones()
        tope = _instante(antes["reloj"]) - timedelta(minutes=30)

        with self.cliente() as cliente:
            respuesta = self.avanzar(
                cliente, cuerpo={"pasos": 1, "hasta_utc": _iso(tope)}
            )

        sobre = self.afirmar_error(
            respuesta,
            "PETICION_INVALIDA",
            detalle={"campo": "hasta_utc", "motivo": "anterior_al_reloj"},
        )
        # El error del motor no se publica: ni SQL, ni `LAT02`, ni relojes.
        self.assertNotIn("LAT02", respuesta.text)
        self.assertNotIn(antes["reloj"], respuesta.text)
        self.assertEqual(self.reloj(), antes)
        self.assertEqual(self.ejecuciones(), ejecuciones)


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class Dependencia(BaseSimulacion):
    """Despliegue sin almacén o con credencial privilegiada: 503 saneado (§4.3)."""

    BASE_PRUEBA = "latam_sim_lectura"

    def test_sin_database_url_es_503_saneado(self) -> None:
        with self.cliente(dsn=None) as cliente:
            respuesta = self.avanzar(cliente)

        sobre = self.afirmar_error(
            respuesta,
            "DEPENDENCIA_NO_DISPONIBLE",
            detalle={"ruta": RUTA},
        )
        self.assertNotIn("DATABASE_URL", json.dumps(sobre))
        self.assertNotIn("api_login", json.dumps(sobre))

    def test_un_dsn_inalcanzable_es_503_saneado(self) -> None:
        dsn = (
            "host=127.0.0.1 port=1 dbname=latam_sim_lectura "
            "user=api_login connect_timeout=2"
        )
        with self.cliente(dsn=dsn) as cliente:
            respuesta = self.avanzar(cliente)

        self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE")
        for secreto in ("127.0.0.1", "api_login", "latam_sim_lectura", "port=1"):
            self.assertNotIn(secreto, respuesta.text)

    def test_una_credencial_privilegiada_es_503(self) -> None:
        # El rol propietario del contenedor no es un login del API (§8): la
        # guarda del repositorio falla cerrada antes de ejecutar la función.
        with self.cliente(dsn=self.pg.dsn(usuario="postgres", base=self.base)) as cliente:
            respuesta = self.avanzar(cliente)

        self.afirmar_error(respuesta, "DEPENDENCIA_NO_DISPONIBLE")
        for secreto in ("postgres", "superuser", "bypassrls", "avanzar_simulacion"):
            self.assertNotIn(secreto, respuesta.text)


if __name__ == "__main__":
    unittest.main()
