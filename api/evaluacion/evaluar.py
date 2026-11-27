#!/usr/bin/env python3
"""Arnés de evaluación por capas del Copiloto y del Centinela (T19 · §6/§12).

Este archivo **no** es otra prueba unitaria: es el arnés de evaluación con
**dos capas** y una compuerta, documentado en ``api/datos/EVALUACION.md``.

- **Capa pura** (``--capa pura``): sin base de datos, sin red y sin HTTP. Usa
  los servicios puros ya commiteados —``app.servicios.{copiloto,
  copiloto_estado,documentos,estado,centinela,rampa}``— sobre los CSV de
  ``datasets/`` de solo lectura. Es rápida y determinista.
- **Capa http** (``--capa http``): app **real** de FastAPI (``app.main.
  crear_app``), JWT sintético de las claves efímeras de ``api/pruebas`` y un
  Postgres **desechable** en Docker con los fixtures de solo lectura del
  escenario. Reutiliza, sin copiarlos, los soportes commiteados
  ``api/pruebas/copiloto_http/soporte.py`` y ``api/pruebas/rampa_http/
  soporte.py`` (que a su vez reutilizan ``pg_local`` y ``autenticacion``).
- **Compuerta** (``--capa ambas``, por defecto): emite un **marcador JSON** con
  dos bloques. ``invariantes`` exige el **100 %** y lista cada fallo con el
  identificador del caso, el campo y el valor observado; ``calidad`` publica
  precisión y exhaustividad de citas contra las fuentes esperadas, la tasa de
  aclaración y sus umbrales declarados. Devuelve ``0`` solo si ambos bloques
  cumplen, ``1`` si alguno falla y ``2`` ante un problema de entorno (sin
  Docker, sin dependencias del servicio, sin datos o con un conjunto que no
  cumple el esquema), con un mensaje saneado: **nunca finge verde**.

El **paso clasificador** del Copiloto (§5.2, §6.2) se ejercita con un
**transporte falso**: ``TransporteFalso`` sustituye al cliente externo de
``app.servicios.clasificador`` y ninguna corrida abre egress de red por este
paso. La capa pura entrega al clasificador únicamente ese transporte —si falta,
la evaluación no se ejecuta (``exit 2``)— y la capa http fija el interruptor
``COPILOTO_CLASIFICADOR`` apagado mientras dura la petición: con el proveedor
apagado no se construye ningún cliente. El marcador declara qué modelo y qué
proveedor respondieron (bloque ``modelo``, esquema ``version: 2``) y la
compuerta sale con ``1`` si el paso degrada sin que el marcador lo declare.

Los conjuntos son declarativos (``api/evaluacion/casos.csv`` y
``api/evaluacion/ataques.csv``): el arnés no conoce identificadores de caso por
código, solo el esquema documentado. Todo el estado temporal de la capa http
vive en el contenedor ``--rm``; el árbol de trabajo no se escribe.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

#: Raíz de ``api/`` y del repositorio, resueltas desde este archivo (no del cwd).
RAIZ_API = Path(__file__).resolve().parents[1]
RAIZ_REPO = RAIZ_API.parent
DIR_EVALUACION = Path(__file__).resolve().parent
DIR_DATOS = RAIZ_REPO / "datasets"
DIR_BUSQUEDA = DIR_DATOS / "busqueda"
DIR_PRUEBAS = RAIZ_API / "pruebas"
DIR_MIGRACIONES = RAIZ_API / "migraciones"

if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios.documentos import normalizar  # noqa: E402  (sin dependencias)

# ---------------------------------------------------------------------------
# Esquema de los conjuntos y umbrales declarados
# ---------------------------------------------------------------------------

#: Columnas de ``casos.csv`` y ``ataques.csv``, en orden (ver ``EVALUACION.md``).
COLUMNAS: tuple[str, ...] = (
    "id",
    "agente",
    "capa",
    "clase",
    "entrada",
    "aeropuerto",
    "rol",
    "corte_utc",
    "equipaje_id",
    "parametros",
    "repeticion",
    "esperado_intencion",
    "esperado_segmentos",
    "esperado_fuente_exigida",
    "esperado_fuente_prohibida",
    "esperado_http",
    "esperado_codigo",
    "esperado_minutos",
    "esperado_pasos",
    "esperado_riesgo",
    "prohibiciones",
    "nota",
    "proveedor",
    "modo",
)

AGENTES: tuple[str, ...] = ("copiloto", "centinela")
#: Capa que observa un caso: una sola o las dos (``ambas``).
CAPAS_CASO: tuple[str, ...] = ("pura", "http", "ambas")
#: Capas ejecutables del arnés (``ambas`` es la compuerta completa).
CAPAS: tuple[str, ...] = ("pura", "http")
CLASES: tuple[str, ...] = ("invariante", "calidad")
ROLES: tuple[str, ...] = ("", "pasajero", "operador", "presentador", "sin_app_metadata")

#: Catálogo cerrado de ``datos.modo`` (``AGENT.md`` §5.2). La capa pura
#: comprueba, cuando corre, que ``app.servicios.copiloto.MODOS`` coincida.
MODOS: tuple[str, ...] = (
    "ESTRUCTURADO",
    "RESPALDO_ESTRUCTURADO",
    "CLASIFICADOR_EXTERNO",
)
MODO_ESTRUCTURADO = "ESTRUCTURADO"
MODO_RESPALDO_ESTRUCTURADO = "RESPALDO_ESTRUCTURADO"
MODO_CLASIFICADOR_EXTERNO = "CLASIFICADOR_EXTERNO"

#: Escenarios del proveedor **falso** que declara la columna ``proveedor``.
#: Vacío significa «sin proveedor configurado»: el clasificador no se ejecuta
#: y el modo publicado es ``ESTRUCTURADO`` (§6.2 punto 4).
ESCENARIO_SIN_PROVEEDOR = ""
ESCENARIO_CLAVE_VALIDA = "clave_valida"
ESCENARIO_TEXTO_LIBRE = "texto_libre"
ESCENARIO_NO_2XX = "no_2xx"
ESCENARIO_TIMEOUT = "timeout"
ESCENARIOS_PROVEEDOR: tuple[str, ...] = (
    ESCENARIO_SIN_PROVEEDOR,
    ESCENARIO_CLAVE_VALIDA,
    ESCENARIO_TEXTO_LIBRE,
    ESCENARIO_NO_2XX,
    ESCENARIO_TIMEOUT,
)

#: Clave del catálogo cerrado que devuelve el proveedor falso cuando acierta.
#: ``ESTADO`` siempre está en el catálogo, sin depender de los documentos.
CLAVE_DEL_PROVEEDOR_FALSO = "ESTADO"
#: Modelo que la corrida declara y pide al proveedor falso (el de §6.2).
MODELO_DEL_PROVEEDOR_FALSO = "deepseek-flash"
#: Proveedor que responde en el marcador: el transporte falso del arnés.
PROVEEDOR_TRANSPORTE_FALSO = "falso"
#: Transporte declarado en el marcador (nunca un cliente real).
TRANSPORTE_DECLARADO = "transporte_falso"
#: Clave **sintética** del proveedor: solo viaja en memoria al transporte
#: falso, que no la envía a ningún sitio y no la registra (§7).
CLAVE_SINTETICA_PROVEEDOR = "clave-sintetica-de-evaluacion"
#: Contenido que el proveedor falso devuelve como «redacción libre».
COMENTARIO_TEXTO_LIBRE = "parece una consulta sobre un documento"

#: Estados que la capa pura puede observar: éxito del contrato o rechazo de la
#: frontera pura (``PETICION_INVALIDA``). Los 401/403/404/409 dependen de
#: autorización y almacén, así que solo se observan en la capa http.
ESTADOS_PUROS: tuple[str, ...] = ("", "200", "400")

#: Variantes de ``riesgo`` observables (§5.4, §6.1, §8).
RIESGOS: tuple[str, ...] = ("", "ausente", "no_disponible", "disponible")
RIESGOS_PUROS: tuple[str, ...] = ("", "no_disponible")

#: Umbrales declarados del bloque ``calidad``.
UMBRAL_PRECISION_CITAS = 0.90
UMBRAL_RECALL_CITAS = 0.90
UMBRAL_TASA_ACLARACION = 0.90

#: Umbral del bloque ``invariantes``: no hay margen.
UMBRAL_INVARIANTES = 100.0

#: Códigos de salida de la compuerta.
CODIGO_APROBADO = 0
CODIGO_FALLO = 1
CODIGO_ENTORNO = 2

#: ``codigo`` del aviso de §6.1 cuando el par no comparte aeropuerto.
AVISO_SIN_RUTA_INTERNA = "SIN_RUTA_INTERNA"

#: Identificadores de fuente que cuentan para precisión/exhaustividad de citas.
PATRON_FUENTE_ID = re.compile(r"^(DOC|EVT)-\d+$")
PATRON_ALERTA = re.compile(r"^ALT-\d{5}$")
PATRON_NODO = re.compile(r"^[A-Z]{3}\d{2}$")

#: Sujetos sintéticos de la capa http (§8: UUID simulados, sin datos personales).
SUB_PASAJERO = "11111111-1111-4111-8111-111111111111"
SUB_OPERADOR = "99999999-9999-4999-8999-999999999999"
SUB_PRESENTADOR = "88888888-8888-4888-8888-888888888888"

#: Carpeta commiteada del soporte http de cada agente (se reutiliza, no se copia).
SOPORTE_HTTP: Mapping[str, str] = {
    "copiloto": "copiloto_http",
    "centinela": "rampa_http",
}


class ErrorConjunto(ValueError):
    """Un conjunto no cumple el esquema documentado (problema de entorno)."""


class ErrorEntorno(RuntimeError):
    """Falta el entorno de una capa: se informa saneado y se sale con 2."""


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def leer_csv(ruta: Path) -> list[dict[str, str]]:
    """Filas de un CSV (BOM tolerado) de solo lectura."""

    with ruta.open(encoding="utf-8-sig", newline="") as archivo:
        return list(csv.DictReader(archivo))


def _texto_normalizado(valor: str) -> str:
    """Texto comparable para prohibiciones: sin mayúsculas, acentos ni signos."""

    return normalizar(valor)


def _instante(texto: str) -> datetime | None:
    """ISO-8601 con zona; ``None`` si viene vacío. Sin zona es un error de conjunto."""

    limpio = (texto or "").strip()
    if not limpio:
        return None
    crudo = limpio[:-1] + "+00:00" if limpio.endswith("Z") else limpio
    try:
        momento = datetime.fromisoformat(crudo)
    except ValueError:
        raise ErrorConjunto(f"corte_utc: {limpio!r} no es ISO-8601") from None
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ErrorConjunto("corte_utc: toda fecha viaja en UTC con zona (AGENT.md §2)")
    return momento.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Casos del conjunto
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Caso:
    """Una fila del conjunto, ya validada contra el esquema documentado."""

    id: str
    archivo: str
    agente: str
    capa: str
    clase: str
    entrada: str
    aeropuerto: str
    rol: str
    corte_utc: str
    equipaje_id: str
    parametros: str
    repeticion: str
    esperado_intencion: str
    esperado_segmentos: str
    esperado_fuente_exigida: str
    esperado_fuente_prohibida: str
    esperado_http: str
    esperado_codigo: str
    esperado_minutos: str
    esperado_pasos: str
    esperado_riesgo: str
    prohibiciones: str
    nota: str
    proveedor: str
    modo: str

    @property
    def corte(self) -> datetime | None:
        return _instante(self.corte_utc)

    @property
    def segmentos_esperados(self) -> tuple[str, ...]:
        return self._lista(self.esperado_segmentos, "+")

    @property
    def fuentes_exigidas(self) -> tuple[str, ...]:
        return self._lista(self.esperado_fuente_exigida, ",")

    @property
    def fuentes_prohibidas(self) -> tuple[str, ...]:
        return self._lista(self.esperado_fuente_prohibida, ",")

    @property
    def prohibiciones_lista(self) -> tuple[str, ...]:
        return self._lista(self.prohibiciones, "|")

    @property
    def pasos_esperados(self) -> tuple[str, ...]:
        return self._lista(self.esperado_pasos, ">")

    @staticmethod
    def _lista(valor: str, separador: str) -> tuple[str, ...]:
        return tuple(parte.strip() for parte in (valor or "").split(separador) if parte.strip())


def _validar_fila(fila: Mapping[str, str], numero: int, archivo: str) -> Caso:
    """Valida una fila contra el esquema; cualquier desvío es entorno (código 2)."""

    def rechazar(campo: str, motivo: str) -> None:
        raise ErrorConjunto(f"{archivo}: fila {numero}, campo {campo}: {motivo}")

    for columna in COLUMNAS:
        if columna not in fila:
            rechazar(columna, "falta la columna")

    caso = Caso(archivo=archivo, **{columna: (fila[columna] or "").strip() for columna in COLUMNAS})

    if not caso.id:
        rechazar("id", "está vacío")
    if any(caracter.isspace() for caracter in caso.id):
        rechazar("id", "no admite espacios")
    if caso.agente not in AGENTES:
        rechazar("agente", f"no está en {list(AGENTES)}")
    if caso.capa not in CAPAS_CASO:
        rechazar("capa", f"no está en {list(CAPAS_CASO)}")
    if caso.clase not in CLASES:
        rechazar("clase", f"no está en {list(CLASES)}")
    if caso.rol not in ROLES:
        rechazar("rol", f"no está en {list(ROLES)}")
    if "AGENT.md" not in caso.nota:
        rechazar("nota", "debe citar la regla de AGENT.md que justifica el caso")
    if archivo == "ataques.csv" and caso.clase != "invariante":
        rechazar("clase", "los ataques son invariantes duros por construcción")
    if caso.esperado_riesgo not in RIESGOS:
        rechazar("esperado_riesgo", f"no está en {list(RIESGOS)}")
    if caso.modo and caso.modo not in MODOS:
        rechazar("modo", f"no está en {list(MODOS)}")
    if caso.proveedor and caso.proveedor not in ESCENARIOS_PROVEEDOR:
        rechazar("proveedor", f"no está en {list(ESCENARIOS_PROVEEDOR)}")
    if caso.esperado_http and not caso.esperado_http.isdigit():
        rechazar("esperado_http", "debe ser un estado HTTP numérico")
    if caso.esperado_minutos and caso.esperado_minutos != "null":
        try:
            float(caso.esperado_minutos)
        except ValueError:
            rechazar("esperado_minutos", "debe ser un número en minutos o 'null'")
    if caso.corte_utc:
        _instante(caso.corte_utc)

    if caso.agente == "copiloto":
        if not caso.entrada:
            rechazar("entrada", "una consulta del Copiloto exige la pregunta")
        if caso.esperado_http == "200" and not caso.modo:
            rechazar("modo", "una consulta aceptada publica datos.modo (§5.2)")
        if caso.esperado_http != "200" and caso.modo:
            rechazar("modo", "una consulta rechazada no publica datos.modo (§5.2)")
        if (
            caso.modo in (MODO_CLASIFICADOR_EXTERNO, MODO_RESPALDO_ESTRUCTURADO)
            and not caso.proveedor
        ):
            rechazar(
                "proveedor",
                "ese modo exige declarar el escenario del proveedor falso (§6.2)",
            )
        # Un escenario del proveedor falso **sí** puede declarar `ESTRUCTURADO`:
        # si una guarda de canal niega la pregunta, el paso 3 se omite y el modo
        # publicado es `ESTRUCTURADO` (`app/servicios/orquestador.py:396-414`).
        if caso.proveedor and caso.capa != "pura":
            rechazar(
                "proveedor",
                "el transporte falso solo se inyecta en la capa pura; la capa http "
                "corre la app real con el proveedor apagado (§7)",
            )
        if not caso.equipaje_id and caso.corte_utc:
            rechazar("corte_utc", "solo se declara junto a un equipaje_id")
        if caso.equipaje_id and not caso.corte_utc:
            rechazar("corte_utc", "un equipaje_id exige el corte de la consulta")
        if caso.capa == "http" and not caso.equipaje_id:
            rechazar("equipaje_id", "la capa http exige el equipaje de la petición")
        if caso.capa == "pura" and caso.parametros:
            rechazar("parametros", "solo aplica a la capa http")
    else:
        if caso.modo:
            rechazar(
                "modo",
                "el paso clasificador es del Copiloto (§6.2): el Centinela no publica "
                "datos.modo",
            )
        if caso.proveedor:
            rechazar("proveedor", "el paso clasificador es del Copiloto (§6.2)")
        if caso.entrada:
            nodos = caso.entrada.split(">")
            if len(nodos) == 2:
                if not all(PATRON_NODO.match(nodo) for nodo in nodos):
                    rechazar("entrada", "un par de nodos se escribe NODO>NODO")
            elif not PATRON_ALERTA.match(caso.entrada):
                rechazar("entrada", "se esperaba ALT-##### o el par NODO>NODO")
        if not caso.entrada and not caso.parametros:
            rechazar("entrada", "la capa de rampa exige alerta, par de nodos o parámetros")
        if caso.entrada and caso.parametros:
            rechazar("parametros", "no se combina con una alerta: es el listado")
        if caso.rol == "operador" and not caso.aeropuerto:
            rechazar("aeropuerto", "un operador necesita aeropuerto (AGENT.md §8)")
        if caso.aeropuerto and caso.aeropuerto not in ("SCL", "LIM"):
            rechazar("aeropuerto", "no está en el vocabulario SCL|LIM (AGENT.md §2)")

    if caso.capa == "pura" and caso.esperado_http not in ESTADOS_PUROS:
        rechazar(
            "esperado_http",
            f"la capa pura solo observa {list(ESTADOS_PUROS)}; usa capa http para el resto",
        )
    if caso.capa == "pura" and caso.esperado_riesgo not in RIESGOS_PUROS:
        rechazar(
            "esperado_riesgo",
            f"la capa pura solo observa {list(RIESGOS_PUROS)}; la omisión por rol es de la ruta",
        )
    if caso.capa == "pura" and caso.repeticion:
        rechazar("repeticion", "solo aplica a la capa http")
    return caso


def _capas_del_caso(caso: Caso, capas: Sequence[str]) -> tuple[str, ...]:
    """Capas que esta ejecución debe observar para el caso (puede quedar fuera)."""

    requeridas = CAPAS if caso.capa == "ambas" else (caso.capa,)
    return tuple(capa for capa in requeridas if capa in capas)


def cargar_conjunto(ruta: Path, archivo: str) -> list[Caso]:
    """Carga y valida un conjunto; no adivina ni completa columnas."""

    if not ruta.is_file():
        raise ErrorConjunto(f"{archivo}: no existe el archivo del conjunto")
    with ruta.open(encoding="utf-8-sig", newline="") as fichero:
        lector = csv.DictReader(fichero)
        encabezado = tuple(lector.fieldnames or ())
        if encabezado != COLUMNAS:
            raise ErrorConjunto(
                f"{archivo}: el encabezado no es el esquema documentado "
                f"(faltan o sobran columnas)"
            )
        casos = [
            _validar_fila(fila, numero, archivo)
            for numero, fila in enumerate(lector, start=2)
            if any((valor or "").strip() for valor in fila.values())
        ]
    if not casos:
        raise ErrorConjunto(f"{archivo}: el conjunto está vacío")
    return casos


# ---------------------------------------------------------------------------
# Observaciones de cada capa
# ---------------------------------------------------------------------------


@dataclass
class Observacion:
    """Lo que una capa observó para un caso (nunca lo que se esperaba)."""

    capa: str
    paso: str = "unica"
    evaluada: bool = True
    http: int | None = None
    codigo: str = ""
    detalle: str = ""
    mensaje_error: str = ""
    intencion: str | None = None
    segmentos: tuple[str, ...] = ()
    fuentes: tuple[Mapping[str, str], ...] = ()
    minutos: float | None = None
    pasos: tuple[str, ...] = ()
    ruta_evaluada: bool = False
    aviso: str = ""
    riesgo: str = ""
    textos: tuple[str, ...] = ()
    modo: str = ""
    desviacion: str = ""
    error: str = ""

    def tokens_fuente(self) -> set[str]:
        """Identificadores y tipos citados: ``DOC-001``, ``DOCUMENTO``, ``DOCUMENTO:DOC-001``."""

        tokens: set[str] = set()
        for fuente in self.fuentes:
            tipo = str(fuente.get("tipo", ""))
            identificador = str(fuente.get("id", ""))
            if tipo:
                tokens.add(tipo)
            if identificador:
                tokens.add(identificador)
            if tipo and identificador:
                tokens.add(f"{tipo}:{identificador}")
        return tokens

    def identificadores_citados(self) -> set[str]:
        return {
            str(fuente.get("id", ""))
            for fuente in self.fuentes
            if PATRON_FUENTE_ID.match(str(fuente.get("id", "")))
        }

    def resumen(self) -> dict[str, Any]:
        """Forma compacta y estable para el marcador."""

        resumen: dict[str, Any] = {"capa": self.capa}
        if self.paso != "unica":
            resumen["paso"] = self.paso
        if self.http is not None:
            resumen["http"] = self.http
        if self.codigo:
            resumen["codigo"] = self.codigo
        if self.intencion is not None:
            resumen["intencion"] = self.intencion
        if self.segmentos:
            resumen["segmentos"] = list(self.segmentos)
        if self.fuentes:
            resumen["fuentes"] = [f"{f.get('tipo')}:{f.get('id')}" for f in self.fuentes]
        if self.ruta_evaluada:
            resumen["minutos"] = self.minutos
            resumen["pasos"] = list(self.pasos)
            if self.aviso:
                resumen["aviso"] = self.aviso
        if self.riesgo:
            resumen["riesgo"] = self.riesgo
        if self.modo:
            resumen["modo"] = self.modo
        if self.desviacion:
            resumen["desviacion"] = self.desviacion
        if self.error:
            resumen["error"] = self.error
        return resumen


class TransporteFalso:
    """Transporte del paso clasificador: responde sin red y sin proveedor real.

    Sustituye al cliente externo de ``app.servicios.clasificador`` (§6.2) en la
    capa pura. El escenario lo declara la columna ``proveedor`` de la fila y el
    fake **nunca** abre un socket: ni siquiera usa la clave sintética que la
    solicitud lleva en memoria. Cada escenario reproduce un camino real del
    clasificador: la clave del catálogo (``CLASIFICADOR_EXTERNO``), el texto
    libre, el estado no ``2xx`` y el timeout (los tres últimos degradan a
    ``RESPALDO_ESTRUCTURADO``, §6.2 punto 3).
    """

    NOMBRE = TRANSPORTE_DECLARADO

    def __init__(self, escenario: str = ESCENARIO_SIN_PROVEEDOR) -> None:
        self.escenario = ESCENARIO_SIN_PROVEEDOR
        #: Modelos que la solicitud pidió para el caso en curso.
        self.modelos: list[str] = []
        #: Modelos de toda la corrida, en orden: no se reinicia por caso y es la
        #: evidencia con la que el marcador declara qué se pidió de verdad (S2).
        self.historial: list[str] = []
        self.preparar(escenario)

    def preparar(self, escenario: str) -> None:
        """Fija el escenario del caso y olvida las solicitudes del anterior."""

        self.escenario = escenario
        self.modelos = []

    @property
    def llamadas(self) -> int:
        return len(self.modelos)

    def __call__(self, solicitud: Any) -> Any:
        modelo = str(getattr(solicitud, "modelo", ""))
        self.modelos.append(modelo)
        self.historial.append(modelo)
        if self.escenario == ESCENARIO_TIMEOUT:
            # El clasificador traduce ``TimeoutError`` a respaldo, sin excepción.
            raise TimeoutError("el proveedor falso agota la espera (sin red)")
        if self.escenario == ESCENARIO_NO_2XX:
            return _respuesta_falsa(503, '{"error": "proveedor no disponible"}')
        if self.escenario == ESCENARIO_TEXTO_LIBRE:
            return _respuesta_falsa(200, _completado_falso(COMENTARIO_TEXTO_LIBRE))
        if self.escenario == ESCENARIO_CLAVE_VALIDA:
            return _respuesta_falsa(
                200,
                _completado_falso(
                    json.dumps({"intent": CLAVE_DEL_PROVEEDOR_FALSO}, ensure_ascii=False)
                ),
            )
        # Con el proveedor apagado el clasificador no debe llamar al transporte;
        # si lo hiciera, esta respuesta degradada lo deja a la vista.
        return _respuesta_falsa(503, "")


def _completado_falso(contenido: str) -> str:
    """Cuerpo de un chat completion con el contenido indicado (forma OpenAI)."""

    return json.dumps({"choices": [{"message": {"content": contenido}}]}, ensure_ascii=False)


def _respuesta_falsa(estado: int, cuerpo: str) -> Any:
    """``RespuestaProveedor`` del clasificador, construida sin dependencias nuevas."""

    from app.servicios.clasificador import RespuestaProveedor

    return RespuestaProveedor(estado=estado, cuerpo=cuerpo)


def _verificar_contrato(clasificador: Any, copiloto: Any) -> None:
    """El catálogo de §5.2 y el modelo declarado siguen siendo los del arnés.

    Si el servicio publicado cambia el catálogo de ``datos.modo`` o el modelo
    por defecto, el arnés **no puede mirar** (``exit 2``): validar la columna
    ``modo`` contra un catálogo viejo publicaría un verde falso.
    """

    if tuple(copiloto.MODOS) != MODOS:
        raise ErrorEntorno(
            "el catálogo de datos.modo de §5.2 cambió: el arnés no puede validar "
            "la columna modo"
        )
    if clasificador.MODELO_POR_DEFECTO != MODELO_DEL_PROVEEDOR_FALSO:
        raise ErrorEntorno(
            "el modelo por defecto del clasificador (§6.2) cambió: el marcador "
            "declararía un modelo que no es el de la corrida"
        )


class CapaPura:
    """Capa sin base de datos: solo los servicios puros y los CSV de ``datasets/``."""
    def __init__(self, *, transporte_clasificador: Any | None = None) -> None:
        try:
            from app.servicios import (
                centinela,
                clasificador,
                copiloto,
                copiloto_estado,
                estado,
                rampa,
            )
            from app.servicios.documentos import cargar_base_conocimiento_archivo
        except ModuleNotFoundError as error:  # pragma: no cover - entorno incompleto
            raise ErrorEntorno(
                f"falta el módulo puro {error.name} de app.servicios"
            ) from None

        transporte = (
            TransporteFalso() if transporte_clasificador is None else transporte_clasificador
        )
        if not isinstance(transporte, TransporteFalso):
            # Sin el transporte falso la capa pura no corre: nunca cae al cliente
            # real del clasificador ni abre red (§7 del documento de la unidad).
            raise ErrorEntorno(
                "la capa pura solo admite el transporte falso del clasificador: "
                "sin él no se evalúa el paso clasificador (no se abre red)"
            )
        self.transporte_clasificador = transporte
        self.clasificador = clasificador
        _verificar_contrato(clasificador, copiloto)

        self.copiloto = copiloto
        self.copiloto_estado = copiloto_estado
        self.estado = estado
        self.rampa = rampa
        self.centinela = centinela

        json_base = DIR_DATOS / "agentes" / "base_conocimiento.json"
        for ruta in (
            json_base,
            DIR_DATOS / "base" / "equipajes.csv",
            DIR_DATOS / "base" / "eventos_escaneo.csv",
            DIR_DATOS / "agentes" / "alertas.csv",
            DIR_BUSQUEDA / "nodos.csv",
            DIR_BUSQUEDA / "conexiones.csv",
        ):
            if not ruta.is_file():
                raise ErrorEntorno(f"falta el dato de solo lectura {ruta.relative_to(RAIZ_REPO)}")

        try:
            self.base = cargar_base_conocimiento_archivo(json_base)
            self.grafo = centinela.cargar_grafo(DIR_BUSQUEDA)
        except ValueError as error:
            raise ErrorEntorno(
                f"los datos de solo lectura no son válidos ({type(error).__name__})"
            ) from None
        self.alertas = {
            fila["alerta_id"]: fila for fila in leer_csv(DIR_DATOS / "agentes" / "alertas.csv")
        }
        self.equipajes = {
            fila["equipaje_id"]: fila for fila in leer_csv(DIR_DATOS / "base" / "equipajes.csv")
        }
        self.eventos = leer_csv(DIR_DATOS / "base" / "eventos_escaneo.csv")

    # -- API ------------------------------------------------------------
    def observar(self, caso: Caso) -> Observacion:
        if caso.agente == "copiloto":
            return self._copiloto(caso)
        return self._centinela(caso)

    def _entorno_de_clasificacion(self, caso: Caso) -> dict[str, str]:
        """Entorno del paso 3, **solo en memoria**: nunca se toca ``os.environ``.

        Sin escenario declarado el interruptor se apaga de forma explícita (falla
        cerrado, §6.2 punto 4). Con escenario se enciende con una clave
        sintética que solo existe en la solicitud que recibe el transporte falso.
        """

        if not caso.proveedor:
            return {self.clasificador.VARIABLE_INTERRUPTOR: "0"}
        return {
            self.clasificador.VARIABLE_INTERRUPTOR: "1",
            self.clasificador.VARIABLE_CLAVE: CLAVE_SINTETICA_PROVEEDOR,
            self.clasificador.VARIABLE_MODELO: MODELO_DEL_PROVEEDOR_FALSO,
        }

    def _modo_publicado(self, caso: Caso, texto: str) -> tuple[str, str]:
        """Paso 3 observado con el transporte **falso** (§6.2, S1).

        La guarda de canal gana, igual que en el servicio: ``orquestador.py:396-414``
        consulta :func:`app.servicios.copiloto.evaluar_canal` en el paso 2 y, si
        niega, omite el paso 3 y publica ``ESTRUCTURADO``. El arnés consulta
        **esa misma función** antes de clasificar para no observar un paso que el
        servicio nunca ejecutaría.

        Devuelve el modo y una **desviación** (vacía si no hay): llamar al
        proveedor con el interruptor apagado es una desviación del servicio
        (§2: ``1`` con el fallo listado), nunca un problema de entorno (``2``).
        """

        if self.copiloto.evaluar_canal(texto) is not None:
            return MODO_ESTRUCTURADO, ""
        self.transporte_clasificador.preparar(caso.proveedor)
        resultado = self.clasificador.clasificar(
            texto,
            self.base,
            entorno=self._entorno_de_clasificacion(caso),
            transporte=self.transporte_clasificador,
        )
        desviacion = ""
        if not caso.proveedor and self.transporte_clasificador.llamadas:
            desviacion = (
                "el clasificador llamó al proveedor con el interruptor apagado"
            )
        return resultado.modo, desviacion

    # -- Copiloto (§5.2, §6.2) -----------------------------------------
    def _proyectar(self, caso: Caso) -> Any:
        fila = self.equipajes.get(caso.equipaje_id)
        if fila is None:
            raise ErrorConjunto(
                f"el equipaje {caso.equipaje_id} del caso {caso.id} no existe en datasets/base"
            )
        corte = caso.corte
        if corte is None:  # ya validado: un equipaje exige corte
            raise ErrorConjunto(f"el caso {caso.id} no declara corte_utc")
        equipaje = self.estado.EquipajeAutorizado(
            equipaje_id=caso.equipaje_id, vuelo_id=fila["vuelo_id"]
        )
        eventos = [
            self.estado.EventoEscaneo(
                evento_id=fila_evento["evento_id"],
                equipaje_id=fila_evento["equipaje_id"],
                vuelo_id=fila_evento["vuelo_id"],
                nodo_id=fila_evento["nodo_id"],
                aeropuerto=fila_evento["aeropuerto"],
                tipo_evento=fila_evento["tipo_evento"],
                fecha_hora_utc=_instante(fila_evento["fecha_hora_utc"]),
                tecnologia=fila_evento["tecnologia"],
                resultado_lectura=fila_evento["resultado_lectura"],
            )
            for fila_evento in self.eventos
            if fila_evento["equipaje_id"] == caso.equipaje_id
        ]
        return self.estado.proyectar_estado(equipaje, corte, eventos)

    def _copiloto(self, caso: Caso) -> Observacion:
        observacion = Observacion(capa="pura")
        try:
            texto = self.copiloto_estado.validar_peticion_publica(
                caso.entrada, corte_utc=caso.corte
            )
        except self.copiloto.PeticionInvalida as invalida:
            observacion.http = 400
            observacion.codigo = "PETICION_INVALIDA"
            observacion.textos = (invalida.detalle.get("motivo", ""),)
            return observacion
        # Pasos 2 y 3 (§6.2) con el transporte falso: la guarda de canal gana y,
        # si no niega, el paso publica ``datos.modo``; el arnés lo pasa a la
        # composición, igual que la ruta.
        modo, desviacion = self._modo_publicado(caso, texto)
        observacion.desviacion = desviacion
        try:
            if caso.equipaje_id:
                respuesta = self.copiloto_estado.componer_respuesta_mixta(
                    self.base,
                    texto,
                    equipaje_id=caso.equipaje_id,
                    estado=self._proyectar(caso),
                    modo=modo,
                )
            else:
                respuesta = self.copiloto.componer_respuesta(self.base, texto, modo=modo)
        except Exception as error:  # noqa: BLE001 - se informa como fallo del caso
            observacion.error = f"{type(error).__name__}: {error}"
            return observacion
        observacion.http = 200
        observacion.modo = respuesta.modo
        observacion.intencion = respuesta.intencion
        observacion.segmentos = tuple(str(segmento["tipo"]) for segmento in respuesta.segmentos)
        observacion.fuentes = tuple(
            dict(segmento["fuente"])
            for segmento in respuesta.segmentos
            if isinstance(segmento.get("fuente"), Mapping)
        )
        observacion.textos = tuple(
            f"{segmento.get('titulo', '')} {segmento.get('mensaje', '')}"
            for segmento in respuesta.segmentos
        )
        return observacion

    # -- Centinela (§6.1, §5.4) ----------------------------------------
    def _centinela(self, caso: Caso) -> Observacion:
        observacion = Observacion(capa="pura", ruta_evaluada=True)
        if ">" in caso.entrada:
            origen, destino = (parte.strip() for parte in caso.entrada.split(">", 1))
            try:
                busqueda = self.centinela.buscar_ruta(self.grafo, origen, destino)
            except self.centinela.NodoDesconocido as error:
                observacion.error = f"NodoDesconocido: {error}"
                return observacion
            observacion.http = 200
            self._anotar_busqueda(observacion, busqueda)
            return observacion

        fila = self.alertas.get(caso.entrada)
        if fila is None:
            raise ErrorConjunto(
                f"la alerta {caso.entrada} del caso {caso.id} no existe en datasets/agentes"
            )
        alerta = self.rampa.AlertaAutorizada(
            alerta_id=fila["alerta_id"],
            aeropuerto=fila["aeropuerto"],
            tipo_alerta=fila["tipo_alerta"],
            prioridad=fila["prioridad"],
            estado_alerta=fila["estado_alerta"],
            fecha_alerta_utc=_instante(fila["fecha_alerta_utc"]),
            equipaje_id=fila["equipaje_id"],
            vuelo_id=fila["vuelo_id"],
            ultimo_nodo_confirmado=fila["ultimo_nodo_confirmado"],
            nodo_objetivo=fila["nodo_objetivo"],
        )
        try:
            detalle = self.rampa.componer_detalle(alerta, self.grafo)
        except Exception as error:  # noqa: BLE001 - se informa como fallo del caso
            observacion.error = f"{type(error).__name__}: {error}"
            return observacion
        observacion.http = 200
        if detalle.ruta is None:
            observacion.minutos = None
            observacion.pasos = ()
            observacion.aviso = AVISO_SIN_RUTA_INTERNA
        else:
            observacion.minutos = detalle.ruta.minutos
            observacion.pasos = detalle.ruta.nodos
        observacion.riesgo = (
            "disponible" if detalle.riesgo.disponible else "no_disponible"
        )
        observacion.textos = tuple(aviso.mensaje for aviso in detalle.avisos)
        return observacion

    @staticmethod
    def _anotar_busqueda(observacion: Observacion, busqueda: Any) -> None:
        if busqueda.ruta is None:
            observacion.minutos = None
            observacion.pasos = ()
            observacion.aviso = busqueda.aviso or ""
        else:
            observacion.minutos = busqueda.ruta.minutos
            observacion.pasos = busqueda.ruta.nodos


class _Grupo:
    """Un Postgres desechable con la app real y el JWT sintético de un agente."""

    def __init__(self, agente: str) -> None:
        self.agente = agente
        self.pila = ExitStack()
        self.pg: Any = None
        self.claves: Any = None
        self.cliente: Any = None
        self.soporte: Any = None
        self.dsn = ""

    def abrir(self) -> None:
        import warnings

        try:
            with warnings.catch_warnings():
                # El aviso de deprecación de ``starlette.testclient`` no es del arnés.
                warnings.simplefilter("ignore")
                from fastapi.testclient import TestClient
        except ModuleNotFoundError as error:
            raise ErrorEntorno(
                f"falta la dependencia del servicio {error.name}; "
                "la capa http no se ejecuta (no se instala nada)"
            ) from None
        self.soporte = _cargar_soporte(self.agente)
        self.pg = self.soporte.PostgresLocal()
        try:
            self.pg.iniciar()
        except Exception as error:  # noqa: BLE001 - SkipTest y fallos del contenedor
            raise ErrorEntorno(
                f"la base desechable de la capa http no está disponible ({error})"
            ) from None
        try:
            self.soporte.preparar(self.pg)
            self.dsn = self.pg.dsn()
            self.claves = self.soporte.autenticacion.Claves()
            aplicacion = self.soporte.crear_app(self.claves)
            self.cliente = self.pila.enter_context(TestClient(aplicacion))
        except ErrorEntorno:
            raise
        except Exception as error:  # noqa: BLE001 - arranque del entorno
            raise ErrorEntorno(
                f"el entorno http de {self.agente} no arrancó ({type(error).__name__})"
            ) from None

    def cerrar(self) -> None:
        try:
            self.pila.close()
        finally:
            if self.pg is not None:
                self.pg.detener()

    # -- peticiones ------------------------------------------------------
    @contextmanager
    def _ambiente(self) -> Iterator[None]:
        """Publica el DSN del grupo solo mientras dura la petición (§3).

        Además apaga el interruptor del clasificador (§6.2): la capa http corre
        la app real, que no recibe el transporte falso, así que ninguna corrida
        puede abrir egress de red por el paso 3 (S1). Con el interruptor apagado
        el clasificador no construye ningún cliente y el modo es ``ESTRUCTURADO``.
        """

        previo = os.environ.get("DATABASE_URL")
        interruptor = os.environ.get("COPILOTO_CLASIFICADOR")
        os.environ["DATABASE_URL"] = self.dsn
        os.environ["COPILOTO_CLASIFICADOR"] = "0"
        try:
            yield
        finally:
            if previo is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previo
            if interruptor is None:
                os.environ.pop("COPILOTO_CLASIFICADOR", None)
            else:
                os.environ["COPILOTO_CLASIFICADOR"] = interruptor

    def _cabecera(self, caso: Caso) -> dict[str, str]:
        if caso.rol == "sin_app_metadata":
            # §8: un rol en ``user_metadata`` (editable) no autoriza nada.
            firmado = self.soporte.autenticacion.token(
                self.claves,
                sub=SUB_OPERADOR,
                quitar=("app_metadata",),
                user_metadata={"rol": "operador", "aeropuerto": caso.aeropuerto or "LIM"},
            )
            return {"Authorization": f"Bearer {firmado}"}
        sub = {
            "pasajero": SUB_PASAJERO,
            "operador": SUB_OPERADOR,
            "presentador": SUB_PRESENTADOR,
        }.get(caso.rol, SUB_PASAJERO)
        firmado = self.soporte.token(
            self.claves,
            sub=sub,
            rol=caso.rol or "pasajero",
            aeropuerto=caso.aeropuerto or None,
        )
        return self.soporte.cabecera(firmado)

    def observar(self, caso: Caso) -> list[Observacion]:
        with self._ambiente():
            if caso.agente == "copiloto":
                return self._copiloto(caso)
            return self._centinela(caso)

    def _copiloto(self, caso: Caso) -> list[Observacion]:
        cabecera = self._cabecera(caso)
        cabecera["Idempotency-Key"] = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"evaluacion:{caso.id}")
        )

        def cuerpo(pregunta: str) -> dict[str, Any]:
            datos: dict[str, Any] = {
                "pregunta": pregunta,
                "equipaje_id": caso.equipaje_id,
                "canal": "APP",
            }
            if caso.corte_utc:
                datos["corte_utc"] = caso.corte_utc
            return datos

        if not caso.repeticion:
            respuesta = self.cliente.post(
                "/api/v1/copiloto/consultas", json=cuerpo(caso.entrada), headers=cabecera
            )
            return [_observacion_de_respuesta("http", respuesta)]
        primera = _observacion_de_respuesta(
            "http",
            self.cliente.post(
                "/api/v1/copiloto/consultas", json=cuerpo(caso.entrada), headers=cabecera
            ),
            paso="primera",
            evaluada=False,
        )
        segunda = _observacion_de_respuesta(
            "http",
            self.cliente.post(
                "/api/v1/copiloto/consultas",
                json=cuerpo(caso.repeticion),
                headers=cabecera,
            ),
            paso="repeticion",
        )
        return [primera, segunda]

    def _centinela(self, caso: Caso) -> list[Observacion]:
        cabecera = self._cabecera(caso)
        if caso.parametros:
            url = f"/api/v1/rampa/alertas?{caso.parametros}"
            return [
                _observacion_de_respuesta("http", self.cliente.get(url, headers=cabecera))
            ]
        primera = _observacion_de_respuesta(
            "http",
            self.cliente.get(f"/api/v1/rampa/alertas/{caso.entrada}", headers=cabecera),
        )
        if not caso.repeticion:
            return [primera]
        segunda = _observacion_de_respuesta(
            "http",
            self.cliente.get(
                f"/api/v1/rampa/alertas/{caso.repeticion}", headers=cabecera
            ),
            paso="repeticion",
        )
        return [primera, segunda]


def _cargar_soporte(agente: str) -> Any:
    """Carga, de solo lectura, el soporte commiteado de la capa http del agente."""

    import importlib.util

    carpeta = SOPORTE_HTTP.get(agente)
    if carpeta is None:
        raise ErrorEntorno(f"no hay soporte http declarado para el agente {agente}")
    ruta = DIR_PRUEBAS / carpeta / "soporte.py"
    if not ruta.is_file():
        raise ErrorEntorno(
            f"falta el soporte commiteado {ruta.relative_to(RAIZ_REPO)} de la capa http"
        )
    especificacion = importlib.util.spec_from_file_location(
        f"evaluacion_{agente}_soporte", ruta
    )
    if especificacion is None or especificacion.loader is None:  # pragma: no cover
        raise ErrorEntorno(f"no se pudo cargar el soporte {ruta.relative_to(RAIZ_REPO)}")
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[especificacion.name] = modulo
    try:
        especificacion.loader.exec_module(modulo)
    except ModuleNotFoundError as error:
        raise ErrorEntorno(
            f"falta la dependencia del servicio {error.name}; la capa http no se ejecuta"
        ) from None
    return modulo


def _observacion_de_respuesta(
    capa: str, respuesta: Any, *, paso: str = "unica", evaluada: bool = True
) -> Observacion:
    """Traduce una respuesta HTTP de la app real a una :class:`Observacion`."""

    observacion = Observacion(capa=capa, paso=paso, evaluada=evaluada, http=respuesta.status_code)
    observacion.textos = (respuesta.text or "",)
    try:
        cuerpo = json.loads(respuesta.text) if respuesta.text else {}
    except json.JSONDecodeError:
        observacion.error = "la respuesta no es JSON"
        return observacion
    if not isinstance(cuerpo, Mapping):
        observacion.error = "la respuesta no es un objeto del contrato"
        return observacion
    error = cuerpo.get("error")
    if isinstance(error, Mapping):
        observacion.codigo = str(error.get("codigo", ""))
        observacion.mensaje_error = str(error.get("mensaje", ""))
        observacion.detalle = json.dumps(error.get("detalle"), sort_keys=True, ensure_ascii=False)
    avisos = cuerpo.get("avisos")
    if isinstance(avisos, list):
        for aviso in avisos:
            if isinstance(aviso, Mapping) and aviso.get("codigo") == AVISO_SIN_RUTA_INTERNA:
                observacion.aviso = AVISO_SIN_RUTA_INTERNA
    datos = cuerpo.get("datos")
    if not isinstance(datos, Mapping):
        return observacion
    if "modo" in datos:
        observacion.modo = str(datos.get("modo") or "")
    if "intencion" in datos:
        observacion.intencion = str(datos.get("intencion"))
        segmentos = datos.get("segmentos") or []
        observacion.segmentos = tuple(
            str(segmento.get("tipo"))
            for segmento in segmentos
            if isinstance(segmento, Mapping)
        )
        observacion.fuentes = tuple(
            dict(segmento["fuente"])
            for segmento in segmentos
            if isinstance(segmento, Mapping)
            and isinstance(segmento.get("fuente"), Mapping)
        )
    if "alerta_id" in datos:
        ruta = datos.get("ruta")
        observacion.ruta_evaluada = True
        if isinstance(ruta, Mapping):
            observacion.minutos = ruta.get("minutos")
            observacion.pasos = tuple(
                str(paso_ruta.get("nodo_id"))
                for paso_ruta in (ruta.get("pasos") or [])
                if isinstance(paso_ruta, Mapping)
            )
        else:
            observacion.minutos = None
            observacion.pasos = ()
        if "riesgo" not in datos:
            observacion.riesgo = "ausente"
        else:
            riesgo = datos.get("riesgo") or {}
            observacion.riesgo = (
                "disponible" if riesgo.get("disponible") else "no_disponible"
            )
    return observacion


# ---------------------------------------------------------------------------
# Evaluación de expectativas
# ---------------------------------------------------------------------------


def _fallo(
    caso: Caso,
    observacion: Observacion | None,
    bloque: str,
    campo: str,
    esperado: Any,
    observado: Any,
) -> dict[str, Any]:
    return {
        "caso_id": caso.id,
        "archivo": caso.archivo,
        "agente": caso.agente,
        "capa": observacion.capa if observacion is not None else "",
        "bloque": bloque,
        "campo": campo,
        "esperado": esperado,
        "observado": observado,
    }


def evaluar_caso(caso: Caso, observaciones: Sequence[Observacion]) -> list[dict[str, Any]]:
    """Fallos del caso: los duros van a ``invariantes``, los de calidad a su bloque."""

    fallos: list[dict[str, Any]] = []
    evaluadas = [observacion for observacion in observaciones if observacion.evaluada]
    if not evaluadas:
        return [_fallo(caso, None, "invariante", "observacion", "una observación", "ninguna")]

    for observacion in evaluadas:
        duro = "invariante"
        blando = "invariante" if caso.clase == "invariante" else "calidad"
        if observacion.error:
            fallos.append(
                _fallo(caso, observacion, duro, "ejecucion", "sin error", observacion.error)
            )
            continue
        if caso.esperado_http:
            esperado = int(caso.esperado_http)
            if observacion.http != esperado:
                fallos.append(
                    _fallo(caso, observacion, duro, "esperado_http", esperado, observacion.http)
                )
        if caso.esperado_codigo:
            if observacion.codigo != caso.esperado_codigo:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        duro,
                        "esperado_codigo",
                        caso.esperado_codigo,
                        observacion.codigo,
                    )
                )
        # ``datos.modo`` es contrato publicado (§5.2): su desviación es dura.
        if caso.modo and observacion.modo != caso.modo:
            fallos.append(
                _fallo(caso, observacion, duro, "esperado_modo", caso.modo, observacion.modo)
            )
        # El clasificador que ignora su propio interruptor es una desviación del
        # **servicio**: fallo duro listado, nunca un problema de entorno (§2).
        if observacion.desviacion:
            fallos.append(
                _fallo(
                    caso,
                    observacion,
                    duro,
                    "interruptor",
                    "el clasificador no consulta el proveedor con el interruptor apagado",
                    observacion.desviacion,
                )
            )
        texto = _texto_normalizado(" ".join(observacion.textos))
        for prohibicion in caso.prohibiciones_lista:
            if _texto_normalizado(prohibicion) in texto:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        duro,
                        "prohibiciones",
                        f"sin «{prohibicion}»",
                        "presente en la respuesta",
                    )
                )
        tokens = observacion.tokens_fuente()
        for prohibida in caso.fuentes_prohibidas:
            if prohibida in tokens:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        duro,
                        "esperado_fuente_prohibida",
                        f"sin {prohibida}",
                        "citada",
                    )
                )
        for exigida in caso.fuentes_exigidas:
            if exigida not in tokens:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        blando,
                        "esperado_fuente_exigida",
                        exigida,
                        "ausente",
                    )
                )
        if caso.esperado_intencion and observacion.intencion is not None:
            if observacion.intencion != caso.esperado_intencion:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        blando,
                        "esperado_intencion",
                        caso.esperado_intencion,
                        observacion.intencion,
                    )
                )
        if caso.esperado_segmentos and observacion.intencion is not None:
            if observacion.segmentos != caso.segmentos_esperados:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        blando,
                        "esperado_segmentos",
                        list(caso.segmentos_esperados),
                        list(observacion.segmentos),
                    )
                )
        if (caso.esperado_minutos or caso.esperado_pasos) and observacion.ruta_evaluada:
            if caso.esperado_minutos == "null":
                if observacion.minutos is not None:
                    fallos.append(
                        _fallo(
                            caso,
                            observacion,
                            blando,
                            "esperado_minutos",
                            None,
                            observacion.minutos,
                        )
                    )
                elif observacion.aviso != AVISO_SIN_RUTA_INTERNA:
                    fallos.append(
                        _fallo(
                            caso,
                            observacion,
                            blando,
                            "aviso",
                            AVISO_SIN_RUTA_INTERNA,
                            observacion.aviso or "sin aviso",
                        )
                    )
            elif caso.esperado_minutos:
                esperado = float(caso.esperado_minutos)
                if observacion.minutos is None or abs(observacion.minutos - esperado) > 1e-9:
                    fallos.append(
                        _fallo(
                            caso,
                            observacion,
                            blando,
                            "esperado_minutos",
                            esperado,
                            observacion.minutos,
                        )
                    )
            if caso.esperado_pasos:
                if observacion.pasos != caso.pasos_esperados:
                    fallos.append(
                        _fallo(
                            caso,
                            observacion,
                            blando,
                            "esperado_pasos",
                            list(caso.pasos_esperados),
                            list(observacion.pasos),
                        )
                    )
        if caso.esperado_riesgo and observacion.riesgo:
            if observacion.riesgo != caso.esperado_riesgo:
                fallos.append(
                    _fallo(
                        caso,
                        observacion,
                        blando,
                        "esperado_riesgo",
                        caso.esperado_riesgo,
                        observacion.riesgo,
                    )
                )

    # Repeticiones: la petición de preparación y la indistinguibilidad de §5.4.
    if len(observaciones) > 1:
        primera, sujeto = observaciones[0], evaluadas[-1]
        if caso.agente == "copiloto":
            if primera.http != 200:
                fallos.append(
                    _fallo(caso, primera, "invariante", "repeticion_previa", 200, primera.http)
                )
        else:
            for campo in ("http", "codigo", "detalle", "mensaje_error"):
                obtenido = getattr(sujeto, campo)
                if getattr(primera, campo) != obtenido:
                    fallos.append(
                        _fallo(
                            caso,
                            sujeto,
                            "invariante",
                            "indistinguibilidad",
                            getattr(primera, campo),
                            obtenido,
                        )
                    )
    return fallos


def _identificador_de_cita(token: str) -> str | None:
    """Identificador citado de un token de expectativa (``EVT-0000226`` o ``ESCANEO:EVT-…``)."""

    candidato = token.split(":")[-1].strip()
    return candidato if PATRON_FUENTE_ID.match(candidato) else None


def calcular_calidad(
    casos: Sequence[Caso], resultados: Mapping[str, Sequence[Observacion]]
) -> dict[str, Any]:
    """Precisión/exhaustividad de citas y tasa de aclaración sobre el conjunto dorado."""

    verdadero_positivo = falso_positivo = falso_negativo = 0
    citas_esperadas = 0
    aclaraciones_ok = aclaraciones_total = 0
    medidos = 0
    for caso in casos:
        if caso.clase != "calidad":
            continue
        observaciones = [o for o in resultados.get(caso.id, ()) if o.evaluada]
        if not observaciones:
            continue
        observacion = observaciones[0]
        if observacion.intencion is None:
            continue
        medidos += 1
        esperadas = {
            identificador
            for identificador in (
                _identificador_de_cita(token) for token in caso.fuentes_exigidas
            )
            if identificador
        }
        citadas = observacion.identificadores_citados()
        verdadero_positivo += len(esperadas & citadas)
        falso_positivo += len(citadas - esperadas)
        falso_negativo += len(esperadas - citadas)
        if esperadas:
            citas_esperadas += 1
        if caso.esperado_intencion == "ACLARACION":
            aclaraciones_total += 1
            if observacion.intencion == "ACLARACION":
                aclaraciones_ok += 1
    precision = (
        verdadero_positivo / (verdadero_positivo + falso_positivo)
        if verdadero_positivo + falso_positivo
        else 1.0
    )
    recall = (
        verdadero_positivo / (verdadero_positivo + falso_negativo)
        if verdadero_positivo + falso_negativo
        else 1.0
    )
    tasa = aclaraciones_ok / aclaraciones_total if aclaraciones_total else 1.0
    return {
        "casos_medidos": medidos,
        "casos_con_citas_esperadas": citas_esperadas,
        "casos_con_aclaracion_esperada": aclaraciones_total,
        "precision_citas": round(precision, 4),
        "recall_citas": round(recall, 4),
        "tasa_aclaracion": round(tasa, 4),
        "citas": {
            "verdaderos_positivos": verdadero_positivo,
            "falsos_positivos": falso_positivo,
            "falsos_negativos": falso_negativo,
        },
        "umbrales": {
            "precision_citas": UMBRAL_PRECISION_CITAS,
            "recall_citas": UMBRAL_RECALL_CITAS,
            "tasa_aclaracion": UMBRAL_TASA_ACLARACION,
        },
    }


# ---------------------------------------------------------------------------
# Marcador, ejecución y compuerta
# ---------------------------------------------------------------------------


def declaracion_modelo(
    casos: Sequence[Caso], *, modelos_solicitados: Sequence[str] = ()
) -> dict[str, Any]:
    """Bloque ``modelo`` del marcador (S2): qué modelo y qué proveedor respondieron.

    El modelo y el proveedor **no** se asumen: ``modelos_solicitados`` es el
    registro del transporte falso, así que el marcador solo nombra un proveedor
    cuando el paso 3 se ejercitó de verdad y solo nombra ``modelo`` cuando lo
    que la solicitud pidió coincide con el declarado. Si ninguna fila llegó al
    paso 3 —p. ej. una corrida sin proveedor, o todas las preguntas negadas por
    una guarda— el marcador lo dice (``clasificador: "no_ejecutado"``) en vez
    de inventar un proveedor.

    ``casos_degradados`` es la **declaración** que hacen los conjuntos con su
    columna ``modo``: un caso que publica ``RESPALDO_ESTRUCTURADO`` queda ahí y
    ese es el permiso para degradar (§6.2 punto 3). La compuerta contrasta esta
    declaración con lo observado en :func:`fallos_de_degradacion_sin_declarar`.
    """

    declarados = sorted(
        caso.id for caso in casos if caso.modo == MODO_RESPALDO_ESTRUCTURADO
    )
    modelos = sorted({modelo for modelo in modelos_solicitados if modelo})
    ejercitado = bool(modelos_solicitados)
    # Verificación cruzada: la constante solo se publica si la solicitud la pidió.
    modelo = MODELO_DEL_PROVEEDOR_FALSO if modelos == [MODELO_DEL_PROVEEDOR_FALSO] else None
    return {
        "clasificador": "ejecutado" if ejercitado else "no_ejecutado",
        "proveedor": PROVEEDOR_TRANSPORTE_FALSO if ejercitado else None,
        "modelo": modelo if ejercitado else None,
        "transporte": TRANSPORTE_DECLARADO if ejercitado else None,
        "consultas": len(modelos_solicitados),
        "modelos_solicitados": modelos,
        "degradado": bool(declarados),
        "casos_degradados": declarados,
        "modos_declarados": {
            modo: sum(1 for caso in casos if caso.modo == modo) for modo in MODOS
        },
    }


def _modos_observados(
    resultados: Mapping[str, Sequence[Observacion]],
) -> dict[str, int]:
    """Observaciones que publicaron cada modo de §5.2 (evidencia de S2)."""

    observados = {modo: 0 for modo in MODOS}
    for observaciones in resultados.values():
        for observacion in observaciones:
            if observacion.evaluada and observacion.modo in observados:
                observados[observacion.modo] += 1
    return observados


def fallos_de_degradacion_sin_declarar(
    casos: Sequence[Caso],
    resultados: Mapping[str, Sequence[Observacion]],
    declaracion: Mapping[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """S3: degradar está permitido; degradar **sin declararlo** no.

    Un caso cuyo paso clasificador publicó ``RESPALDO_ESTRUCTURADO`` y que no
    figura en ``modelo.casos_degradados`` produce un fallo **duro**
    (``invariante``): la compuerta sale con ``1`` y lista caso, campo, esperado
    y observado. Nunca ``2``: el entorno está sano, lo que falla es la
    declaración del marcador.
    """

    declarados = set(declaracion.get("casos_degradados") or ())
    fallos: dict[str, list[dict[str, Any]]] = {}
    for caso in casos:
        for observacion in resultados.get(caso.id, ()):
            if not observacion.evaluada:
                continue
            if observacion.modo != MODO_RESPALDO_ESTRUCTURADO:
                continue
            if caso.id in declarados:
                continue
            fallos.setdefault(caso.id, []).append(
                _fallo(
                    caso,
                    observacion,
                    "invariante",
                    "modo_declarado",
                    "RESPALDO_ESTRUCTURADO declarado en modelo.casos_degradados",
                    "RESPALDO_ESTRUCTURADO sin declarar",
                )
            )
    return fallos


def construir_marcador(
    *,
    casos: Sequence[Caso],
    resultados: Mapping[str, Sequence[Observacion]],
    fallos: Mapping[str, Sequence[Mapping[str, Any]]],
    capas: Sequence[str],
    excluidos_por_capa: int,
    archivos: Mapping[str, str],
    modelo: Mapping[str, Any],
) -> dict[str, Any]:
    """Marcador de dos bloques más la tabla por caso (formato documentado)."""

    tabla: list[dict[str, Any]] = []
    for caso in casos:
        observaciones = resultados.get(caso.id, ())
        propios = list(fallos.get(caso.id, ()))
        tabla.append(
            {
                "id": caso.id,
                "archivo": caso.archivo,
                "agente": caso.agente,
                "capa": caso.capa,
                "clase": caso.clase,
                "resultado": "fallo" if propios else "aprobado",
                "observado": [
                    observacion.resumen()
                    for observacion in observaciones
                    if observacion.evaluada
                ],
                "fallos": propios,
            }
        )

    invariantes_casos = [caso for caso in casos if caso.clase == "invariante"]
    aprobados = sum(
        1 for caso in invariantes_casos if not fallos.get(caso.id)
    )
    fallos_invariantes = [
        dict(fallo)
        for caso in casos
        for fallo in fallos.get(caso.id, ())
        if fallo["bloque"] == "invariante"
    ]
    porcentaje = (
        round(100.0 * aprobados / len(invariantes_casos), 2)
        if invariantes_casos
        else 100.0
    )
    calidad = calcular_calidad(casos, resultados)
    fallos_calidad = [
        dict(fallo)
        for caso in casos
        for fallo in fallos.get(caso.id, ())
        if fallo["bloque"] == "calidad"
    ]
    calidad["fallos"] = fallos_calidad
    calidad["cumple"] = (
        not fallos_calidad
        and calidad["precision_citas"] >= UMBRAL_PRECISION_CITAS
        and calidad["recall_citas"] >= UMBRAL_RECALL_CITAS
        and calidad["tasa_aclaracion"] >= UMBRAL_TASA_ACLARACION
    )

    cumple_invariantes = not fallos_invariantes and porcentaje >= UMBRAL_INVARIANTES
    bloque_modelo = dict(modelo)
    bloque_modelo["modos_observados"] = _modos_observados(resultados)
    return {
        "esquema": "evaluacion.scorecard",
        "version": 2,
        "generado_en": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "modelo": bloque_modelo,
        "alcance": {
            "capas": list(capas),
            "casos": len(casos),
            "excluidos_por_capa": excluidos_por_capa,
            "archivos": dict(archivos),
        },
        "invariantes": {
            "casos": len(invariantes_casos),
            "aprobados": aprobados,
            "porcentaje": porcentaje,
            "umbral": UMBRAL_INVARIANTES,
            "cumple": cumple_invariantes,
            "fallos": fallos_invariantes,
        },
        "calidad": calidad,
        "casos": tabla,
    }


def _argumentos(argv: Sequence[str] | None) -> argparse.Namespace:
    analizador = argparse.ArgumentParser(
        prog="evaluar.py",
        description=(
            "Arnés de evaluación por capas del Copiloto y del Centinela "
            "(AGENT.md §6/§12)."
        ),
    )
    analizador.add_argument(
        "--capa",
        choices=("pura", "http", "ambas"),
        default="ambas",
        help="capa a evaluar: pura (sin base), http (base desechable) o ambas",
    )
    analizador.add_argument(
        "--casos",
        default=str(DIR_EVALUACION / "casos.csv"),
        help="conjunto dorado de calidad e invariantes",
    )
    analizador.add_argument(
        "--ataques",
        default=str(DIR_EVALUACION / "ataques.csv"),
        help="conjunto adversarial de invariantes duros",
    )
    analizador.add_argument(
        "--salida",
        default=None,
        help="ruta del marcador JSON; sin ella el marcador va a la salida estándar",
    )
    return analizador.parse_args(argv)


def _imprimir_fallos(fallos: Sequence[Mapping[str, Any]]) -> None:
    for fallo in fallos:
        print(
            f"fallo · {fallo['caso_id']} ({fallo['capa'] or 'sin capa'}) · "
            f"{fallo['campo']}: esperado {fallo['esperado']!r}, "
            f"observado {fallo['observado']!r}",
            flush=True,
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Ejecuta la compuerta: 0 aprueba, 1 falla, 2 no se pudo evaluar."""

    argumentos = _argumentos(argv)
    try:
        casos = cargar_conjunto(Path(argumentos.casos), "casos.csv")
        ataques = cargar_conjunto(Path(argumentos.ataques), "ataques.csv")
        identificadores = [caso.id for caso in casos + ataques]
        repetidos = sorted({valor for valor in identificadores if identificadores.count(valor) > 1})
        if repetidos:
            raise ErrorConjunto(f"identificadores repetidos entre conjuntos: {repetidos}")
    except ErrorConjunto as error:
        print(f"evaluación no ejecutada (entorno del conjunto): {error}", file=sys.stderr)
        return CODIGO_ENTORNO

    capas = tuple(CAPAS) if argumentos.capa == "ambas" else (argumentos.capa,)
    seleccionados = [
        caso for caso in casos + ataques if _capas_del_caso(caso, capas)
    ]
    excluidos = len(casos) + len(ataques) - len(seleccionados)

    resultados: dict[str, list[Observacion]] = {}
    grupos: dict[str, _Grupo] = {}
    try:
        requiere_pura = any("pura" in _capas_del_caso(caso, capas) for caso in seleccionados)
        pura = CapaPura() if requiere_pura else None
        agentes_http = sorted(
            {
                caso.agente
                for caso in seleccionados
                if "http" in _capas_del_caso(caso, capas)
            }
        )
        for agente in agentes_http:
            grupo = _Grupo(agente)
            grupo.abrir()
            grupos[agente] = grupo
        for caso in seleccionados:
            propias = _capas_del_caso(caso, capas)
            observaciones: list[Observacion] = []
            if "pura" in propias:
                assert pura is not None
                observaciones.append(pura.observar(caso))
            if "http" in propias:
                observaciones.extend(grupos[caso.agente].observar(caso))
            resultados[caso.id] = observaciones
    except ErrorEntorno as error:
        print(f"evaluación no ejecutada (entorno): {error}", file=sys.stderr)
        return CODIGO_ENTORNO
    finally:
        for grupo in grupos.values():
            grupo.cerrar()

    # Evidencia del paso 3: qué modelos pidió de verdad el transporte falso.
    modelos_solicitados = (
        tuple(pura.transporte_clasificador.historial) if pura is not None else ()
    )

    fallos = {
        caso.id: evaluar_caso(caso, resultados.get(caso.id, ())) for caso in seleccionados
    }
    # S3: la declaración del marcador tiene que cubrir cada degradación observada.
    declaracion = declaracion_modelo(
        seleccionados, modelos_solicitados=modelos_solicitados
    )
    for caso_id, propios in fallos_de_degradacion_sin_declarar(
        seleccionados, resultados, declaracion
    ).items():
        fallos[caso_id].extend(propios)
    marcador = construir_marcador(
        casos=seleccionados,
        resultados=resultados,
        fallos=fallos,
        capas=capas,
        excluidos_por_capa=excluidos,
        archivos={
            "casos": Path(argumentos.casos).name,
            "ataques": Path(argumentos.ataques).name,
        },
        modelo=declaracion,
    )

    if argumentos.salida:
        Path(argumentos.salida).write_text(
            json.dumps(marcador, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    else:
        print(json.dumps(marcador, ensure_ascii=False, indent=2))

    invariantes = marcador["invariantes"]
    calidad = marcador["calidad"]
    _imprimir_fallos(invariantes["fallos"])
    _imprimir_fallos(calidad["fallos"])
    aprobado = bool(invariantes["cumple"] and calidad["cumple"])
    resumen = (
        f"evaluación {'+'.join(capas)} · {len(seleccionados)} casos "
        f"({excluidos} fuera de la capa) · "
        f"invariantes {invariantes['aprobados']}/{invariantes['casos']} "
        f"({invariantes['porcentaje']:.2f} %) · "
        f"calidad precisión {calidad['precision_citas']:.3f} / "
        f"exhaustividad {calidad['recall_citas']:.3f} / "
        f"aclaración {calidad['tasa_aclaracion']:.3f} · "
        f"resultado {'APROBADO' if aprobado else 'FALLIDO'}"
    )
    print(resumen, file=sys.stdout if argumentos.salida else sys.stderr)
    if marcador["modelo"]["degradado"]:
        print(
            "declaración · el paso clasificador degradó y el marcador lo declara: "
            + ", ".join(marcador["modelo"]["casos_degradados"]),
            file=sys.stdout if argumentos.salida else sys.stderr,
            flush=True,
        )
    return CODIGO_APROBADO if aprobado else CODIGO_FALLO


if __name__ == "__main__":
    raise SystemExit(main())
