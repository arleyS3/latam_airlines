#!/usr/bin/env python3
"""Pruebas de comportamiento de la idempotencia de mutaciones ``POST`` (T10 · S3).

Cubren la regla de mutaciones de ``AGENT.md`` §4.2 («``POST`` exige header
``Idempotency-Key`` (UUID). Repetir la clave devuelve el mismo ``datos`` con
``datos.idempotente = true``; ``meta`` no cambia de forma») y las reglas de
``§5.5`` («repetición de ``Idempotency-Key``: mismo ``datos`` con
``idempotente: true``, no vuelve a escribir»; «clave con cuerpo distinto:
``CONFLICTO_IDEMPOTENCIA`` (409)»):

- la cabecera es obligatoria y debe ser un UUID en forma canónica; ausente,
  vacía o con otra forma ⇒ ``400 PETICION_INVALIDA`` con el mensaje exacto del
  catálogo de §4.3, sin ejecutar la mutación ni escribir en el almacén;
- la clave se normaliza a su forma canónica en minúsculas y el alcance del
  almacén incluye **principal autenticado + recurso + clave**, nunca solo la
  clave ni nada deducido de la petición sin validar;
- la **huella** del cuerpo es canónica: no depende del orden de las claves ni
  de que el cuerpo llegue como modelo o como diccionario, y cambia con
  cualquier diferencia de contenido;
- la primera petición ejecuta la mutación y publica ``datos.idempotente =
  false``; repetir la misma clave con el mismo cuerpo **no vuelve a ejecutar**
  y publica el mismo ``datos`` con ``idempotente = true`` y la ``meta`` con las
  mismas siete claves y los mismos valores semánticos;
- la misma clave con un cuerpo distinto ⇒ ``409 CONFLICTO_IDEMPOTENCIA`` con el
  mensaje exacto de §4.3, sin ejecutar la mutación y sin tocar el registro;
- **la llamada no puede ejecutar nada antes de que el almacén haya excluido a
  las peticiones concurrentes de la misma clave**: el reclamo, el llamado y la
  persistencia son una sola operación del almacén. Dos peticiones solapadas con
  la misma clave ejecutan el llamado **una sola vez** y la perdedora recibe la
  repetición o el conflicto, según su cuerpo;
- un fallo del llamado o de la persistencia **no queda cacheado**: el reclamo
  se revierte, el almacén no guarda nada y un reintento con la misma clave
  vuelve a ejecutar;
- el error nunca devuelve el valor de la cabecera ni el cuerpo recibido, ni
  trazas, SQL o nombres de tabla en ``error.detalle``.

Las pruebas montan su **propio router en su propia app** (``crear_app_prueba``)
con un almacén **en memoria** que implementa el mismo contrato atómico que el
adaptador real (candado por clave, llamado dentro del reclamo, sin persistir
nada si algo falla): el módulo es puro, no abre base de datos ni lee el
entorno, y ``app/main.py`` no gana rutas de prueba.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/contrato -v

Si el intérprete no tiene las dependencias del servicio, las pruebas se omiten
con motivo explícito: no se descarga ni se instala nada.
"""

from __future__ import annotations

import sys
import threading
import time
import unittest
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

#: UUID v4 de la cabecera; la misma clave con otra caja debe ser la misma clave.
CLAVE = "0d1f6a3c-9b2e-4c7d-8a51-3f6e2b9d4c10"
CABECERA = "Idempotency-Key"
#: Principal autenticado: lo decide la guarda de la ruta, no la petición.
PRINCIPAL = "USR-000123"
PRINCIPAL_AJENO = "USR-000456"
RUTA = "/prueba-mutacion"
RUTA_OTRO_RECURSO = "/prueba-otro-recurso"
RUTA_CONTROL = "/prueba-control"
RECURSO = "simulacion.prueba"
RECURSO_OTRO = "copiloto.prueba"
ORIGEN = "postgres"
VERSION_DATOS = "semilla-2026-11-18"
RELOJ = "2026-07-02T00:40:00Z"
#: Cuerpo de la primera petición; el segundo solapamiento cambia ``pasos``.
CUERPO = {"pasos": 1, "hasta_utc": None}
OTRO_CUERPO = {"pasos": 2, "hasta_utc": None}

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
#: Mensajes exactos de ``AGENT.md`` §4.3 que esta unidad publica.
MENSAJE_PETICION_INVALIDA = (
    "La petición no cumple el contrato: revisa los campos indicados en detalle."
)
MENSAJE_CONFLICTO = "La clave de idempotencia ya se usó con otra carga."
MENSAJE_ERROR_INTERNO = "Ocurrió un error no esperado. Informa el identificador de traza."
#: Detalle exacto por causa: campo del contrato y motivo, nunca el valor recibido.
DETALLE_AUSENTE = {"campo": CABECERA, "motivo": "ausente"}
DETALLE_NO_UUID = {"campo": CABECERA, "motivo": "no_es_uuid"}
DETALLE_CONFLICTO = {"campo": CABECERA, "motivo": "cuerpo_distinto"}
#: Espera máxima de las pruebas con hilos: una prueba nunca se cuelga.
ESPERA_MAXIMA = 10.0

try:  # pragma: no cover - depende del intérprete que ejecuta la prueba
    from fastapi import FastAPI, Request, Response
    from fastapi.testclient import TestClient
    from pydantic import BaseModel, ConfigDict

    MOTIVO_OMISION = ""
except ModuleNotFoundError as error:  # pragma: no cover
    FastAPI = None  # type: ignore[assignment]
    Request = None  # type: ignore[assignment]
    Response = None  # type: ignore[assignment]
    TestClient = None  # type: ignore[assignment]
    BaseModel = object  # type: ignore[assignment,misc]
    ConfigDict = None  # type: ignore[assignment]
    MOTIVO_OMISION = (
        f"falta una dependencia del servicio ({error.name}); "
        "las pruebas se omiten sin instalar nada"
    )


class CuerpoDePrueba(BaseModel):
    """Cuerpo de la mutación de prueba, con la forma de §5.5.

    Va en el módulo y no dentro de ``crear_app_prueba`` porque las anotaciones
    son cadenas (``from __future__ import annotations``) y FastAPI las resuelve
    contra los globales del módulo: una clase local se leería como un
    parámetro de consulta en vez de como el cuerpo de la petición.
    """

    model_config = ConfigDict(extra="forbid")

    pasos: int = 1
    hasta_utc: str | None = None


