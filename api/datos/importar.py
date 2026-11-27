#!/usr/bin/env python3
"""Importador idempotente de los CSV semilla (T04 · S6 de `odd/tasks/backend-equipaje.md`).

Norma: ``AGENT.md`` §3 (driver psycopg 3 y ``DATABASE_URL``) y §7.2/§7.3
(importación idempotente y paridad histórica). Esta unidad carga los **siete
archivos** de ``datasets/base/`` y ``datasets/busqueda/`` en el orden que respeta
las claves foráneas:

    vuelo → equipaje → nodo → conexion → evento_escaneo → incidencia → caso_busqueda

Con ``--incluir-alertas`` (opt-in de T07 · S6 y T1 · S1) se añaden, **después**
de ``caso_busqueda``, los dos archivos de ``datasets/agentes/`` que dependen de
lo ya cargado:

    caso_busqueda → alerta → consulta

``agentes/alertas.csv`` → ``public.alerta`` porque su FK compuesta exige el caso
ya cargado; ``agentes/consultas.csv`` → ``public.consulta`` porque su FK
compuesta ``(alerta_id, equipaje_id)`` exige la alerta ya cargada: las 100
``CONSULTA_ESTADO`` no la necesitan (``alerta_id`` nulo), pero las 100
``SEGUIMIENTO_ALERTA`` sí, y un archivo se carga entero o no se carga. Sin la
bandera nada cambia: los siete archivos y su salida publicada siguen igual.

Modos (documentados también en ``--help``):

- ``--seco``: imprime el plan (archivo, tabla, filas y hash canónico) y **no
  escribe nada**; no abre conexión ni necesita ``DATABASE_URL``.
- ``--verificar``: **solo lee** (transacción ``READ ONLY``) y reproduce los
  conteos de ``AGENT.md`` §7.3 para estos archivos **y sus desgloses**
  (estados de incidencia, ruta `SCL → LIM`, lecturas confirmadas y aeropuerto
  de los casos de búsqueda): un reparto distinto con el total intacto también
  falla. Con ``--incluir-alertas`` valida además las alertas reales por su
  propio conteo (30) y su reparto de aeropuerto (20 ``SCL`` / 10 ``LIM``),
  contados sobre ``public.alerta`` y no sobre los casos, y la historia del
  Copiloto por su conteo (200) y su reparto de tipo (100 ``CONSULTA_ESTADO`` /
  100 ``SEGUIMIENTO_ALERTA``), contados sobre ``public.consulta``: una carga
  parcial deja así de pasar inadvertida.
- sin modo: importa cada archivo en **una transacción por archivo**. Cada fila
  se inserta con su clave natural y ``ON CONFLICT DO NOTHING``; nunca se usa
  ``TRUNCATE`` ni borrado. Si el hash canónico del archivo ya está en
  ``public.lote_importacion`` se informa ``filas_nuevas=0`` y no se escribe. Un
  fallo de validación revierte el archivo completo y deja ``lote_importacion``
  intacto.

El hash se calcula sobre el archivo canónico: UTF-8 sin BOM, saltos de línea
LF, sin líneas vacías y con las filas de datos ordenadas. Así el mismo contenido
produce el mismo hash en cualquier máquina, aunque el CSV venga con BOM (los de
``datasets/`` lo traen) o con CRLF.

La conexión llega **solo** por la variable ``DATABASE_URL`` (``AGENT.md`` §3):
no hay bandera que la acepte por argumentos y nunca se imprime la cadena.
``datasets/`` es de solo lectura: este script no escribe, mueve ni regenera los
CSV.

Uso local (nunca contra una base viva desde este repositorio)::

    # defina DATABASE_URL con la conexión de su Postgres local, p. ej.
    # postgresql://postgres@127.0.0.1:5432/<base_local>
    python api/datos/importar.py --directorio datasets --seco
    python api/datos/importar.py --directorio datasets --verificar
    python api/datos/importar.py --directorio datasets

Ver ``api/datos/README.md`` para el entorno local del proyecto (psycopg 3) y el
detalle de la salida.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql as pgsql
from psycopg.conninfo import conninfo_to_dict

BOM_UTF8 = b"\xef\xbb\xbf"
FORMATO_HASH = re.compile(r"^[0-9a-f]{64}$")
SEPARADOR = " | "
URL_CONEXION = re.compile(r"\bpostgres(?:ql)?://\S+", re.IGNORECASE)


class ErrorImportacion(RuntimeError):
    """Falla de lectura, validación o base de datos; la reporta el CLI."""


@dataclass(frozen=True)
class Tabla:
    """Un archivo semilla, su tabla destino y el orden de sus columnas."""

    archivo: str
    tabla: str
    columnas: tuple[str, ...]

    @property
    def clave(self) -> str:
        """Clave natural (primera columna del CSV) para ``ON CONFLICT``."""
        return self.columnas[0]


# Orden de §7.2 para los siete archivos de esta unidad: respeta las FK.
TABLAS: tuple[Tabla, ...] = (
    Tabla(
        "base/vuelos.csv",
        "vuelo",
        (
            "vuelo_id",
            "fecha_operacion",
            "origen",
            "destino",
            "salida_programada_utc",
            "salida_real_utc",
            "llegada_programada_utc",
            "llegada_real_utc",
            "retraso_salida_min",
            "retraso_llegada_min",
            "cantidad_equipajes",
        ),
    ),
    Tabla(
        "base/equipajes.csv",
        "equipaje",
        (
            "equipaje_id",
            "vuelo_id",
            "fecha_checkin_utc",
            "anticipacion_checkin_min",
            "peso_kg",
            "tipo_equipaje",
        ),
    ),
    Tabla(
        "busqueda/nodos.csv",
        "nodo",
        ("nodo_id", "aeropuerto", "nombre_zona", "x_m", "y_m"),
    ),
    Tabla(
        "busqueda/conexiones.csv",
        "conexion",
        ("conexion_id", "nodo_origen", "nodo_destino", "distancia_m", "tiempo_min", "disponible"),
    ),
    Tabla(
        "base/eventos_escaneo.csv",
        "evento_escaneo",
        (
            "evento_id",
            "equipaje_id",
            "vuelo_id",
            "nodo_id",
            "aeropuerto",
            "tipo_evento",
            "fecha_hora_utc",
            "tecnologia",
            "resultado_lectura",
        ),
    ),
    Tabla(
        "base/incidencias.csv",
        "incidencia",
        (
            "incidencia_id",
            "equipaje_id",
            "vuelo_id",
            "fecha_reporte_utc",
            "tipo_incidencia",
            "ultimo_nodo_confirmado",
            "estado_incidencia",
            "fecha_resolucion_utc",
        ),
    ),
    Tabla(
        "busqueda/casos_busqueda.csv",
        "caso_busqueda",
        (
            "caso_id",
            "equipaje_id",
            "vuelo_id",
            "fecha_alerta_utc",
            "aeropuerto",
            "tipo_alerta",
            "ultimo_nodo_confirmado",
            "nodo_objetivo",
            "estado_caso",
        ),
    ),
)

# Octavo archivo, opt-in (T07 · S6): las alertas reales de rampa. Va después de
# `caso_busqueda` porque `alerta` referencia el caso por su clave compuesta; sus
# doce columnas están en el orden del CSV y del contrato de §5.3.
ALERTA = Tabla(
    "agentes/alertas.csv",
    "alerta",
    (
        "alerta_id",
        "caso_id",
        "equipaje_id",
        "vuelo_id",
        "fecha_alerta_utc",
        "aeropuerto",
        "tipo_alerta",
        "ultimo_nodo_confirmado",
        "nodo_objetivo",
        "prioridad",
        "estado_alerta",
        "origen_alerta",
    ),
)

TABLAS_CON_ALERTAS: tuple[Tabla, ...] = (*TABLAS, ALERTA)

# Noveno archivo, opt-in (T1 · S1): las 200 consultas históricas del Copiloto,
# con las ocho columnas de `public.consulta` en su orden. Va después de `alerta`
# porque su FK compuesta `(alerta_id, equipaje_id)` exige la alerta ya cargada
# —las 100 `CONSULTA_ESTADO` no la necesitan, pero las 100
# `SEGUIMIENTO_ALERTA` sí, y un archivo se carga entero o no se carga— y
# después de `equipaje`, que también referencia. El CSV no trae pregunta ni
# datos personales, así que sus ocho columnas entran sin recortes.
CONSULTA = Tabla(
    "agentes/consultas.csv",
    "consulta",
    (
        "consulta_id",
        "equipaje_id",
        "fecha_hora_utc",
        "tipo_consulta",
        "canal",
        "alerta_id",
        "estado_atencion",
        "requiere_humano",
    ),
)

TABLAS_CON_AGENTES: tuple[Tabla, ...] = (*TABLAS_CON_ALERTAS, CONSULTA)


def tablas(incluir_alertas: bool) -> tuple[Tabla, ...]:
    """Archivos de esta corrida: siete por omisión, nueve con ``--incluir-alertas``."""
    return TABLAS_CON_AGENTES if incluir_alertas else TABLAS


@dataclass(frozen=True)
class Control:
    """Un control de paridad de §7.3: nombre, tabla, condición y referencia."""

    nombre: str
    tabla: str
    archivo: str
    esperado: int
    condicion: str = ""


CONTROLES: tuple[Control, ...] = (
    Control("vuelo", "public.vuelo", "base/vuelos.csv", 200),
    Control("equipaje", "public.equipaje", "base/equipajes.csv", 10_000),
    Control("evento_escaneo", "public.evento_escaneo", "base/eventos_escaneo.csv", 58_545),
    Control("incidencia", "public.incidencia", "base/incidencias.csv", 318),
    Control("nodo", "public.nodo", "busqueda/nodos.csv", 14),
    Control("conexion_activa", "public.conexion", "busqueda/conexiones.csv", 32, "disponible"),
    Control("caso_busqueda", "public.caso_busqueda", "busqueda/casos_busqueda.csv", 30),
)

# Controles de los dos archivos opt-in de `agentes/`, solo con
# ``--incluir-alertas``. Se cuentan sobre `public.alerta` y sobre
# `public.consulta`, no sobre los casos que las originan: un caso de más no los
# satisface, y una historia cargada a medias tampoco pasa.
CONTROLES_ALERTA: tuple[Control, ...] = (
    Control("alerta", "public.alerta", "agentes/alertas.csv", 30),
    Control("consulta", "public.consulta", "agentes/consultas.csv", 200),
)


@dataclass(frozen=True)
class Desglose:
    """Un reparto de §7.3 sobre la misma tabla: el total puede no cambiar.

    Los controles de ``CONTROLES`` solo cuentan filas, así que un cambio que
    mueva filas de una categoría a otra con el mismo total (una incidencia de
    ``EN_INVESTIGACION`` a ``RESUELTA``, un vuelo a otra ruta, una lectura
    confirmada que deja de estarlo) pasaría inadvertido. Cada desglose filtra
    por igualdad columna/valor en la base y en el CSV canónico.
    """

    nombre: str
    tabla: str
    archivo: str
    filtros: tuple[tuple[str, str], ...]
    esperado: int


# Desgloses de §7.3 con estos archivos. El reparto de aeropuerto de los casos
# (20 `SCL` / 10 `LIM`) se mide sobre `caso_busqueda`; el de las alertas reales
# (20 `SCL` / 10 `LIM`) solo entra con ``--incluir-alertas`` y se mide sobre
# `public.alerta` (``DESGLOSES_ALERTA``), porque es otra tabla y otra fuente.
DESGLOSES: tuple[Desglose, ...] = (
    Desglose(
        "incidencia_en_investigacion",
        "public.incidencia",
        "base/incidencias.csv",
        (("estado_incidencia", "EN_INVESTIGACION"),),
        110,
    ),
    Desglose(
        "incidencia_resuelta",
        "public.incidencia",
        "base/incidencias.csv",
        (("estado_incidencia", "RESUELTA"),),
        208,
    ),
    Desglose(
        "vuelo_scl_lim",
        "public.vuelo",
        "base/vuelos.csv",
        (("origen", "SCL"), ("destino", "LIM")),
        200,
    ),
    Desglose(
        "evento_confirmado",
        "public.evento_escaneo",
        "base/eventos_escaneo.csv",
        (("resultado_lectura", "CONFIRMADO"),),
        58_545,
    ),
    Desglose(
        "caso_busqueda_scl",
        "public.caso_busqueda",
        "busqueda/casos_busqueda.csv",
        (("aeropuerto", "SCL"),),
        20,
    ),
    Desglose(
        "caso_busqueda_lim",
        "public.caso_busqueda",
        "busqueda/casos_busqueda.csv",
        (("aeropuerto", "LIM"),),
        10,
    ),
)

# Desgloses de los dos archivos opt-in: el reparto de aeropuerto de §7.3,
# contado sobre las alertas reales y no sobre los casos que las originan, y el
# reparto de tipo de las 200 consultas (100 + 100), que detecta una historia
# cargada a medias con el total intacto.
DESGLOSES_ALERTA: tuple[Desglose, ...] = (
    Desglose(
        "alerta_scl",
        "public.alerta",
        "agentes/alertas.csv",
        (("aeropuerto", "SCL"),),
        20,
    ),
    Desglose(
        "alerta_lim",
        "public.alerta",
        "agentes/alertas.csv",
        (("aeropuerto", "LIM"),),
        10,
    ),
    Desglose(
        "consulta_estado",
        "public.consulta",
        "agentes/consultas.csv",
        (("tipo_consulta", "CONSULTA_ESTADO"),),
        100,
    ),
    Desglose(
        "consulta_seguimiento",
        "public.consulta",
        "agentes/consultas.csv",
        (("tipo_consulta", "SEGUIMIENTO_ALERTA"),),
        100,
    ),
)


@dataclass(frozen=True)
class Lote:
    """Un archivo semilla ya canonizado y validado, listo para cargarse."""

    tabla: Tabla
    filas: tuple[str, ...]
    canonico: bytes
    hash_sha256: str

    @property
    def cuenta(self) -> int:
        return len(self.filas)


# ---------------------------------------------------------------------------
# Canonización y lectura de los CSV semilla (solo lectura)
# ---------------------------------------------------------------------------
def canonizar(crudo: bytes) -> bytes:
    """Forma canónica del archivo: sin BOM, LF, sin líneas vacías y filas ordenadas.

    Sin esto el hash no es estable entre máquinas: los CSV de ``datasets/``
    traen BOM UTF-8 y podrían venir con CRLF (``AGENT.md`` §7.2, paso 3).
    """
    if crudo.startswith(BOM_UTF8):
        crudo = crudo[len(BOM_UTF8):]
    try:
        texto = crudo.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ErrorImportacion(f"no es UTF-8 válido: {exc}") from exc

    lineas = texto.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lineas and lineas[-1] == "":
        lineas.pop()
    if not lineas or not lineas[0].strip():
        raise ErrorImportacion("archivo vacío o sin cabecera")
    if any(linea == "" for linea in lineas):
        raise ErrorImportacion("contiene líneas vacías entre los datos")

    cabecera, *datos = lineas
    datos.sort()  # orden de filas estable: no depende del orden de entrada
    return ("\n".join([cabecera, *datos]) + "\n").encode("utf-8")


def leer(directorio: Path, tabla: Tabla) -> Lote:
    """Lee, canoniza y valida un archivo semilla; nunca lo modifica."""
    ruta = directorio / tabla.archivo
    if not ruta.is_file():
        raise ErrorImportacion(f"no existe {ruta}")

    canonico = canonizar(ruta.read_bytes())
    lineas = canonico.decode("utf-8").splitlines()
    cabecera, datos = lineas[0], lineas[1:]

    columnas = tuple(next(csv.reader([cabecera])))
    if columnas != tabla.columnas:
        raise ErrorImportacion(
            f"cabecera inesperada: se esperaba {list(tabla.columnas)} y llegó {list(columnas)}"
        )

    vistas: set[str] = set()
    for numero, fila in enumerate(datos, start=2):
        campos = next(csv.reader([fila]))
        if len(campos) != len(columnas):
            raise ErrorImportacion(
                f"línea {numero}: {len(campos)} campos, se esperaban {len(columnas)}"
            )
        clave = campos[0]
        if clave == "":
            raise ErrorImportacion(f"línea {numero}: {tabla.clave} vacía")
        if clave in vistas:
            raise ErrorImportacion(f"línea {numero}: {tabla.clave} duplicada ({clave})")
        vistas.add(clave)

    return Lote(
        tabla=tabla,
        filas=tuple(datos),
        canonico=canonico,
        hash_sha256=hashlib.sha256(canonico).hexdigest(),
    )


def leer_directorio(directorio: Path,
                    tablas_de_la_corrida: tuple[Tabla, ...] = TABLAS) -> tuple[Lote, ...]:
    if not directorio.is_dir():
        raise ErrorImportacion(f"no existe el directorio {directorio}")
    return tuple(leer(directorio, tabla) for tabla in tablas_de_la_corrida)


# ---------------------------------------------------------------------------
# Conexión (solo por DATABASE_URL, nunca por argumentos ni en la salida)
# ---------------------------------------------------------------------------
def dsn_desde_entorno() -> str:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        raise ErrorImportacion(
            "falta DATABASE_URL: exporte la conexión local (AGENT.md §3); "
            "nunca se acepta por argumentos ni se versiona en el repositorio"
        )
    return dsn


def ocultar(texto: str, dsn: str) -> str:
    """Quita de un mensaje cualquier dato de la cadena de conexión (sin credenciales en logs)."""
    limpio = texto
    try:
        datos = conninfo_to_dict(dsn)
    except Exception:  # conninfo inválida: se sanea igual por patrón
        datos = {}
    for clave in ("password", "host", "hostaddr", "user", "dbname", "port"):
        valor = datos.get(clave)
        if isinstance(valor, str) and len(valor) >= 3:
            limpio = limpio.replace(valor, f"[{clave} oculto]")
    limpio = URL_CONEXION.sub("[conexión oculta]", limpio)
    return " ".join(limpio.split())[:400]


def conectar(dsn: str) -> psycopg.Connection:
    try:
        return psycopg.connect(dsn, connect_timeout=10)
    except psycopg.Error as exc:
        raise ErrorImportacion(f"no se pudo conectar: {ocultar(str(exc), dsn)}") from None


# ---------------------------------------------------------------------------
# SQL (identificadores explícitos, valores por parámetro, filas por COPY)
# ---------------------------------------------------------------------------
def _columnas(lote: Lote) -> pgsql.Composed:
    return pgsql.SQL(", ").join(pgsql.Identifier(columna) for columna in lote.tabla.columnas)


def _tabla(nombre: str) -> pgsql.Composed:
    return pgsql.Identifier(*nombre.split(".", 1))


def contar_filas(cursor, tabla: str, filtros: tuple[tuple[str, str], ...]) -> int:
    """Cuenta filas de una tabla aplicando los filtros columna/valor por parámetro."""
    consulta = pgsql.SQL("select count(*) from {tabla}").format(tabla=_tabla(tabla))
    if filtros:
        consulta += pgsql.SQL(" where ") + pgsql.SQL(" and ").join(
            pgsql.SQL("{columna} = %s").format(columna=pgsql.Identifier(columna))
            for columna, _ in filtros
        )
    cursor.execute(consulta, [valor for _, valor in filtros])
    return cursor.fetchone()[0]


def contar_en_csv(lote: Lote, filtros: tuple[tuple[str, str], ...]) -> int:
    """Cuenta en el CSV canónico las filas que cumplen todos los filtros."""
    lector = csv.DictReader(io.StringIO(lote.canonico.decode("utf-8")))
    return sum(
        1
        for fila in lector
        if all(fila.get(columna) == valor for columna, valor in filtros)
    )


def cargar(conexion: psycopg.Connection, lote: Lote) -> tuple[int, str]:
    """Carga un archivo dentro de la transacción en curso: ``(filas_nuevas, estado)``."""
    with conexion.cursor() as cursor:
        cursor.execute(
            "select 1 from public.lote_importacion where hash_sha256 = %s",
            (lote.hash_sha256,),
        )
        if cursor.fetchone() is not None:
            # Mismo contenido ya importado: se informa 0 y no se escribe nada.
            return 0, "repetido"

        cursor.execute(
            pgsql.SQL(
                "create temp table carga"
                " (like {tabla} including defaults including constraints) on commit drop"
            ).format(tabla=_tabla(f"public.{lote.tabla.tabla}"))
        )

        columnas = _columnas(lote)
        copia = pgsql.SQL(
            "copy carga ({columnas}) from stdin"
            " with (format csv, header true, null '')"
        ).format(columnas=columnas)
        with cursor.copy(copia) as entrada:
            entrada.write(lote.canonico)

        cursor.execute(
            pgsql.SQL(
                "with nuevas as ("
                " insert into {tabla} ({columnas})"
                " select {columnas} from carga"
                " on conflict ({clave}) do nothing"
                " returning 1"
                ") select count(*) from nuevas"
            ).format(
                tabla=_tabla(f"public.{lote.tabla.tabla}"),
                columnas=columnas,
                clave=pgsql.Identifier(lote.tabla.clave),
            )
        )
        nuevas = cursor.fetchone()[0]

        cursor.execute(
            "insert into public.lote_importacion (hash_sha256, archivo, filas)"
            " values (%s, %s, %s)",
            (lote.hash_sha256, lote.tabla.archivo, lote.cuenta),
        )
    return nuevas, "nuevo"


# ---------------------------------------------------------------------------
# Modos del CLI
# ---------------------------------------------------------------------------
def plan(directorio: Path, incluir_alertas: bool = False) -> int:
    """``--seco``: imprime el plan sin conectar ni escribir."""
    lotes = leer_directorio(directorio, tablas(incluir_alertas))
    total = 0
    for lote in lotes:
        total += lote.cuenta
        print(
            f"seco{SEPARADOR}{lote.tabla.archivo}{SEPARADOR}tabla=public.{lote.tabla.tabla}"
            f"{SEPARADOR}filas={lote.cuenta}{SEPARADOR}hash={lote.hash_sha256}"
        )
    print(f"seco{SEPARADOR}archivos={len(lotes)}{SEPARADOR}filas={total}{SEPARADOR}escritura=ninguna")
    return 0


def importar(directorio: Path, incluir_alertas: bool = False) -> int:
    """Carga cada archivo en su propia transacción, con hash canónico idempotente."""
    lotes = leer_directorio(directorio, tablas(incluir_alertas))
    try:
        dsn = dsn_desde_entorno()
        conexion = conectar(dsn)
    except ErrorImportacion as exc:
        # Sin conexión no hay archivo en curso: el informe igualmente cierra en detenido.
        print(f"error{SEPARADOR}{directorio}{SEPARADOR}{exc}", file=sys.stderr)
        print(
            f"lote{SEPARADOR}archivos=0{SEPARADOR}filas_nuevas=0{SEPARADOR}estado=detenido"
        )
        return 1
    total_nuevas = 0
    completos = 0
    try:
        for lote in lotes:
            try:
                with conexion.transaction():
                    nuevas, estado = cargar(conexion, lote)
            except ErrorImportacion as exc:
                print(f"error{SEPARADOR}{lote.tabla.archivo}{SEPARADOR}{exc}", file=sys.stderr)
                print(
                    f"lote{SEPARADOR}archivos={completos}{SEPARADOR}filas_nuevas={total_nuevas}"
                    f"{SEPARADOR}estado=detenido"
                )
                return 1
            except psycopg.Error as exc:
                detalle = ocultar(str(exc), dsn)
                print(f"error{SEPARADOR}{lote.tabla.archivo}{SEPARADOR}{detalle}", file=sys.stderr)
                print(
                    f"lote{SEPARADOR}archivos={completos}{SEPARADOR}filas_nuevas={total_nuevas}"
                    f"{SEPARADOR}estado=detenido"
                )
                return 1

            completos += 1
            total_nuevas += nuevas
            print(
                f"lote{SEPARADOR}{lote.tabla.archivo}{SEPARADOR}tabla=public.{lote.tabla.tabla}"
                f"{SEPARADOR}filas={lote.cuenta}{SEPARADOR}filas_nuevas={nuevas}"
                f"{SEPARADOR}estado={estado}{SEPARADOR}hash={lote.hash_sha256}"
            )
    finally:
        conexion.close()

    print(
        f"lote{SEPARADOR}archivos={len(lotes)}{SEPARADOR}filas_nuevas={total_nuevas}"
        f"{SEPARADOR}estado=completo"
    )
    return 0


def verificar(directorio: Path, incluir_alertas: bool = False) -> int:
    """``--verificar``: solo lee y compara los conteos y desgloses de §7.3."""
    lotes = leer_directorio(directorio, tablas(incluir_alertas))
    por_archivo = {lote.tabla.archivo: lote for lote in lotes}
    controles = CONTROLES + (CONTROLES_ALERTA if incluir_alertas else ())
    desgloses = DESGLOSES + (DESGLOSES_ALERTA if incluir_alertas else ())

    dsn = dsn_desde_entorno()
    conexion = conectar(dsn)
    conexion.read_only = True
    observado: dict[str, int] = {}
    repartido: dict[str, int] = {}
    try:
        with conexion.transaction():
            with conexion.cursor() as cursor:
                for control in controles:
                    consulta = pgsql.SQL("select count(*) from {tabla}").format(
                        tabla=_tabla(control.tabla)
                    )
                    if control.condicion:
                        consulta += pgsql.SQL(" where {condicion}").format(
                            condicion=pgsql.Identifier(control.condicion)
                        )
                    cursor.execute(consulta)
                    observado[control.nombre] = cursor.fetchone()[0]
                for corte in desgloses:
                    repartido[corte.nombre] = contar_filas(cursor, corte.tabla, corte.filtros)
    except psycopg.Error as exc:
        raise ErrorImportacion(f"no se pudo verificar: {ocultar(str(exc), dsn)}") from None
    finally:
        conexion.close()

    conforme = True
    for control in controles:
        csv = por_archivo[control.archivo].cuenta
        db = observado.get(control.nombre, -1)
        ok = csv == db == control.esperado
        conforme = conforme and ok
        print(
            f"verificar{SEPARADOR}{control.nombre}{SEPARADOR}csv={csv}{SEPARADOR}db={db}"
            f"{SEPARADOR}esperado={control.esperado}{SEPARADOR}estado={'ok' if ok else 'fallo'}"
        )
    for corte in desgloses:
        csv = contar_en_csv(por_archivo[corte.archivo], corte.filtros)
        db = repartido.get(corte.nombre, -1)
        ok = csv == db == corte.esperado
        conforme = conforme and ok
        print(
            f"desglose{SEPARADOR}{corte.nombre}{SEPARADOR}csv={csv}{SEPARADOR}db={db}"
            f"{SEPARADOR}esperado={corte.esperado}{SEPARADOR}estado={'ok' if ok else 'fallo'}"
        )
    print(
        f"verificar{SEPARADOR}controles={len(controles)}{SEPARADOR}desglose={len(desgloses)}"
        f"{SEPARADOR}estado={'ok' if conforme else 'fallo'}"
    )
    return 0 if conforme else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="importar.py",
        description=(
            "Importador idempotente de los siete CSV semilla de datasets/base/ y "
            "datasets/busqueda/ (AGENT.md §7.2 y §7.3), con psycopg 3; "
            "--incluir-alertas añade datasets/agentes/alertas.csv y, tras ella, "
            "datasets/agentes/consultas.csv."
        ),
        epilog=(
            "Modos: --seco imprime el plan y no escribe nada; --verificar solo lee "
            "(transacción READ ONLY) y compara la paridad §7.3 (conteos y desgloses); "
            "sin modo carga cada archivo en una transacción con COPY en tabla temporal, "
            "ON CONFLICT DO NOTHING y hash canónico en public.lote_importacion. "
            "--incluir-alertas es opt-in: sin esa bandera la corrida publica los siete "
            "archivos de siempre; con ella añade agentes/alertas.csv después de "
            "caso_busqueda (su FK compuesta exige el caso) y, tras ella, "
            "agentes/consultas.csv (su FK compuesta exige la alerta y el equipaje). En "
            "--verificar valida además las alertas por su conteo (30) y su reparto "
            "20 SCL / 10 LIM sobre public.alerta, y las 200 consultas históricas por su "
            "conteo y su reparto 100 CONSULTA_ESTADO / 100 SEGUIMIENTO_ALERTA sobre "
            "public.consulta: una carga parcial no pasa. La conexión se toma solo de la "
            "variable de entorno DATABASE_URL (AGENT.md §3): no hay bandera que la "
            "acepte y nunca se imprime. datasets/ nunca se modifica."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--directorio",
        default="datasets",
        help="directorio con base/ y busqueda/ (por omisión: datasets)",
    )
    parser.add_argument(
        "--incluir-alertas",
        action="store_true",
        help=(
            "opt-in: añade agentes/alertas.csv → public.alerta después de "
            "caso_busqueda y, tras ella, agentes/consultas.csv → public.consulta "
            "(su FK compuesta exige la alerta); en --verificar añade sus controles: "
            "30 alertas y 20/10 SCL/LIM, 200 consultas y 100/100 por tipo; sin la "
            "bandera la corrida publica los siete archivos de siempre"
        ),
    )
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument(
        "--seco",
        action="store_true",
        help="dry-run: imprime archivo, tabla, filas y hash del plan; no escribe ni conecta",
    )
    modo.add_argument(
        "--verificar",
        action="store_true",
        help="solo lectura: calcula la paridad §7.3 (conteos y desgloses) y no escribe",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    directorio = Path(argumentos.directorio)
    try:
        if argumentos.seco:
            return plan(directorio, argumentos.incluir_alertas)
        if argumentos.verificar:
            return verificar(directorio, argumentos.incluir_alertas)
        return importar(directorio, argumentos.incluir_alertas)
    except ErrorImportacion as exc:
        print(f"error{SEPARADOR}{directorio}{SEPARADOR}{exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:  # defensa: ninguna ruta debe escapar sin sanear
        dsn = os.environ.get("DATABASE_URL", "")
        print(f"error{SEPARADOR}{directorio}{SEPARADOR}{ocultar(str(exc), dsn)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
