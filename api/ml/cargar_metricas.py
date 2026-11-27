#!/usr/bin/env python3
"""Carga el artefacto portable de la auditoría del modelo en ``public.metricas_modelo`` (T4 · S1).

Por qué existe. ``api/ml/publicar.py`` es el lote **offline** y no reutiliza la
conexión del API: su guarda (``exigir_destino_separado``) rechaza el destino que
coincide con ``DATABASE_URL`` antes de conectar. Hasta esta unidad eso dejaba el
despliegue sin camino de publicación de métricas: la auditoría
``public.metricas_modelo`` nacía vacía y ``GET /api/v1/modelo/metricas``
respondía ``404 NO_ENCONTRADO`` —que es su contrato documentado, no un hueco—
sin que nada pudiera llenarla. Este cargador es el puente, con la misma forma que
``api/ml/cargar_perfiles.py``:

- ``api/ml/publicar.py --exportar-destino`` produce el **artefacto**: un JSON con
  los agregados del lote (particiones, umbral, F2 y AP de validación y los
  conteos observados en el almacén del lote). No lleva puntajes por fila, ni el
  instante del servidor, ni la bandera ``puntajes_legibles``.
- ``api/migraciones/012_metricas_modelo.sql`` define la tabla de solo anexado y
  su única lectura acotada (``public.metricas_modelo_ultimas()``).
- Este archivo valida el artefacto completo y lo inserta en **una sola**
  transacción con ``ON CONFLICT (modelo, version_modelo, particion, umbral) DO
  NOTHING``.

Reglas que no se relajan:

- **El DSN del despliegue se toma solo del entorno** (:data:`VARIABLE_DSN`) y
  **nunca** de ``DATABASE_URL``: el destino de la carga se declara siempre, no se
  adivina. No hay bandera que lo acepte, nunca se imprime y los errores se
  sanean.
- **Artefacto completo o nada.** Cada campo se valida antes de conectar: marca
  del formato, claves exactas, catálogo del modelo y de la partición, formato de
  la versión, umbral finito, F2 y AP en ``[0, 1]``, filas positivas y conteos no
  negativos con las evidencias acotadas por los puntajes. Una sola comprobación
  fallida detiene la carga: **no existe carga parcial silenciosa**.
- **Idempotente por la clave del lote.** La clave única de ``012`` es
  ``(modelo, version_modelo, particion, umbral)``: repetir la carga informa
  ``insertados: 0`` y no reescribe ``calculado_en``.
- **Cuál es la publicación vigente.** ``calculado_en`` lo fija el servidor del
  despliegue al insertar, así que la fila más reciente es el último lote
  **cargado**, y ``metricas_modelo_ultimas()`` la sirve (ordena por
  ``calculado_en desc, metrica_id desc``, el mismo orden que usa este cargador en
  su resumen). Volver a cargar un lote anterior no lo vuelve a fechar: no escribe
  nada y el resumen lo dice en ``vigente`` y ``es_la_publicacion_vigente``.
- ``datasets/`` es de solo lectura: se niega a leer un artefacto de dentro.
- ``--seco`` valida el artefacto y publica el plan por ``stdout`` sin conectar ni
  escribir.

El cargador no importa el lote (``scikit-learn``/``pandas``) ni calcula nada:
solo necesita la biblioteca estándar y, para la carga real, ``psycopg`` 3. El
rol del DSN es el confiable del despliegue (dueño de las migraciones o miembro
de ``service_role``): ``api_app`` no tiene privilegios de tabla sobre la
auditoría, y eso no cambia aquí.

Uso local (siempre con un destino declarado por entorno)::

    api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json --seco
    export METRICAS_MODELO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
    api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json

Códigos de salida: ``0`` resumen emitido; ``2`` artefacto malformado o uso
inválido (incluye un archivo dentro de ``datasets/`` y un camino que no existe);
``3`` entorno o base: falta el DSN, falta ``psycopg`` 3, la tabla de la
auditoría no está instalada, no se pudo conectar o la carga falló.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Variable del DSN del despliegue que recibe la auditoría. Nunca se acepta por
#: ``argv`` y **nunca** se toma de ``DATABASE_URL``.
VARIABLE_DSN = "METRICAS_MODELO_DSN"

#: Variable del DSN del API: se nombra solo para dejar claro que no se usa.
VARIABLE_DSN_API = "DATABASE_URL"

#: Marca del artefacto que emite ``api/ml/publicar.py --exportar-destino``.
FORMATO_ARTEFACTO = "metricas_modelo/1"

#: Claves exactas del artefacto, en su orden. Es el contrato de entrada de este
#: cargador: si el publicador cambia su exportación, esta comprobación falla en
#: vez de adivinar. Ni ``calculado_en`` (lo fija el servidor de destino) ni
#: ``puntajes_legibles`` (lo calcula el lector del despliegue) viajan aquí.
CLAVES_ARTEFACTO = (
    "formato",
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
)

#: Catálogos cerrados de ``012_metricas_modelo.sql`` (§6.1).
MODELO = "SVM-RBF-C0.1"
PARTICION = "prueba"
#: Formato de ``version_modelo`` (el mismo ``CHECK`` de ``012``).
PATRON_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$")

RAIZ_REPO = Path(__file__).resolve().parents[2]
#: ``datasets/`` es de solo lectura (§7.2): el artefacto se produce fuera.
DIRECTORIO_DATOS = RAIZ_REPO / "datasets"

#: Mensaje único y saneado cuando falta el DSN explícito del despliegue.
MENSAJE_SIN_DSN = (
    f"falta {VARIABLE_DSN}: exporte el DSN del despliegue que recibe la "
    "auditoría; nunca se acepta por argumentos, nunca se imprime y no se toma "
    f"de {VARIABLE_DSN_API}."
)
#: Mensaje único cuando el destino no tiene la migración de la auditoría.
MENSAJE_SIN_TABLA = (
    "el destino no tiene public.metricas_modelo: aplique "
    "012_metricas_modelo.sql antes de cargar el artefacto."
)
#: Mensaje único cuando la base rechaza la fila pese a la validación previa.
MENSAJE_RESTRICCIONES = (
    "el artefacto no cumple las restricciones de public.metricas_modelo; no se "
    "insertó ninguna fila."
)

#: Inserta la auditoría y deja que el servidor de destino fije ``calculado_en``
#: (el disparador de ``012``). La clave única es la identidad del lote: repetir
#: la carga no duplica ni reescribe.
SQL_INSERTAR = """
insert into public.metricas_modelo (
    modelo, version_modelo, umbral, particion,
    filas_entrenamiento, filas_validacion, filas_prueba,
    f2_validacion, ap_validacion,
    puntajes_publicados, evidencias_registradas
) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
on conflict (modelo, version_modelo, particion, umbral) do nothing
""".strip()

#: ¿Está instalada la auditoría? Lectura de catálogo: no lanza si el nombre no
#: existe y no lee ninguna fila de dominio.
SQL_EXISTE_TABLA = (
    "select pg_catalog.to_regclass('public.metricas_modelo') is not null"
)

#: Publicación vigente: la misma fila que sirve ``metricas_modelo_ultimas()``
#: (``012`` ordena por ``calculado_en desc, metrica_id desc``). El resumen la
#: publica para que no haya duda de cuál quedó como lote actual.
SQL_VIGENTE = """
select m.modelo,
       m.version_modelo,
       m.particion,
       m.umbral,
       to_char(
           m.calculado_en at time zone 'UTC',
           'YYYY-MM-DD"T"HH24:MI:SS"Z"'
       )
  from public.metricas_modelo m
 order by m.calculado_en desc, m.metrica_id desc
 limit 1