class AlmacenEnMemoria:
    """Almacén de la prueba: un diccionario con el contrato atómico del real.

    ``ejecutar_una_vez`` reclama la clave de almacén con un candado por clave:

    - si el registro ya existe, devuelve el previo **sin llamar** al llamado;
    - si no existe, llama al llamado **una sola vez** con el reclamo tomado y
      persiste el registro que devuelve;
    - si el llamado o la persistencia fallan, no guarda nada, libera el reclamo
      y propaga la excepción: el fallo no queda cacheado.

    ``entradas`` cuenta las peticiones que llegaron a la operación (también las
    que esperan el reclamo) y ``fallos_de_persistencia`` simula un fallo de
    escritura sin dejar rastro. No hay base de datos, red ni entorno.
    """

    def __init__(self) -> None:
        self.registros: dict[str, Any] = {}
        self.entradas = 0
        self.fallos_de_persistencia = 0
        self._candados: dict[str, Any] = {}
        self._catalogo_de_candados = threading.Lock()

    def _candado(self, clave: str) -> Any:
        with self._catalogo_de_candados:
            return self._candados.setdefault(clave, threading.Lock())

    def ejecutar_una_vez(self, clave: str, ejecutar: Any) -> Any:
        from app.contrato.idempotencia import ResultadoDeIdempotencia

        with self._catalogo_de_candados:
            self.entradas += 1

        with self._candado(clave):
            previo = self.registros.get(clave)
            if previo is not None:
                return ResultadoDeIdempotencia(registro=previo, repetido=True)

            registro = ejecutar()
            if self.fallos_de_persistencia:
                self.fallos_de_persistencia -= 1
                raise RuntimeError(
                    "fallo de persistencia simulado: public.simulacion_ejecucion"
                )
            self.registros[clave] = registro
            return ResultadoDeIdempotencia(registro=registro, repetido=False)

    # --- utilidades de la prueba -----------------------------------------

    def registro(self) -> Any:
        """El único registro guardado; falla si hay cero o más de uno."""

        if len(self.registros) != 1:
            raise AssertionError(f"se esperaba un registro: {self.registros}")
        return next(iter(self.registros.values()))

    def claves(self) -> set[str]:
        return set(self.registros)


@dataclass
class Contexto:
    """Estado observable de la app de prueba: almacén, principal y contadores."""

    almacen: Any
    principal: str = PRINCIPAL
    ejecuciones: int = 0
    falla_el_llamado: bool = False
    al_ejecutar: Any = field(default=None)
    datos: Any = None

    def ejecutar(self) -> dict[str, Any]:
        """Llamado de la mutación: cuenta la ejecución y aplica los ganchos.

        Con ``datos`` devuelve ese diccionario tal cual, para las pruebas que
        necesitan contenedores anidados y conservan la referencia del objeto
        que produjo la mutación.
        """

        self.ejecuciones += 1
        if self.al_ejecutar is not None:
            self.al_ejecutar()
        if self.falla_el_llamado:
            raise RuntimeError("fallo del llamado simulado: public.equipaje")
        if self.datos is not None:
            return self.datos
        return datos_de_prueba(self.ejecuciones)


def peticion(metodo: str = "POST", **cabeceras: str) -> Any:
    """``Request`` mínima para probar el ayudante sin pasar por HTTP."""

    return Request(
        {
            "type": "http",
            "method": metodo,
            "path": f"/api/v1{RUTA}",
            "query_string": b"",
            "headers": [
                (nombre.replace("_", "-").lower().encode(), valor.encode())
                for nombre, valor in cabeceras.items()
            ],
        }
    )


def datos_de_prueba(paso: int) -> dict[str, Any]:
    """``datos`` de la mutación de prueba, con el indicador declarado (§4.2)."""

    return {
        "simulacion_id": "SIM-PILOTO-2026",
        "paso": paso,
        "reloj_utc": RELOJ,
        "estado": "EN_CURSO",
        "idempotente": False,
    }


def datos_anidados() -> dict[str, Any]:
    """``datos`` con contenedores mutables anidados (listas y diccionarios).

    Sirve para detectar instantáneas superficiales: mutar la lista o el
    diccionario interno de una respuesta no puede tocar lo guardado.
    """

    return {
        "simulacion_id": "SIM-PILOTO-2026",
        "paso": 1,
        "idempotente": False,
        "eventos": ["EVT-0000001", "EVT-0000002"],
        "resumen": {"alertas": 0, "detalle": {"nodos": ["SCL02", "SCL06"]}},
    }


