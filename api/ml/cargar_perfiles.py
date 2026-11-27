#!/usr/bin/env python3
"""Carga el CSV de perfiles retrospectivos por vuelo en ``interno.perfil_vuelo`` (T26 · S7).

Norma: ``AGENT.md`` §6.1 («K-Means queda separado. Es análisis retrospectivo por
vuelo, no un insumo de esta ruta. Se materializa en lote
(`interno.perfil_vuelo`)…») y §7.1 (``interno.perfil_vuelo`` | ``vuelo_id`` |
K-Means en lote). Este cargador es solo el puente entre las dos mitades ya
commiteadas:

- ``api/ml/kmeans.py`` (T24) calcula los perfiles y, con
  ``--exportar-destino``, escribe un CSV plano con las columnas de
  :data:`COLUMNAS_EXPORTACION`. Ese lote **no** escribe la base.
- ``api/migraciones/013_perfil_vuelo.sql`` define la tabla append-only y el
  único lector acotado ``public.perfil_vuelo_de(text)``.
- Este archivo lee el CSV, lo valida completo y lo inserta en **una sola**
  transacción con ``ON CONFLICT (vuelo_id) DO NOTHING``.

Reglas que no se relajan:

- **El DSN se toma solo del entorno** (:data:`VARIABLE_DSN`). No hay bandera que
  lo acepte, nunca se imprime y los errores se sanean.
- **Archivo completo o nada.** Cada fila se valida antes de conectar: formato de
  ``vuelo_id``, pertenencia al catálogo commiteado
  (``datasets/base/vuelos.csv``), ``vuelo_id`` único en el archivo, ``perfil`` y
  ``cluster`` enteros coherentes, ``etiqueta`` acotada, ``k`` y ``silueta``
  válidos y un único ``protocolo``/``k``/``silueta`` por archivo (un archivo es
  un lote). Una sola fila inválida detiene el archivo entero: **no existe carga
  parcial silenciosa**, ni siquiera de las filas válidas anteriores.
- **Idempotente por clave natural.** ``ON CONFLICT (vuelo_id) DO NOTHING``:
  repetir la carga informa ``insertados: 0`` y no escribe nada. Como la clave de
  ``interno.perfil_vuelo`` es ``vuelo_id`` (§7.1) y la tabla es append-only, un
  lote nuevo **no** reescribe el perfil ya cargado; el resumen lo informa en
  ``existentes``.
- **``datasets/`` es de solo lectura.** Se niega a leer un archivo de dentro de
  ``datasets/`` (también a través de ``..``): el CSV de exportación vive fuera.
- **``--seco``** valida y publica el plan por ``stdout`` sin conectar ni
  escribir.

El cargador no importa ``kmeans.py`` ni sus dependencias (pandas/sklearn): solo
necesita la biblioteca estándar y, para la carga real, ``psycopg`` 3.

Uso local (nunca contra una base viva desde este repositorio)::

    api/.venv/bin/python api/ml/cargar_perfiles.py --datos /tmp/perfil_vuelo.csv --seco
    export PERFIL_VUELO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
    api/.venv/bin/python api/ml/cargar_perfiles.py --datos /tmp/perfil_vuelo.csv

Códigos de salida: ``0`` resumen emitido; ``2`` datos malformados o uso
inválido (incluye un vuelo fuera del catálogo, un archivo dentro de ``datasets/``
y una tabla de destino inexistente); ``3`` entorno o base: falta el DSN, falta
``psycopg`` 3, no se pudo conectar o la carga falló.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Variable del DSN del destino. Nunca se acepta por ``argv``.
VARIABLE_DSN = "PERFIL_VUELO_DSN"

#: Columnas del CSV de exportación de ``api/ml/kmeans.py``
#: (``COLUMNAS_EXPORTACION``). Es el contrato de entrada de este cargador: si el
#: lote cambia su exportación, esta comprobación falla en vez de adivinar.
COLUMNAS_EXPORTACION = (
    "vuelo_id",
    "perfil",
    "cluster",
    "etiqueta",
    "k",
    "silueta",
    "protocolo",
)

#: Formato de ``vuelo_id`` (§4.2).
PATRON_VUELO = re.compile(r"^VUE-[0-9]{4}$")
#: Formato del protocolo del lote (el mismo de ``013_perfil_vuelo.sql``). El
#: protocolo real es ``kmeans++/semilla42/n_init50/sklearn1.9.1``: admite ``+``.
PATRON_PROTOCOLO = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+/-]{0,63}$")
#: Longitud máxima de la etiqueta (el ``CHECK`` de ``013`` usa 160).
LARGO_MAXIMO_ETIQUETA = 160
#: Prefijo del identificador de lote derivado del contenido del archivo.
PREFIJO_LOTE = "kmeans-"

RAIZ_REPO = Path(__file__).resolve().parents[2]
DIRECTORIO_DATOS = RAIZ_REPO / "datasets"
#: Catálogo commiteado de vuelos (§7.1): fuente de la validación de pertenencia.
RUTA_CATALOGO = DIRECTORIO_DATOS / "base" / "vuelos.csv"

#: Inserta el perfil y deja que la base fije ``calculado_en`` (§2 de ``013``).
SQL_INSERTAR = """
insert into interno.perfil_vuelo (
    vuelo_id, perfil, etiqueta, silueta, version_modelo, lote
) values (%s, %s, %s, %s, %s, %s)
on conflict (vuelo_id) do nothing
""".strip()


class ErrorPerfil(ValueError):
    """Datos que no cumplen el contrato del lote: no se carga nada."""


class ErrorCarga(RuntimeError):
    """Entorno o base: falta el DSN, falta ``psycopg`` o falló la escritura."""


@dataclass(frozen=True)
class FilaPerfil:
    """Una fila validada del CSV, lista para insertarse."""

    vuelo_id: str
    perfil: int
    cluster: int
    etiqueta: str
    k: int
    silueta: float
    protocolo: str


@dataclass(frozen=True)
class Lote:
    """El archivo validado completo: sus filas y la identidad del lote."""

    archivo: Path
    filas: tuple[FilaPerfil, ...]
    lote: str

    @property
    def k(self) -> int:
        return self.filas[0].k

    @property
    def silueta(self) -> float:
        return self.filas[0].silueta

    @property
    def protocolo(self) -> str:
        return self.filas[0].protocolo

    @property
    def perfiles(self) -> int:
        return len({fila.perfil for fila in self.filas})


def _entero(valor: Any, *, campo: str, posicion: int, minimo: int) -> int:
    """Entero canónico (sin ``.0`` ni espacios) mayor o igual que ``minimo``."""

    texto = valor.strip() if isinstance(valor, str) else ""
    if not texto or not re.fullmatch(r"[0-9]+", texto):
        raise ErrorPerfil(
            f"fila {posicion}: {campo} debe ser un entero no negativo."
        )
    numero = int(texto)
    if numero < minimo:
        raise ErrorPerfil(
            f"fila {posicion}: {campo} debe ser mayor o igual que {minimo}."
        )
    return numero


def _decimal(valor: Any, *, campo: str, posicion: int) -> float:
    """Número finito; ``NaN`` e ``Infinity`` no son una medida."""

    texto = valor.strip() if isinstance(valor, str) else ""
    try:
        numero = float(texto)
    except ValueError:
        raise ErrorPerfil(f"fila {posicion}: {campo} debe ser un número.") from None
    if not math.isfinite(numero):
        raise ErrorPerfil(f"fila {posicion}: {campo} debe ser un número finito.")
    return numero


def canonizar(crudo: bytes) -> bytes:
    """Contenido canónico: UTF-8 sin BOM y con LF (mismo criterio que §7.2)."""

    texto = crudo.decode("utf-8-sig")
    return texto.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def identificar_lote(canonico: bytes) -> str:
    """Identificador estable del contenido cargado.

    Dos cargas del mismo archivo comparten lote, así que la clave del cargador
    no depende del reloj ni de la ruta. El formato cumple el ``CHECK`` de
    ``013_perfil_vuelo.sql``.
    """

    return f"{PREFIJO_LOTE}{hashlib.sha256(canonico).hexdigest()[:16]}"


def catalogo(ruta: Path | str = RUTA_CATALOGO) -> frozenset[str]:
    """Vuelos del catálogo commiteado (``datasets/base/vuelos.csv``)."""

    ruta = Path(ruta)
    try:
        with ruta.open(encoding="utf-8-sig", newline="") as archivo:
            lector = csv.DictReader(archivo)
            return frozenset(
                fila["vuelo_id"] for fila in lector if fila.get("vuelo_id")
            )
    except OSError as error:
        raise ErrorPerfil(
            f"no se pudo leer el catálogo de vuelos {ruta}: {error.strerror or error}"
        ) from None


def validar_filas(
    filas: Iterable[dict[str, Any]], *, vuelos: frozenset[str]
) -> tuple[FilaPerfil, ...]:
    """Valida **todas** las filas del archivo; una sola inválida lo detiene.

    Comprueba el formato y la pertenencia al catálogo commiteado, la unicidad de
    ``vuelo_id`` y la coherencia interna del lote: una fila por vuelo, un único
    ``perfil`` por ``cluster`` (y viceversa) y un solo ``k``/``silueta``/
    ``protocolo`` por archivo. No completa filas ni las ignora.
    """

    validadas: list[FilaPerfil] = []
    vistos: set[str] = set()
    for posicion, fila in enumerate(filas, start=1):
        vuelo_id = (fila.get("vuelo_id") or "").strip()
        if not PATRON_VUELO.match(vuelo_id):
            raise ErrorPerfil(
                f"fila {posicion}: vuelo_id {vuelo_id!r} no cumple el formato "
                "VUE-#### (§4.2)."
            )
        if vuelo_id not in vuelos:
            raise ErrorPerfil(
                f"fila {posicion}: vuelo_id {vuelo_id!r} no está en el catálogo "
                "de vuelos del corte."
            )
        if vuelo_id in vistos:
            raise ErrorPerfil(
                f"fila {posicion}: vuelo_id {vuelo_id!r} aparece dos veces; "
                "un vuelo tiene un solo perfil."
            )
        vistos.add(vuelo_id)

        perfil = _entero(fila.get("perfil"), campo="perfil", posicion=posicion, minimo=1)
        cluster = _entero(
            fila.get("cluster"), campo="cluster", posicion=posicion, minimo=0
        )
        k = _entero(fila.get("k"), campo="k", posicion=posicion, minimo=2)
        if perfil > k:
            raise ErrorPerfil(
                f"fila {posicion}: perfil {perfil} supera el k elegido ({k})."
            )

        etiqueta = fila.get("etiqueta")
        if not isinstance(etiqueta, str) or etiqueta != etiqueta.strip():
            raise ErrorPerfil(
                f"fila {posicion}: etiqueta debe ser texto sin espacios en los "
                "extremos."
            )
        if not 1 <= len(etiqueta) <= LARGO_MAXIMO_ETIQUETA:
            raise ErrorPerfil(
                f"fila {posicion}: etiqueta debe tener entre 1 y "
                f"{LARGO_MAXIMO_ETIQUETA} caracteres."
            )

        silueta = _decimal(fila.get("silueta"), campo="silueta", posicion=posicion)
        if silueta < -1 or silueta > 1:
            raise ErrorPerfil(
                f"fila {posicion}: silueta {silueta} está fuera de [-1, 1]."
            )

        protocolo = (fila.get("protocolo") or "").strip()
        if not PATRON_PROTOCOLO.match(protocolo):
            raise ErrorPerfil(
                f"fila {posicion}: protocolo {protocolo!r} no declara la "
                "procedencia del lote."
            )

        validadas.append(
            FilaPerfil(
                vuelo_id=vuelo_id,
                perfil=perfil,
                cluster=cluster,
                etiqueta=etiqueta,
                k=k,
                silueta=silueta,
                protocolo=protocolo,
            )
        )

    if not validadas:
        raise ErrorPerfil("el archivo de perfiles no tiene filas.")

    # Un archivo es **un** lote: un solo k, una sola silueta y un solo
    # protocolo. Filas de corridas distintas no se pueden cargar juntas porque
    # el perfil solo tiene sentido dentro de su propia agrupación.
    for campo in ("k", "silueta", "protocolo"):
        valores = {getattr(fila, campo) for fila in validadas}
        if len(valores) > 1:
            raise ErrorPerfil(
                f"el archivo mezcla valores de {campo}: un archivo es un solo "
                "lote de K-Means."
            )

    # Cada perfil tiene un cluster y cada cluster un perfil: el CSV exportado
    # nunca duplica esa correspondencia.
    por_perfil: dict[int, int] = {}
    por_cluster: dict[int, int] = {}
    for fila in validadas:
        if por_perfil.setdefault(fila.perfil, fila.cluster) != fila.cluster:
            raise ErrorPerfil(
                f"el perfil {fila.perfil} aparece con dos clusters distintos."
            )
        if por_cluster.setdefault(fila.cluster, fila.perfil) != fila.perfil:
            raise ErrorPerfil(
                f"el cluster {fila.cluster} aparece con dos perfiles distintos."
            )
    return tuple(validadas)


def validar_origen(destino: Path | str, directorio_datos: Path | str = DIRECTORIO_DATOS) -> Path:
    """Devuelve la ruta resuelta del CSV o falla si está dentro de ``datasets/``.

    ``datasets/`` es de solo lectura (§7.2): el cargador no lee de ahí ni
    escribe ahí, y tampoco acepta una ruta que llegue por ``..``.
    """

    ruta = Path(destino).expanduser()
    if not ruta.is_absolute():
        ruta = Path.cwd() / ruta
    ruta = ruta.resolve()
    datos = Path(directorio_datos).expanduser().resolve()
    if ruta == datos or datos in ruta.parents:
        raise ErrorPerfil(
            f"el archivo {ruta} está dentro de datasets/ ({datos}), que es de "
            "solo lectura para este cargador."
        )
    if not ruta.is_file():
        raise ErrorPerfil(f"no existe el archivo de perfiles: {ruta}.")
    return ruta


def leer(
    ruta: Path | str,
    *,
    vuelos: frozenset[str] | None = None,
    ruta_catalogo: Path | str = RUTA_CATALOGO,
) -> Lote:
    """Lee, canoniza y valida el archivo completo; no escribe nada."""

    archivo = validar_origen(ruta)
    try:
        canonico = canonizar(archivo.read_bytes())
    except OSError as error:
        raise ErrorPerfil(
            f"no se pudo leer {archivo}: {error.strerror or error}"
        ) from None
    except UnicodeDecodeError:
        raise ErrorPerfil(f"{archivo} no está codificado en UTF-8.") from None

    lector = csv.DictReader(io.StringIO(canonico.decode("utf-8")))
    cabecera = tuple(lector.fieldnames or ())
    if cabecera != COLUMNAS_EXPORTACION:
        raise ErrorPerfil(
            "cabecera inesperada: se esperaban las columnas "
            f"{', '.join(COLUMNAS_EXPORTACION)} que exporta api/ml/kmeans.py."
        )

    filas = validar_filas(lector, vuelos=vuelos or catalogo(ruta_catalogo))
    return Lote(archivo=archivo, filas=filas, lote=identificar_lote(canonico))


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
    """DSN del destino, solo desde :data:`VARIABLE_DSN`."""

    dsn = os.environ.get(VARIABLE_DSN, "").strip()
    if not dsn:
        raise ErrorCarga(
            f"falta {VARIABLE_DSN}: exporte el DSN de un Postgres local "
            "desechable; nunca se acepta por argumentos, nunca se imprime y "
            "nunca debe apuntar a la base viva del API"
        )
    return dsn


_URL_CONEXION = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s]+")
_CLAVE_VALOR = re.compile(
    r"\b(password|host|hostaddr|user|dbname|port)\s*=\s*[^\s;]+", re.IGNORECASE
)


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


def _valor_de_conninfo(dsn: str, clave: str) -> str:
    """Valor de una clave del DSN, o cadena vacía si no se puede aislar."""

    if not dsn:
        return ""
    patron = re.compile(
        rf"(?:^|\s){clave}\s*=\s*(?:'([^']*)'|(\S+))", re.IGNORECASE
    )
    encontrado = patron.search(dsn)
    if not encontrado:
        return ""
    return encontrado.group(1) or encontrado.group(2) or ""


def cargar_en_base(lote: Lote, dsn: str) -> tuple[int, int]:
    """Inserta el lote en **una** transacción; devuelve ``(insertados, existentes)``.

    Cualquier error del motor revierte la transacción completa: no queda una
    carga parcial. Un vuelo que no está en el almacén (violación de la FK de
    ``013``) se publica como archivo inválido, nunca como carga parcial.
    """

    psycopg = _psycopg()
    filas = [
        (
            fila.vuelo_id,
            fila.perfil,
            fila.etiqueta,
            fila.silueta,
            fila.protocolo,
            lote.lote,
        )
        for fila in lote.filas
    ]
    try:
        conexion = psycopg.connect(dsn, connect_timeout=10)
    except psycopg.Error as error:
        raise ErrorCarga(f"no se pudo conectar: {ocultar(str(error), dsn)}") from None

    try:
        with conexion.cursor() as cursor:
            cursor.executemany(SQL_INSERTAR, filas)
            insertados = cursor.rowcount if cursor.rowcount is not None else 0
        conexion.commit()
    except psycopg.errors.ForeignKeyViolation:
        conexion.rollback()
        raise ErrorPerfil(
            "el archivo referencia vuelos que no están en el almacén: cargue "
            "primero el catálogo de vuelos o corrija el CSV. No se insertó "
            "ninguna fila."
        ) from None
    except psycopg.errors.CheckViolation:
        conexion.rollback()
        raise ErrorPerfil(
            "el archivo no cumple las restricciones de interno.perfil_vuelo; "
            "no se insertó ninguna fila."
        ) from None
    except psycopg.errors.UndefinedTable:
        conexion.rollback()
        raise ErrorCarga(
            "el destino no tiene interno.perfil_vuelo: aplique "
            "013_perfil_vuelo.sql antes de cargar perfiles."
        ) from None
    except psycopg.Error as error:
        conexion.rollback()
        raise ErrorCarga(
            "no se pudo cargar el lote; no se insertó ninguna fila "
            f"({error.sqlstate or 'sin código'}: {ocultar(str(error), dsn)})"
        ) from None
    finally:
        conexion.close()

    return insertados, len(filas) - insertados


def resumen(lote: Lote, *, insertados: int | None, existentes: int | None, modo: str) -> dict[str, Any]:
    """Resumen del cargador: conteos del lote, sin datos por fila innecesarios."""

    return {
        "modo": modo,
        "archivo": str(lote.archivo),
        "lote": lote.lote,
        "version_modelo": lote.protocolo,
        "k": lote.k,
        "silueta": round(lote.silueta, 6),
        "perfiles": lote.perfiles,
        "filas_leidas": len(lote.filas),
        "filas_validas": len(lote.filas),
        "insertados": insertados,
        "existentes": existentes,
        "escrituras": 0 if insertados is None else 1,
        "destino": "interno.perfil_vuelo",
        "alcance": (
            "retrospectivo por vuelo: describe la operación ya terminada; no es "
            "un puntaje de riesgo ni un predictor"
        ),
    }


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cargar_perfiles.py",
        description=(
            "Carga en interno.perfil_vuelo el CSV de perfiles retrospectivos que "
            "exporta api/ml/kmeans.py (T24 · T26), validando el archivo completo "
            "contra el catálogo de vuelos y con ON CONFLICT (vuelo_id) DO "
            "NOTHING. No es un predictor ni un puntaje de riesgo."
        ),
        epilog=(
            f"El DSN del destino se toma solo de la variable de entorno "
            f"{VARIABLE_DSN}: no hay bandera que lo acepte y nunca se imprime. "
            "Apunte a un Postgres local desechable, nunca a la base viva. "
            "datasets/ es de solo lectura: el CSV de exportación vive fuera. "
            "--seco valida y publica el plan sin conectar ni escribir. Salida: "
            "resumen JSON por stdout. Códigos: 0 resumen emitido; 2 datos "
            "malformados o uso inválido; 3 entorno o base."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--datos",
        type=Path,
        required=True,
        metavar="RUTA",
        help=(
            "CSV de perfiles exportado por api/ml/kmeans.py --exportar-destino "
            "(fuera de datasets/)."
        ),
    )
    parser.add_argument(
        "--seco",
        action="store_true",
        help="valida el archivo y publica el plan; no conecta ni escribe",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    try:
        lote = leer(argumentos.datos)
        if argumentos.seco:
            print(
                json.dumps(
                    resumen(lote, insertados=None, existentes=None, modo="seco"),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        # El DSN se exige antes de conectar, y el archivo ya se validó completo:
        # ningún error de datos deja una escritura a medias.
        dsn = dsn_desde_entorno()
        insertados, existentes = cargar_en_base(lote, dsn)
        print(
            json.dumps(
                resumen(lote, insertados=insertados, existentes=existentes, modo="carga"),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except ErrorPerfil as error:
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