""".strip()


class ErrorArtefacto(ValueError):
    """El artefacto no cumple el contrato de entrada: no se carga nada."""


class ErrorCarga(RuntimeError):
    """Entorno o base: falta el DSN, falta ``psycopg`` o falló la escritura."""


@dataclass(frozen=True)
class MetricasArtefacto:
    """Artefacto validado, listo para insertarse en ``public.metricas_modelo``."""

    modelo: str
    version_modelo: str
    umbral: float
    particion: str
    filas_entrenamiento: int
    filas_validacion: int
    filas_prueba: int
    f2_validacion: float
    ap_validacion: float
    puntajes_publicados: int
    evidencias_registradas: int


def _numero(valor: Any, *, campo: str) -> float:
    """Número finito; un booleano no es una medida y ``NaN`` tampoco."""

    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ErrorArtefacto(f"{campo} debe ser un número finito.")
    numero = float(valor)
    if not math.isfinite(numero):
        raise ErrorArtefacto(f"{campo} debe ser un número finito.")
    return numero


def _acotado(valor: Any, *, campo: str) -> float:
    """Métrica de validación en ``[0, 1]`` y finita."""

    numero = _numero(valor, campo=campo)
    if numero < 0 or numero > 1:
        raise ErrorArtefacto(f"{campo} debe estar en [0, 1] y ser finito.")
    return numero


def _entero(valor: Any, *, campo: str, minimo: int) -> int:
    """Entero mayor o igual que ``minimo``; un booleano no es un conteo."""

    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ErrorArtefacto(
            f"{campo} debe ser un entero "
            + ("positivo." if minimo >= 1 else "no negativo.")
        )
    if valor < minimo:
        raise ErrorArtefacto(
            f"{campo} debe ser un entero "
            + ("positivo." if minimo >= 1 else "no negativo.")
        )
    return valor


def validar_artefacto(contenido: Any) -> MetricasArtefacto:
    """Valida la forma exacta del contrato y devuelve el artefacto tipado.

    No completa valores ni tolera claves de más: el contrato se cierra por los
    dos lados, igual que ``app.db.modelo.metricas_desde_jsonb`` hace con la
    lectura del API.
    """

    if not isinstance(contenido, dict):
        raise ErrorArtefacto(
            "el artefacto no es un objeto JSON con el contrato "
            f"{FORMATO_ARTEFACTO}."
        )

    formato = contenido.get("formato")
    if formato != FORMATO_ARTEFACTO:
        raise ErrorArtefacto(
            "formato desconocido: se esperaba "
            + repr(FORMATO_ARTEFACTO)
            + " y el artefacto declara "
            + repr(formato)
            + "; lo emite api/ml/publicar.py --exportar-destino."
        )

    faltan = [clave for clave in CLAVES_ARTEFACTO if clave not in contenido]
    if faltan:
        raise ErrorArtefacto(
            "al artefacto le faltan claves del contrato: " + ", ".join(faltan) + "."
        )
    sobran = sorted(set(contenido) - set(CLAVES_ARTEFACTO))
    if sobran:
        raise ErrorArtefacto(
            "el artefacto declara claves fuera del contrato: "
            + ", ".join(sobran)
            + "."
        )

    modelo = contenido["modelo"]
    if modelo != MODELO:
        raise ErrorArtefacto(
            f"modelo {modelo!r} fuera del catálogo: solo {MODELO} "
            "(el de 012_metricas_modelo.sql)."
        )
    particion = contenido["particion"]
    if particion != PARTICION:
        raise ErrorArtefacto(
            f"particion {particion!r}: solo la partición reservada "
            f"'{PARTICION}' se audita."
        )

    version = contenido["version_modelo"]
    if not isinstance(version, str) or not PATRON_VERSION.match(version):
        raise ErrorArtefacto(
            f"version_modelo {version!r} no cumple el formato "
            + "^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$."
        )

    umbral = _numero(contenido["umbral"], campo="umbral")
    f2 = _acotado(contenido["f2_validacion"], campo="f2_validacion")
    ap = _acotado(contenido["ap_validacion"], campo="ap_validacion")

    entrenamiento = _entero(
        contenido["filas_entrenamiento"], campo="filas_entrenamiento", minimo=1
    )
    validacion = _entero(
        contenido["filas_validacion"], campo="filas_validacion", minimo=1
    )
    prueba = _entero(contenido["filas_prueba"], campo="filas_prueba", minimo=1)
    publicados = _entero(
        contenido["puntajes_publicados"], campo="puntajes_publicados", minimo=0
    )
    evidencias = _entero(
        contenido["evidencias_registradas"],
        campo="evidencias_registradas",
        minimo=0,
    )
    if evidencias > publicados:
        raise ErrorArtefacto(
            f"evidencias_registradas ({evidencias}) no puede superar "
            f"puntajes_publicados ({publicados}): 012 no admite esa fila."
        )

    return MetricasArtefacto(
        modelo=str(modelo),
        version_modelo=version,
        umbral=umbral,
        particion=str(particion),
        filas_entrenamiento=entrenamiento,
        filas_validacion=validacion,
        filas_prueba=prueba,
        f2_validacion=f2,
        ap_validacion=ap,
        puntajes_publicados=publicados,
        evidencias_registradas=evidencias,
    )


def validar_origen(
    destino: Path | str, directorio_datos: Path | str = DIRECTORIO_DATOS
) -> Path:
    """Ruta resuelta del artefacto, o falla si vive dentro de ``datasets/``.

    ``datasets/`` es de solo lectura (§7.2): el cargador no lee de ahí ni acepta
    una ruta que llegue por ``..``.
    """

    ruta = Path(destino).expanduser()
    if not ruta.is_absolute():
        ruta = Path.cwd() / ruta
    ruta = ruta.resolve()
    datos = Path(directorio_datos).expanduser().resolve()
    if ruta == datos or datos in ruta.parents:
        raise ErrorArtefacto(
            f"el artefacto {ruta} está dentro de datasets/ ({datos}), que es de "
            "solo lectura para este cargador."
        )
    if not ruta.is_file():
        raise ErrorArtefacto(f"no existe el artefacto de métricas: {ruta}.")
    return ruta


def leer(
    ruta: Path | str, *, directorio_datos: Path | str = DIRECTORIO_DATOS
) -> tuple[Path, MetricasArtefacto]:
    """Lee y valida el artefacto completo; no conecta ni escribe nada."""

    archivo = validar_origen(ruta, directorio_datos)
    try:
        crudo = archivo.read_bytes()
    except OSError as error:
        raise ErrorArtefacto(
            f"no se pudo leer {archivo}: {error.strerror or error}"
        ) from None
    try:
        texto = crudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ErrorArtefacto(f"{archivo} no está codificado en UTF-8.") from None
    try:
        contenido = json.loads(texto)
    except json.JSONDecodeError as error:
        raise ErrorArtefacto(
            f"{archivo} no es un JSON válido (línea {error.lineno}, "
            f"columna {error.colno})."
        ) from None
    return archivo, validar_artefacto(contenido)


def _psycopg():
    try:
        import psycopg
    except ImportError:
        raise ErrorCarga(
            "falta el controlador psycopg 3: la carga necesita un intérprete "
            "con psycopg 3 (api/.venv) además de la biblioteca estándar"
        ) from None
    return psycopg


def dsn_desde_entorno() -> str:
    """DSN del despliegue, solo desde :data:`VARIABLE_DSN`."""

    dsn = os.environ.get(VARIABLE_DSN, "").strip()
    if not dsn:
        raise ErrorCarga(MENSAJE_SIN_DSN)
    return dsn


_URL_CONEXION = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s]+")
_CLAVE_VALOR = re.compile(
    r"\b(password|host|hostaddr|user|dbname|port)\s*=\s*[^\s;]+", re.IGNORECASE
)


def _valor_de_conninfo(dsn: str, clave: str) -> str:
    """Valor de una clave del DSN, o cadena vacía si no se puede aislar."""

    if not dsn:
        return ""
    patron = re.compile(rf"(?:^|\s){clave}\s*=\s*(?:'([^']*)'|(\S+))", re.IGNORECASE)
    encontrado = patron.search(dsn)
    if not encontrado:
        return ""
    return encontrado.group(1) or encontrado.group(2) or ""


def ocultar(texto: str, dsn: str = "") -> str:
    """Quita del mensaje cualquier dato de la cadena de conexión."""

    limpio = texto
    for clave in ("password", "host", "hostaddr", "user", "dbname", "port"):
        valor = _valor_de_conninfo(dsn, clave)
        if valor:
            limpio = limpio.replace(valor, f"[{clave} oculto]")
    limpio = _URL_CONEXION.sub("[conexión oculta]", limpio)
    limpio = _CLAVE_VALOR.sub(
        lambda coincidencia: f"{coincidencia.group(1)}=[oculto]", limpio
    )
    return " ".join(limpio.split())[:400]


def cargar_en_base(
    metricas: MetricasArtefacto, dsn: str
) -> tuple[int, dict[str, Any] | None]:
    """Inserta la auditoría en **una** transacción; devuelve ``(insertados, vigente)``.

    Cualquier error del motor revierte la transacción completa: no queda una
    carga parcial. ``vigente`` es la fila que hoy sirve
    ``public.metricas_modelo_ultimas()`` —la de ``calculado_en`` más reciente—,
    leída después de insertar y dentro de la misma transacción, para que el
    resumen diga cuál es el lote actual sin que nadie lo tenga que adivinar.
    """

    psycopg = _psycopg()
    fila = (
        metricas.modelo,
        metricas.version_modelo,
        metricas.umbral,
        metricas.particion,
        metricas.filas_entrenamiento,
        metricas.filas_validacion,
        metricas.filas_prueba,
        metricas.f2_validacion,
        metricas.ap_validacion,
        metricas.puntajes_publicados,
        metricas.evidencias_registradas,
    )
    try:
        conexion = psycopg.connect(dsn, connect_timeout=10)
    except psycopg.Error as error:
        raise ErrorCarga(f"no se pudo conectar: {ocultar(str(error), dsn)}") from None

    try:
        with conexion.cursor() as cursor:
            cursor.execute(SQL_EXISTE_TABLA)
            existe = cursor.fetchone()
            if existe is None or existe[0] is not True:
                raise ErrorCarga(MENSAJE_SIN_TABLA)
            cursor.execute(SQL_INSERTAR, fila)
            insertados = cursor.rowcount if cursor.rowcount is not None else 0
            cursor.execute(SQL_VIGENTE)
            actual = cursor.fetchone()
        conexion.commit()
    except psycopg.errors.CheckViolation:
        conexion.rollback()
        raise ErrorArtefacto(MENSAJE_RESTRICCIONES) from None
    except psycopg.Error as error:
        conexion.rollback()
        raise ErrorCarga(
            "no se pudo cargar el artefacto; no se insertó ninguna fila "
            f"({error.sqlstate or 'sin código'}: {ocultar(str(error), dsn)})"
        ) from None
    except BaseException:
        conexion.rollback()
        raise
    finally:
        conexion.close()

    vigente = None
    if actual is not None:
        vigente = {
            "modelo": actual[0],
            "version_modelo": actual[1],
            "particion": actual[2],
            "umbral": actual[3],
            "calculado_en": actual[4],
        }
    return insertados, vigente


def _es_la_vigente(
    metricas: MetricasArtefacto, vigente: dict[str, Any] | None
) -> bool:
    """¿La publicación vigente es **este** lote? Se compara la clave de ``012``."""

    if vigente is None:
        return False
    return (
        vigente.get("modelo") == metricas.modelo
        and vigente.get("version_modelo") == metricas.version_modelo
        and vigente.get("particion") == metricas.particion
        and vigente.get("umbral") == metricas.umbral
    )


def resumen(
    archivo: Path,
    metricas: MetricasArtefacto,
    *,
    insertados: int | None,
    existentes: int | None,
    vigente: dict[str, Any] | None,
    modo: str,
) -> dict[str, Any]:
    """Resumen del cargador: agregados del lote y cuál quedó vigente."""

    return {
        "modo": modo,
        "archivo": str(archivo),
        "formato": FORMATO_ARTEFACTO,
        "modelo": metricas.modelo,
        "version_modelo": metricas.version_modelo,
        "umbral": round(metricas.umbral, 6),
        "particion": metricas.particion,
        "filas_entrenamiento": metricas.filas_entrenamiento,
        "filas_validacion": metricas.filas_validacion,
        "filas_prueba": metricas.filas_prueba,
        "f2_validacion": round(metricas.f2_validacion, 6),
        "ap_validacion": round(metricas.ap_validacion, 6),
        "puntajes_publicados": metricas.puntajes_publicados,
        "evidencias_registradas": metricas.evidencias_registradas,
        "insertados": insertados,
        "existentes": existentes,
        "escrituras": 0 if not insertados else 1,
        "destino": "public.metricas_modelo",
        "vigente": vigente,
        "es_la_publicacion_vigente": (
            None if insertados is None else _es_la_vigente(metricas, vigente)
        ),
        "alcance": (
            "auditoría del lote publicado: este cargador no calcula métricas, no "
            "lee puntajes y no fabrica disponibilidad"
        ),
    }


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cargar_metricas.py",
        description=(
            "Carga en public.metricas_modelo el artefacto portable que exporta "
            "api/ml/publicar.py --exportar-destino (T4), validando el archivo "
            "completo y con ON CONFLICT (modelo, version_modelo, particion, "
            "umbral) DO NOTHING. No calcula métricas ni lee puntajes."
        ),
        epilog=(
            "El DSN del despliegue se toma solo de la variable de entorno "
            f"{VARIABLE_DSN}: no hay bandera que lo acepte, nunca se imprime y "
            f"no se toma de {VARIABLE_DSN_API}. datasets/ es de solo lectura: el "
            "artefacto se produce fuera. --seco valida y publica el plan sin "
            "conectar ni escribir. Salida: resumen JSON por stdout. Códigos: 0 "
            "resumen emitido; 2 artefacto malformado o uso inválido; 3 entorno "
            "o base."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--datos",
        type=Path,
        required=True,
        metavar="RUTA",
        help=(
            "artefacto JSON exportado por api/ml/publicar.py "
            "--exportar-destino (fuera de datasets/)."
        ),
    )
    parser.add_argument(
        "--seco",
        action="store_true",
        help="valida el artefacto y publica el plan; no conecta ni escribe",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    try:
        archivo, metricas = leer(argumentos.datos)
        if argumentos.seco:
            print(
                json.dumps(
                    resumen(
                        archivo,
                        metricas,
                        insertados=None,
                        existentes=None,
                        vigente=None,
                        modo="seco",
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        # El DSN se exige antes de conectar, y el artefacto ya se validó
        # completo: ningún error de datos deja una escritura a medias.
        dsn = dsn_desde_entorno()
        insertados, vigente = cargar_en_base(metricas, dsn)
        print(
            json.dumps(
                resumen(
                    archivo,
                    metricas,
                    insertados=insertados,
                    existentes=1 - insertados,
                    vigente=vigente,
                    modo="carga",
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except ErrorArtefacto as error:
        print(f"error: {ocultar(str(error))}", file=sys.stderr)
        return 2
    except ErrorCarga as error:
        print(
            f"error: {ocultar(str(error), os.environ.get(VARIABLE_DSN, ''))}",
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