def crear_app_prueba(contexto: Contexto) -> Any:
    """App aislada con la mutación de prueba, su hermana y una ruta de control.

    La ruta de prueba usa el ayudante tal como lo usará un router real: pasa el
    principal que ya autenticó su guarda y captura el rechazo de idempotencia
    para publicarlo con el error único de §4.3. La ruta de control arma el sobre
    sin el ayudante, para conservar el comportamiento previo del sobre de §4.1.

    Las rutas se declaran sobre la app con su ruta publicada completa y no con
    ``include_router``: en la versión de FastAPI del servicio, un router
    incluido conserva su ``path_format`` relativo y entonces
    ``app.contrato.errores.recurso_de_la_peticion`` no reconoce la ruta. Esa
    limitación es del módulo de errores (fuera de esta unidad), no del ayudante.
    """

    from app.contrato import PREFIJO
    from app.contrato.errores import registrar_manejadores
    from app.contrato.idempotencia import (
        RechazoDeIdempotencia,
        ejecutar_idempotente,
        respuesta_de_rechazo,
    )
    from app.contrato.sobre import Aviso, sobre_de_exito, traza_de_la_peticion

    aviso = Aviso(
        codigo="EJEMPLO_ILUSTRATIVO",
        nivel="info",
        mensaje="Cifras del escenario de demostración.",
    )

    def mutar(request: Any, respuesta: Any, cuerpo: Any, recurso: str) -> Any:
        try:
            sobre = ejecutar_idempotente(
                request,
                principal=contexto.principal,
                recurso=recurso,
                almacen=contexto.almacen,
                cuerpo=cuerpo,
                ejecutar=contexto.ejecutar,
                origen=ORIGEN,
                version_datos=VERSION_DATOS,
                avisos=[aviso],
            )
        except RechazoDeIdempotencia as rechazo:
            return respuesta_de_rechazo(request, rechazo)

        respuesta.headers["X-Traza-Id"] = sobre.meta.traza_id
        return sobre

    app = FastAPI()
    registrar_manejadores(
        app,
        {
            f"{PREFIJO}{RUTA}": RECURSO,
            f"{PREFIJO}{RUTA_OTRO_RECURSO}": RECURSO_OTRO,
            f"{PREFIJO}{RUTA_CONTROL}": RECURSO,
        },
    )

    @app.post(f"{PREFIJO}{RUTA}", response_model=None)
    def mutacion(
        request: Request, respuesta: Response, cuerpo: CuerpoDePrueba
    ) -> Any:
        return mutar(request, respuesta, cuerpo, RECURSO)

    @app.post(f"{PREFIJO}{RUTA_OTRO_RECURSO}", response_model=None)
    def otra_mutacion(
        request: Request, respuesta: Response, cuerpo: CuerpoDePrueba
    ) -> Any:
        return mutar(request, respuesta, cuerpo, RECURSO_OTRO)

    @app.get(f"{PREFIJO}{RUTA_CONTROL}", response_model=None)
    def control(request: Request) -> Any:
        """Mismo cuerpo que la primera mutación, sin el ayudante."""

        return sobre_de_exito(
            datos=datos_de_prueba(1),
            recurso=RECURSO,
            traza_id=traza_de_la_peticion(request),
            origen=ORIGEN,
            version_datos=VERSION_DATOS,
            avisos=[aviso],
        )

    return app


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class ClaveTest(unittest.TestCase):
    """La cabecera ``Idempotency-Key`` es obligatoria y su alcance es explícito."""

    def setUp(self) -> None:
        from app.contrato.idempotencia import (
            RechazoDeIdempotencia,
            clave_de_almacen,
            clave_de_idempotencia,
            clave_de_la_peticion,
        )
        from app.contrato.modelos import CodigoError

        self.Rechazo = RechazoDeIdempotencia
        self.clave = clave_de_idempotencia
        self.clave_de_la_peticion = clave_de_la_peticion
        self.clave_de_almacen = clave_de_almacen
        self.Codigo = CodigoError

    def test_la_cabecera_ausente_es_peticion_invalida(self) -> None:
        for cabeceras in ({}, {CABECERA: ""}, {CABECERA: "   "}):
            with self.subTest(cabeceras=cabeceras):
                with self.assertRaises(self.Rechazo) as capturado:
                    self.clave_de_la_peticion(peticion(**cabeceras))

                rechazo = capturado.exception
                self.assertIs(rechazo.codigo, self.Codigo.PETICION_INVALIDA)
                self.assertEqual(rechazo.mensaje, MENSAJE_PETICION_INVALIDA)
                self.assertEqual(rechazo.detalle, DETALLE_AUSENTE)

    def test_una_clave_que_no_es_uuid_es_peticion_invalida(self) -> None:
        invalidas = (
            "no-es-uuid",
            "1234",
            CLAVE[:-1],
            CLAVE + "0",
            CLAVE.replace("-", ""),
            f"urn:uuid:{CLAVE}",
            "{" + CLAVE + "}",
            f"{CLAVE}\n",
            "0d1f6a3c-9b2e-4c7d-8a51-3f6e2b9d4c1z",
        )

        for valor in invalidas:
            with self.subTest(valor=valor):
                with self.assertRaises(self.Rechazo) as capturado:
                    self.clave(valor)

                rechazo = capturado.exception
                self.assertIs(rechazo.codigo, self.Codigo.PETICION_INVALIDA)
                self.assertEqual(rechazo.mensaje, MENSAJE_PETICION_INVALIDA)
                self.assertEqual(rechazo.detalle, DETALLE_NO_UUID)
                self.assertNotIn(
                    valor.strip(),
                    str(rechazo.detalle),
                    "el detalle no devuelve el valor recibido",
                )

    def test_una_clave_canonica_se_normaliza_a_minusculas(self) -> None:
        for valor in (CLAVE, CLAVE.upper(), f"  {CLAVE}  ", f"\t{CLAVE.upper()}"):
            with self.subTest(valor=valor):
                normalizada = self.clave(valor)
                self.assertEqual(normalizada, CLAVE)
                self.assertEqual(uuid.UUID(normalizada), uuid.UUID(CLAVE))

    def test_la_clave_se_lee_de_la_peticion_y_se_normaliza(self) -> None:
        self.assertEqual(
            self.clave_de_la_peticion(peticion(**{CABECERA: CLAVE.upper()})), CLAVE
        )

    def test_el_alcance_incluye_principal_recurso_y_clave(self) -> None:
        base = self.clave_de_almacen(
            principal=PRINCIPAL, recurso=RECURSO, clave=CLAVE
        )

        self.assertIn(CLAVE, base)
        self.assertIn(PRINCIPAL, base)
        self.assertIn(RECURSO, base)
        self.assertEqual(
            base,
            self.clave_de_almacen(
                principal=PRINCIPAL, recurso=RECURSO, clave=CLAVE.upper()
            ),
        )
        self.assertNotEqual(
            base,
            self.clave_de_almacen(
                principal=PRINCIPAL_AJENO, recurso=RECURSO, clave=CLAVE
            ),
            "otro principal autenticado es otro alcance",
        )
        self.assertNotEqual(
            base,
            self.clave_de_almacen(
                principal=PRINCIPAL, recurso=RECURSO_OTRO, clave=CLAVE
            ),
            "otro recurso es otro alcance",
        )

    def test_el_alcance_no_se_puede_confundir_partiendo_los_campos(self) -> None:
        uno = self.clave_de_almacen(
            principal="a:b", recurso="c", clave=CLAVE
        )
        otro = self.clave_de_almacen(
            principal="a", recurso="b:c", clave=CLAVE
        )

        self.assertNotEqual(uno, otro, "el separador se puede inyectar")

    def test_el_alcance_exige_principal_y_recurso(self) -> None:
        for principal in ("", "   ", None):
            with self.subTest(principal=principal):
                with self.assertRaises(ValueError):
                    self.clave_de_almacen(
                        principal=principal, recurso=RECURSO, clave=CLAVE
                    )
        for recurso in ("", "   ", None):
            with self.subTest(recurso=recurso):
                with self.assertRaises(ValueError):
                    self.clave_de_almacen(
                        principal=PRINCIPAL, recurso=recurso, clave=CLAVE
                    )

        with self.assertRaises(TypeError):
            self.clave_de_almacen(recurso=RECURSO, clave=CLAVE)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            self.clave_de_almacen(principal=PRINCIPAL, clave=CLAVE)  # type: ignore[call-arg]


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class HuellaTest(unittest.TestCase):
    """La huella del cuerpo es canónica y solo depende del contenido."""

    def setUp(self) -> None:
        from app.contrato.idempotencia import huella_del_cuerpo

        self.huella = huella_del_cuerpo

    def test_la_huella_es_un_sha256_hexadecimal(self) -> None:
        valor = self.huella({"pasos": 1})

        self.assertIsInstance(valor, str)
        self.assertEqual(len(valor), 64, valor)
        self.assertTrue(all(caracter in "0123456789abcdef" for caracter in valor))

    def test_el_orden_de_las_claves_no_cambia_la_huella(self) -> None:
        uno = {"pasos": 1, "hasta_utc": None, "origen": {"canal": "APP"}}
        otro = {"origen": {"canal": "APP"}, "hasta_utc": None, "pasos": 1}

        self.assertEqual(self.huella(uno), self.huella(otro))

    def test_cualquier_cambio_del_cuerpo_cambia_la_huella(self) -> None:
        base = {"pasos": 1, "hasta_utc": None}
        distintos = (
            {"pasos": 2, "hasta_utc": None},
            {"pasos": "1", "hasta_utc": None},
            {"pasos": 1},
            {"pasos": 1, "hasta_utc": "2026-07-01T17:36:00Z"},
            {"pasos": 1, "hasta_utc": None, "extra": 0},
            {"pasos": 1, "hasta_utc": None, "canal": "WEB"},
        )
        huellas = {self.huella(base)}

        for cuerpo in distintos:
            with self.subTest(cuerpo=cuerpo):
                valor = self.huella(cuerpo)
                self.assertNotEqual(valor, self.huella(base))
                self.assertNotIn(valor, huellas, "dos cuerpos distintos comparten huella")
                huellas.add(valor)

    def test_un_modelo_y_su_diccionario_canonico_comparten_huella(self) -> None:
        class Cuerpo(BaseModel):
            model_config = ConfigDict(extra="forbid")

            pasos: int = 1
            hasta_utc: str | None = None

        self.assertEqual(
            self.huella(Cuerpo(pasos=1)),
            self.huella({"pasos": 1, "hasta_utc": None}),
        )
        self.assertEqual(self.huella(Cuerpo(pasos=1)), self.huella(Cuerpo()))

    def test_la_huella_es_reproducible(self) -> None:
        cuerpo = {"pasos": 1, "hasta_utc": None}

        self.assertEqual(self.huella(cuerpo), self.huella(dict(cuerpo)))
        self.assertEqual(self.huella(cuerpo), self.huella(cuerpo))


class ContratoPostTest(unittest.TestCase):
    """Comportamiento HTTP del ayudante en un router y una app aislados."""

    def setUp(self) -> None:
        from app.contrato.idempotencia import clave_de_almacen

        self.clave_de_almacen = clave_de_almacen
        self.contexto = Contexto(almacen=AlmacenEnMemoria())
        self.cliente = TestClient(crear_app_prueba(self.contexto))

    # --- utilidades de la prueba -----------------------------------------

    def post(self, clave: str | None = CLAVE, **cuerpo: Any) -> Any:
        cabeceras = {} if clave is None else {CABECERA: clave}
        return self.cliente.post(
            f"/api/v1{RUTA}", headers=cabeceras, json=cuerpo or CUERPO
        )

    def indice(self, principal: str = PRINCIPAL, recurso: str = RECURSO) -> str:
        return self.clave_de_almacen(
            principal=principal, recurso=recurso, clave=CLAVE
        )

    def assertSobreDeError(
        self, respuesta: Any, estado: int, codigo: str, mensaje: str, detalle: Any
    ) -> dict[str, Any]:
        cuerpo = respuesta.json()
        self.assertEqual(respuesta.status_code, estado, respuesta.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertIsNone(cuerpo["datos"])
        self.assertEqual(list(cuerpo["meta"]), CLAVES_META)
        self.assertEqual(cuerpo["error"]["codigo"], codigo)
        self.assertEqual(cuerpo["error"]["mensaje"], mensaje)
        self.assertEqual(cuerpo["error"]["detalle"], detalle)
        self.assertEqual(cuerpo["error"]["traza_id"], cuerpo["meta"]["traza_id"])
        self.assertEqual(respuesta.headers["x-traza-id"], cuerpo["meta"]["traza_id"])
        visible = str(cuerpo)
        for interno in ("Traceback", "SELECT", "public.", "/home/", "psycopg"):
            self.assertNotIn(interno, visible, f"se filtra {interno!r} en el error")
        return cuerpo

    # --- primera petición ------------------------------------------------

    def test_la_primera_peticion_publica_el_sobre_con_idempotente_falso(self) -> None:
        respuesta = self.post()
        cuerpo = respuesta.json()

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], True)
        self.assertIsNone(cuerpo["error"])
        self.assertEqual(list(cuerpo["meta"]), CLAVES_META)
        self.assertEqual(cuerpo["meta"]["recurso"], RECURSO)
        self.assertEqual(cuerpo["meta"]["api"], "v1")
        self.assertEqual(cuerpo["meta"]["origen"], ORIGEN)
        self.assertEqual(cuerpo["meta"]["version_datos"], VERSION_DATOS)
        self.assertIsNone(cuerpo["meta"]["corte_utc"])
        self.assertEqual(respuesta.headers["x-traza-id"], cuerpo["meta"]["traza_id"])

        self.assertIs(cuerpo["datos"]["idempotente"], False)
        self.assertEqual(cuerpo["datos"]["paso"], 1)
        self.assertEqual(cuerpo["avisos"][0]["codigo"], "EJEMPLO_ILUSTRATIVO")

        self.assertEqual(self.contexto.ejecuciones, 1)
        self.assertEqual(self.contexto.almacen.claves(), {self.indice()})
        self.assertEqual(self.contexto.almacen.registro().datos, cuerpo["datos"])

    # --- repetición de la misma clave ------------------------------------

    def test_repetir_la_clave_devuelve_el_mismo_datos_con_idempotente_true(
        self,
    ) -> None:
        primera = self.post()
        segunda = self.post()
        original = primera.json()
        repetida = segunda.json()

        self.assertEqual(segunda.status_code, 200, segunda.text)
        self.assertEqual(list(repetida), CLAVES_SOBRE)
        self.assertEqual(
            repetida["datos"], dict(original["datos"], idempotente=True)
        )
        self.assertEqual(repetida["avisos"], original["avisos"])
        self.assertIsNone(repetida["error"])

        # ``meta`` no cambia de forma: mismas siete claves y mismos valores
        # semánticos; solo la traza y el momento generado son de esta petición.
        self.assertEqual(list(repetida["meta"]), CLAVES_META)
        for clave in CLAVES_META:
            if clave in ("traza_id", "generado_en"):
                continue
            self.assertEqual(repetida["meta"][clave], original["meta"][clave], clave)
        self.assertNotEqual(repetida["meta"]["traza_id"], original["meta"]["traza_id"])
        self.assertEqual(uuid.UUID(repetida["meta"]["traza_id"]).version, 4)
        self.assertEqual(segunda.headers["x-traza-id"], repetida["meta"]["traza_id"])

        # No hubo segunda ejecución ni segundo registro.
        self.assertEqual(self.contexto.ejecuciones, 1)
        self.assertEqual(self.contexto.almacen.registro().datos, original["datos"])

    def test_repetir_la_clave_con_otra_caja_o_con_espacios_es_la_misma_clave(
        self,
    ) -> None:
        primera = self.post()
        for clave in (CLAVE.upper(), f"  {CLAVE}  "):
            with self.subTest(clave=clave):
                repetida = self.post(clave=clave)
                self.assertEqual(repetida.status_code, 200, repetida.text)
                self.assertIs(repetida.json()["datos"]["idempotente"], True)
                self.assertEqual(
                    repetida.json()["datos"]["paso"], primera.json()["datos"]["paso"]
                )

        self.assertEqual(self.contexto.ejecuciones, 1)
        self.assertEqual(len(self.contexto.almacen.registros), 1)

    # --- misma clave, cuerpo distinto ------------------------------------

    def test_un_cuerpo_distinto_con_la_misma_clave_es_conflicto(self) -> None:
        primera = self.post()
        respuesta = self.post(pasos=2)

        cuerpo = self.assertSobreDeError(
            respuesta,
            409,
            "CONFLICTO_IDEMPOTENCIA",
            MENSAJE_CONFLICTO,
            DETALLE_CONFLICTO,
        )
        self.assertEqual(cuerpo["meta"]["recurso"], RECURSO)
        self.assertNotIn('"pasos"', str(cuerpo), "el error no devuelve el cuerpo")
        self.assertNotIn(CLAVE, str(cuerpo), "el error no devuelve la clave")

        # El registro guardado sigue siendo el de la primera carga.
        self.assertEqual(self.contexto.ejecuciones, 1)
        self.assertEqual(self.contexto.almacen.registro().datos, primera.json()["datos"])

    def test_la_repeticion_exacta_sigue_funcionando_tras_un_conflicto(self) -> None:
        primera = self.post()
        self.post(pasos=2)
        repetida = self.post()

        self.assertEqual(repetida.status_code, 200, repetida.text)
        self.assertEqual(
            repetida.json()["datos"], dict(primera.json()["datos"], idempotente=True)
        )
        self.assertEqual(self.contexto.ejecuciones, 1)

    # --- cabecera ausente o inválida -------------------------------------

    def test_sin_clave_responde_peticion_invalida_y_no_escribe(self) -> None:
        cuerpo = self.assertSobreDeError(
            self.post(clave=None),
            400,
            "PETICION_INVALIDA",
            MENSAJE_PETICION_INVALIDA,
            DETALLE_AUSENTE,
        )
        self.assertEqual(cuerpo["meta"]["recurso"], RECURSO)
        self.assertEqual(self.contexto.ejecuciones, 0)
        self.assertEqual(self.contexto.almacen.registros, {})
        self.assertEqual(self.contexto.almacen.entradas, 0, "no llegó al almacén")

    def test_clave_invalida_responde_peticion_invalida_y_no_escribe(self) -> None:
        for valor in ("no-es-uuid", CLAVE.replace("-", ""), ""):
            with self.subTest(valor=valor):
                cuerpo = self.assertSobreDeError(
                    self.post(clave=valor),
                    400,
                    "PETICION_INVALIDA",
                    MENSAJE_PETICION_INVALIDA,
                    DETALLE_NO_UUID if valor else DETALLE_AUSENTE,
                )
                if valor:
                    self.assertNotIn(valor, str(cuerpo), "el error no devuelve la clave")

        self.assertEqual(self.contexto.ejecuciones, 0)
        self.assertEqual(self.contexto.almacen.registros, {})
        self.assertEqual(self.contexto.almacen.entradas, 0, "no llegó al almacén")

    # --- alcance: principal y recurso ------------------------------------

    def test_la_misma_clave_en_otro_recurso_no_colisiona(self) -> None:
        primera = self.post()
        otra = self.cliente.post(
            f"/api/v1{RUTA_OTRO_RECURSO}", headers={CABECERA: CLAVE}, json=CUERPO
        )

        self.assertEqual(otra.status_code, 200, otra.text)
        self.assertIs(otra.json()["datos"]["idempotente"], False)
        self.assertEqual(otra.json()["meta"]["recurso"], RECURSO_OTRO)
        self.assertEqual(self.contexto.ejecuciones, 2)
        self.assertEqual(
            self.contexto.almacen.claves(),
            {self.indice(), self.indice(recurso=RECURSO_OTRO)},
        )
        self.assertEqual(
            otra.json()["datos"]["paso"], primera.json()["datos"]["paso"] + 1
        )

    def test_la_misma_clave_en_otro_principal_no_colisiona(self) -> None:
        almacen = AlmacenEnMemoria()
        propio = Contexto(almacen=almacen)
        ajeno = Contexto(almacen=almacen, principal=PRINCIPAL_AJENO)

        primera = TestClient(crear_app_prueba(propio)).post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )
        otra = TestClient(crear_app_prueba(ajeno)).post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )

        self.assertEqual(primera.status_code, 200, primera.text)
        self.assertEqual(otra.status_code, 200, otra.text)
        self.assertIs(primera.json()["datos"]["idempotente"], False)
        self.assertIs(otra.json()["datos"]["idempotente"], False)
        self.assertEqual((propio.ejecuciones, ajeno.ejecuciones), (1, 1))
        self.assertEqual(
            almacen.claves(),
            {
                self.indice(),
                self.indice(principal=PRINCIPAL_AJENO),
            },
        )

    def test_las_cabeceras_no_confiables_no_cambian_el_alcance(self) -> None:
        """El alcance sale de la guarda, no de la petición sin validar."""

        primera = self.post()
        repetida = self.cliente.post(
            f"/api/v1{RUTA}",
            headers={
                CABECERA: CLAVE,
                "Authorization": f"Bearer {PRINCIPAL_AJENO}",
                "X-Principal": PRINCIPAL_AJENO,
                "X-Forwarded-User": PRINCIPAL_AJENO,
            },
            json=CUERPO,
        )

        self.assertEqual(repetida.status_code, 200, repetida.text)
        self.assertIs(repetida.json()["datos"]["idempotente"], True)
        self.assertEqual(repetida.json()["datos"], dict(primera.json()["datos"], idempotente=True))
        self.assertEqual(self.contexto.ejecuciones, 1)
        self.assertEqual(self.contexto.almacen.claves(), {self.indice()})

    # --- el llamado corre dentro del reclamo ----------------------------

    def test_el_indicador_lo_fija_el_ayudante_y_no_el_datos_de_la_ruta(self) -> None:
        from app.contrato.idempotencia import ejecutar_idempotente

        contexto = Contexto(almacen=AlmacenEnMemoria())
        sobre = ejecutar_idempotente(
            peticion(**{CABECERA: CLAVE}),
            principal=PRINCIPAL,
            recurso=RECURSO,
            almacen=contexto.almacen,
            cuerpo=CUERPO,
            ejecutar=lambda: {"paso": 1, "idempotente": True},
            origen=ORIGEN,
            version_datos=VERSION_DATOS,
        )

        self.assertIs(sobre.datos["idempotente"], False)

    def test_los_datos_sin_el_indicador_no_se_publican_ni_se_guardan(self) -> None:
        from app.contrato.idempotencia import ejecutar_idempotente

        class SinIndicador(BaseModel):
            model_config = ConfigDict(extra="forbid")

            paso: int = 1

        almacen = AlmacenEnMemoria()
        for datos in (SinIndicador(), {"paso": 1}):
            with self.subTest(datos=datos):
                with self.assertRaises(ValueError):
                    ejecutar_idempotente(
                        peticion(**{CABECERA: CLAVE}),
                        principal=PRINCIPAL,
                        recurso=RECURSO,
                        almacen=almacen,
                        cuerpo=CUERPO,
                        ejecutar=lambda: datos,
                        origen=ORIGEN,
                        version_datos=VERSION_DATOS,
                    )
                self.assertEqual(almacen.registros, {}, "el fallo quedó cacheado")

        # La clave no quedó reclamada: un reintento válido escribe.
        sobre = ejecutar_idempotente(
            peticion(**{CABECERA: CLAVE}),
            principal=PRINCIPAL,
            recurso=RECURSO,
            almacen=almacen,
            cuerpo=CUERPO,
            ejecutar=lambda: dict(datos_de_prueba(1)),
            origen=ORIGEN,
            version_datos=VERSION_DATOS,
        )
        self.assertIs(sobre.datos["idempotente"], False)
        self.assertEqual(len(almacen.registros), 1)

    def test_un_previo_sin_ejecutar_no_llama_al_llamado(self) -> None:
        """El ayudante no ejecuta nada si el almacén ya tenía la clave."""

        from app.contrato.idempotencia import (
            RegistroDeIdempotencia,
            ejecutar_idempotente,
            huella_del_cuerpo,
        )

        contexto = Contexto(almacen=AlmacenEnMemoria())
        contexto.almacen.registros[self.indice()] = RegistroDeIdempotencia(
            huella=huella_del_cuerpo(CUERPO),
            datos=dict(datos_de_prueba(7), idempotente=False),
        )

        sobre = ejecutar_idempotente(
            peticion(**{CABECERA: CLAVE}),
            principal=PRINCIPAL,
            recurso=RECURSO,
            almacen=contexto.almacen,
            cuerpo=CUERPO,
            ejecutar=contexto.ejecutar,
            origen=ORIGEN,
            version_datos=VERSION_DATOS,
        )

        self.assertEqual(contexto.ejecuciones, 0, "el llamado corrió fuera del reclamo")
        self.assertIs(sobre.datos["idempotente"], True)
        self.assertEqual(sobre.datos["paso"], 7)

    # --- conserva el sobre previo de §4.1 --------------------------------

    def test_la_primera_peticion_coincide_con_la_ruta_de_control(self) -> None:
        """Conserva el comportamiento previo: mismas cinco claves, mismos valores."""

        respuesta = self.post()
        control = self.cliente.get(f"/api/v1{RUTA_CONTROL}")
        esperado = control.json()
        cuerpo = respuesta.json()

        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(control.status_code, 200, control.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertEqual(list(cuerpo["meta"]), CLAVES_META)
        self.assertEqual(cuerpo["ok"], esperado["ok"])
        self.assertEqual(cuerpo["datos"], esperado["datos"])
        self.assertEqual(cuerpo["error"], esperado["error"])
        self.assertEqual(cuerpo["avisos"], esperado["avisos"])
        for clave in CLAVES_META:
            if clave in ("traza_id", "generado_en"):
                continue
            self.assertEqual(cuerpo["meta"][clave], esperado["meta"][clave], clave)


class SolapamientoTest(unittest.TestCase):
    """Dos peticiones solapadas de la misma clave ejecutan el llamado una vez."""

    def solapar(self, cuerpo_segundo: dict[str, Any]) -> tuple[Any, Any, Any]:
        """Lanza dos peticiones de la misma clave y las hace solaparse de verdad.

        La primera que reclama la clave espera, dentro de su reclamo, a que la
        segunda haya entrado al almacén; la segunda queda esperando el candado
        de la clave. Así el solapamiento es real y no una secuencia.
        """

        almacen = AlmacenEnMemoria()
        contexto = Contexto(almacen=almacen)
        limite = time.monotonic() + ESPERA_MAXIMA

        def esperar_a_la_segunda() -> None:
            while almacen.entradas < 2:
                if time.monotonic() > limite:
                    raise AssertionError(
                        "la segunda petición nunca llegó al almacén"
                    )
                time.sleep(0.002)

        contexto.al_ejecutar = esperar_a_la_segunda
        primera_app = TestClient(crear_app_prueba(contexto))
        segunda_app = TestClient(crear_app_prueba(contexto))

        respuestas: dict[str, Any] = {}

        def segunda() -> None:
            respuestas["segunda"] = segunda_app.post(
                f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=cuerpo_segundo
            )

        hilo = threading.Thread(target=segunda, daemon=True)
        hilo.start()
        respuestas["primera"] = primera_app.post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )
        hilo.join(ESPERA_MAXIMA)
        self.assertFalse(hilo.is_alive(), "la segunda petición quedó bloqueada")

        self.assertEqual(almacen.entradas, 2, "las peticiones no se solaparon")
        self.assertEqual(contexto.ejecuciones, 1, "el llamado corrió más de una vez")
        return almacen, respuestas["primera"], respuestas["segunda"]

    def test_solapadas_con_el_mismo_cuerpo_ejecutan_una_vez_y_repiten(self) -> None:
        almacen, una, otra = self.solapar(CUERPO)

        self.assertEqual(una.status_code, 200, una.text)
        self.assertEqual(otra.status_code, 200, otra.text)
        marcadores = sorted(
            [una.json()["datos"]["idempotente"], otra.json()["datos"]["idempotente"]]
        )
        self.assertEqual(marcadores, [False, True], "una escribe y la otra repite")

        ejecutada, repetida = (
            (una, otra) if una.json()["datos"]["idempotente"] is False else (otra, una)
        )
        self.assertEqual(
            repetida.json()["datos"],
            dict(ejecutada.json()["datos"], idempotente=True),
        )
        self.assertEqual(list(repetida.json()), CLAVES_SOBRE)
        self.assertEqual(list(repetida.json()["meta"]), CLAVES_META)
        self.assertEqual(len(almacen.registros), 1)
        self.assertEqual(almacen.registro().datos, ejecutada.json()["datos"])

    def test_solapadas_con_cuerpos_distintos_ejecutan_una_vez_y_la_otra_conflicta(
        self,
    ) -> None:
        almacen, una, otra = self.solapar(OTRO_CUERPO)

        estados = sorted([una.status_code, otra.status_code])
        self.assertEqual(estados, [200, 409], (una.text, otra.text))

        ganadora = una if una.status_code == 200 else otra
        perdedora = otra if ganadora is una else una
        self.assertIs(ganadora.json()["datos"]["idempotente"], False)
        cuerpo = perdedora.json()
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertEqual(cuerpo["error"]["codigo"], "CONFLICTO_IDEMPOTENCIA")
        self.assertEqual(cuerpo["error"]["mensaje"], MENSAJE_CONFLICTO)
        self.assertEqual(cuerpo["error"]["detalle"], DETALLE_CONFLICTO)
        self.assertEqual(len(almacen.registros), 1)
        self.assertEqual(almacen.registro().datos, ganadora.json()["datos"])


class FalloNoCacheadoTest(unittest.TestCase):
    """Un fallo revierte el reclamo: no queda respuesta ni clave ocupada."""

    def cliente(self, contexto: Contexto) -> Any:
        return TestClient(crear_app_prueba(contexto), raise_server_exceptions=False)

    def test_un_fallo_del_llamado_no_queda_cacheado(self) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria(), falla_el_llamado=True)
        cliente = self.cliente(contexto)

        fallida = cliente.post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )
        cuerpo = fallida.json()

        self.assertEqual(fallida.status_code, 500, fallida.text)
        self.assertEqual(list(cuerpo), CLAVES_SOBRE)
        self.assertIs(cuerpo["ok"], False)
        self.assertEqual(cuerpo["error"]["codigo"], "ERROR_INTERNO")
        self.assertEqual(cuerpo["error"]["mensaje"], MENSAJE_ERROR_INTERNO)
        self.assertEqual(contexto.almacen.registros, {}, "el fallo quedó cacheado")

        contexto.falla_el_llamado = False
        reintento = cliente.post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )

        self.assertEqual(reintento.status_code, 200, reintento.text)
        self.assertIs(reintento.json()["datos"]["idempotente"], False)
        self.assertEqual(contexto.ejecuciones, 2, "el reintento no volvió a ejecutar")
        self.assertEqual(len(contexto.almacen.registros), 1)

    def test_un_fallo_de_persistencia_no_queda_cacheado(self) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria())
        contexto.almacen.fallos_de_persistencia = 1
        cliente = self.cliente(contexto)

        fallida = cliente.post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )

        self.assertEqual(fallida.status_code, 500, fallida.text)
        self.assertEqual(
            fallida.json()["error"]["codigo"],
            "ERROR_INTERNO",
        )
        self.assertEqual(contexto.almacen.registros, {}, "el fallo quedó cacheado")

        reintento = cliente.post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )

        self.assertEqual(reintento.status_code, 200, reintento.text)
        self.assertIs(reintento.json()["datos"]["idempotente"], False)
        self.assertEqual(contexto.ejecuciones, 2)
        self.assertEqual(len(contexto.almacen.registros), 1)

    def test_el_fallo_no_se_publica_como_repeticion(self) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria(), falla_el_llamado=True)
        cliente = self.cliente(contexto)

        fallida = cliente.post(
            f"/api/v1{RUTA}", headers={CABECERA: CLAVE}, json=CUERPO
        )
        cuerpo = fallida.json()

        self.assertIsNone(cuerpo["datos"])
        self.assertNotIn("idempotente", str(cuerpo["datos"]))
        self.assertNotIn("idempotente", str(cuerpo["meta"]))
        visible = str(cuerpo)
        for interno in ("fallo del llamado simulado", "public.equipaje", "Traceback"):
            self.assertNotIn(interno, visible, f"se filtra {interno!r} en el error")


@unittest.skipUnless(TestClient is not None, MOTIVO_OMISION)
class InstantaneaTest(unittest.TestCase):
    """El ``datos`` publicado nunca comparte contenedores con el almacén.

    El almacén guarda el registro de la carga; la respuesta —primera y
    repetición— tiene que ser una instantánea separada. Si compartieran el
    mismo diccionario o los mismos contenedores anidados, cualquier mutación de
    quien consume la respuesta (o de la ruta antes de serializarla) corrompería
    la respuesta guardada y todas las repeticiones siguientes.
    """

    def setUp(self) -> None:
        from app.contrato.idempotencia import CAMPO_INDICADOR, ejecutar_idempotente

        self.ejecutar_idempotente = ejecutar_idempotente
        self.campo_indicador = CAMPO_INDICADOR

    def sobre(self, contexto: Contexto) -> Any:
        """Llama al ayudante por su interfaz pública, sin pasar por HTTP."""

        return self.ejecutar_idempotente(
            peticion(**{CABECERA: CLAVE}),
            principal=PRINCIPAL,
            recurso=RECURSO,
            almacen=contexto.almacen,
            cuerpo=CUERPO,
            ejecutar=contexto.ejecutar,
            origen=ORIGEN,
            version_datos=VERSION_DATOS,
        )

    def test_la_primera_respuesta_no_comparte_contenedores_con_el_almacen(
        self,
    ) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria(), datos=datos_anidados())

        sobre = self.sobre(contexto)
        guardado = contexto.almacen.registro().datos

        self.assertEqual(sobre.datos, guardado)
        self.assertIsNot(sobre.datos, guardado, "el sobre publica el objeto guardado")
        self.assertIsNot(
            sobre.datos["eventos"], guardado["eventos"], "la lista está aliada"
        )
        self.assertIsNot(
            sobre.datos["resumen"], guardado["resumen"], "el diccionario está aliado"
        )
        self.assertIsNot(
            sobre.datos["resumen"]["detalle"]["nodos"],
            guardado["resumen"]["detalle"]["nodos"],
            "la lista anidada está aliada",
        )

    def test_mutar_la_primera_respuesta_no_altera_lo_guardado(self) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria(), datos=datos_anidados())
        original = datos_anidados()

        sobre = self.sobre(contexto)
        sobre.datos["eventos"].append("EVT-0000003")
        sobre.datos["resumen"]["alertas"] = 99
        sobre.datos["resumen"]["detalle"]["nodos"].append("LIM01")
        sobre.datos["paso"] = 99
        sobre.datos["nuevo"] = "inyectado"

        repetida = self.sobre(contexto)

        self.assertIs(repetida.datos["idempotente"], True)
        self.assertEqual(
            {
                clave: valor
                for clave, valor in repetida.datos.items()
                if clave != self.campo_indicador
            },
            {
                clave: valor
                for clave, valor in original.items()
                if clave != self.campo_indicador
            },
        )
        self.assertNotIn("nuevo", repetida.datos)
        self.assertEqual(contexto.ejecuciones, 1)
        guardado = contexto.almacen.registro().datos
        self.assertEqual(guardado["eventos"], ["EVT-0000001", "EVT-0000002"])
        self.assertEqual(guardado["resumen"]["alertas"], 0)
        self.assertEqual(
            guardado["resumen"]["detalle"]["nodos"], ["SCL02", "SCL06"]
        )

    def test_mutar_la_repeticion_no_altera_lo_guardado(self) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria(), datos=datos_anidados())
        self.sobre(contexto)

        repetida = self.sobre(contexto)
        self.assertIs(repetida.datos["idempotente"], True)
        repetida.datos["eventos"].append("EVT-0000004")
        repetida.datos["resumen"]["alertas"] = 7
        repetida.datos["resumen"]["detalle"]["nodos"].append("LIM02")

        tercera = self.sobre(contexto)

        self.assertIs(tercera.datos["idempotente"], True)
        self.assertEqual(tercera.datos["eventos"], ["EVT-0000001", "EVT-0000002"])
        self.assertEqual(
            tercera.datos["resumen"],
            {"alertas": 0, "detalle": {"nodos": ["SCL02", "SCL06"]}},
        )
        self.assertEqual(contexto.ejecuciones, 1)

    def test_mutar_el_datos_de_la_mutacion_no_altera_lo_guardado(self) -> None:
        producido = datos_anidados()
        contexto = Contexto(almacen=AlmacenEnMemoria(), datos=producido)

        self.sobre(contexto)
        producido["eventos"].append("EVT-0000009")
        producido["resumen"]["detalle"]["nodos"].append("LIM03")

        repetida = self.sobre(contexto)

        self.assertEqual(repetida.datos["eventos"], ["EVT-0000001", "EVT-0000002"])
        self.assertEqual(
            repetida.datos["resumen"]["detalle"]["nodos"], ["SCL02", "SCL06"]
        )

    def test_la_repeticion_conserva_la_forma_del_sobre(self) -> None:
        contexto = Contexto(almacen=AlmacenEnMemoria(), datos=datos_anidados())
        self.sobre(contexto)

        repetida = self.sobre(contexto)

        self.assertEqual(list(repetida.model_dump()), CLAVES_SOBRE)
        self.assertEqual(list(repetida.meta.model_dump()), CLAVES_META)
        self.assertEqual(repetida.avisos, [])
        self.assertIsNone(repetida.error)


if __name__ == "__main__":
    unittest.main()
