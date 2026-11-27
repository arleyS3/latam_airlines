#!/usr/bin/env python3
"""Carga de una sola corrida de la verdad del simulador (T2 · S1).

Norma: ``AGENT.md`` §2 (la verdad del simulador describe lo que el generador
fabricó y **no** es predictora de nada), §3 (la conexión llega solo por
``DATABASE_URL``, con el rol confiable de migraciones o ``service_role``; nunca
el login del API a través de una bandera) y §7.2 (importación idempotente: una
transacción, ``ON CONFLICT``, nunca ``TRUNCATE`` ni borrado).

Qué carga
---------

``notebooks/verdad_simulacion.csv`` —las etiquetas que produce el cuaderno
``notebooks/00_generar_datasets``, un archivo **ignorado por git**
(``.gitignore:26``) de unas 10 000 filas— en ``interno.verdad_simulacion``, la
tabla de ``api/migraciones/001_esquema.sql:314-321``:

    interno.verdad_simulacion (equipaje_id text primary key,
                               verdad      jsonb not null,
                               generado_en timestamptz not null default now())

**Producción usa el archivo que genera el cuaderno.** El CSV real no se
versiona, así que las pruebas traen su propio fixture
(``api/pruebas/verdad_db/verdad_simulacion_fixture.csv``) y el cargador acepta
la ruta con ``--archivo``.

Es una corrida **única y repetible**, no un trabajo periódico: no hay cron ni
scheduler y no debería haberlos. Nada lee la tabla hoy —el generador escribió su
propia verdad desde ``018_verdad_simulacion.sql`` y ``interno`` está revocado
para los roles de aplicación (``002_rls.sql:469-482``)—, así que este cargador
importa un artefacto estático y lo deja disponible para medición offline. El
contrato operativo está en ``api/datos/APLICACION.md`` §3.7.

Qué pone en el ``jsonb``, y por qué
-----------------------------------

La tabla no tiene una columna por etiqueta: guarda ``verdad jsonb``. El cargador
no inventa la forma del generador (§14 de ``api/datos/GENERADOR.md``), porque el
CSV no trae ``origen``, ``destino`` ni ``ciclo`` y rellenarlos sería inventar.
Escribe exactamente las cinco columnas del CSV que no son la clave, **con el
mismo nombre que tienen en el archivo**, más la procedencia:

    {"fuente": "CUADERNO",
     "vuelo_id": "VUE-0001",
     "resultado_simulado": "NORMAL",
     "incidencia_final": 0,
     "tipo_incidencia": "NINGUNA",
     "ingreso_faja_real_utc": "2026-07-01T23:47:00Z"}

- ``fuente`` distingue a este productor de los otros dos que ya escriben la
  tabla: ``GENERADOR`` (registro vivo de ``018``) y ``RECONSTRUCCION`` (backfill
  de ``018``). Las tres clases no son intercambiables y ninguna medición debe
  mezclarlas sin decirlo; por eso ``--verificar`` compara **solo** las filas
  ``fuente = 'CUADERNO'``.
- Los cinco nombres son los del CSV para que una persona pueda contrastar una
  fila con el archivo sin traducción de por medio
  (``verdad->>'resultado_simulado'``).
- ``incidencia_final`` se guarda como número (``0``/``1``), que es como lo trata
  el modelo (``api/ml/riesgo.py:68``); el CSV lo trae igual.
- ``ingreso_faja_real_utc`` se normaliza a UTC con el formato de §14
  (``YYYY-MM-DDTHH:MM:SSZ``) para que el ``jsonb`` no dependa de la zona de la
  sesión y dos cargas de los mismos datos sean idénticas byte a byte.
- Una maleta ``NO_EMBARCADO`` no tiene ingreso a faja: el CSV deja la celda
  **vacía** y el cargador guarda ``null``, no la cadena vacía.
- ``generado_en`` se deja en su valor por omisión (``now()`` de la transacción
  que escribió la fila): es el instante de la **carga**, no el de la fabricación
  de la maleta, la misma advertencia que §14.1.1 hace para ``RECONSTRUCCION``.

Idempotencia
------------

La clave natural es ``equipaje_id``, que ya es la clave primaria de la tabla:
una maleta tiene una sola verdad. La inserción usa
``ON CONFLICT (equipaje_id) DO NOTHING`` y **nunca sobrescribe**: la verdad de
una fila que ya existía (la del generador, la de la semilla, un canario) no se
pisa. Repetir la corrida con el mismo archivo informa ``filas_nuevas=0``,
``estado=repetido`` y no escribe.

Si una maleta del CSV ya tiene una verdad **distinta** —de otro productor o de
otra versión del archivo—, la corrida **no la reemplaza**: informa
``filas_omitidas=N``, ``estado=conflicto``, sale con código ``1`` y nombra las
maletas en ``stderr``. Decidir cuál de las dos verdades vale es una decisión
humana, no de este script; ``--verificar`` dice qué filas se separan del CSV.

Modos (documentados también en ``--help``)
------------------------------------------

- ``--seco``: valida el archivo e imprime el plan (archivo, tabla, filas, clave
  natural y procedencia) y **no escribe nada**; no abre conexión ni necesita
  ``DATABASE_URL``.
- ``--verificar``: **solo lee** (transacción ``READ ONLY``) y compara la tabla
  con el CSV: cuántas filas hay en cada lado, cuántas coinciden en contenido,
  cuántas faltan y cuántas sobran, más el veredicto. Sale con código ``1`` si
  algo diverge. Detecta una carga parcial, una fila retirada del archivo y un
  ``jsonb`` editado a mano.
- sin modo: carga el archivo en **una** transacción.

La validación es la de §7.2 y corre **antes** de conectar: cabecera esperada,
número de campos, ``equipaje_id`` presente, con formato ``BAG-NNNNNN`` y sin
duplicados, ``vuelo_id`` con formato ``VUE-NNNN``, ``resultado_simulado`` dentro
de las tres clases del cuaderno, ``incidencia_final`` en ``0``/``1`` y coherente
con ``tipo_incidencia``, e ``ingreso_faja_real_utc`` vacío o un instante
ISO-8601 con zona. Una sola fila malformada detiene la corrida entera: código
``1``, ninguna fila escrita, y el número de línea en el mensaje.

La conexión llega **solo** por ``DATABASE_URL`` (``AGENT.md`` §3): no hay
bandera que la acepte por argumentos y nunca se imprime la cadena.

Uso local (nunca contra una base viva desde este repositorio)::

    # defina DATABASE_URL con la conexión de su Postgres local, p. ej.
    # postgresql://postgres@127.0.0.1:5432/<base_local>
    python api/datos/cargar_verdad.py --seco
    python api/datos/cargar_verdad.py
    python api/datos/cargar_verdad.py --verificar

Ver ``api/datos/APLICACION.md`` §3.7 para el contrato operativo y
``api/datos/GENERADOR.md`` §14 para la forma de la verdad del generador.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

RAIZ_API = Path(__file__).resolve().parents[1]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

# `ocultar` es el saneo de la cadena de conexión que ya usa el importador: las
# credenciales no se duplican ni aparecen en un mensaje de error de este script.
from importar import ocultar  # noqa: E402  (mismo directorio)

SEPARADOR = " | "
TABLA = "interno.verdad_simulacion"
#: Archivo que genera el cuaderno (`notebooks/00_generar_datasets`), relativo a
#: la raíz del repositorio; está en `.gitignore:26` y las pruebas no dependen de
#: él (traen su propio fixture con `--archivo`).
ARCHIVO_RELATIVO = Path("notebooks") / "verdad_simulacion.csv"
#: Columnas del CSV, en su orden. La cabecera debe traerlas así.
COLUMNAS = (
    "equipaje_id",
    "vuelo_id",
    "resultado_simulado",
    "incidencia_final",
    "tipo_incidencia",
    "ingreso_faja_real_utc",
)
#: Clave natural: es la clave primaria de la tabla, una verdad por maleta.
CLAVE = "equipaje_id"
#: Procedencia con la que se marca cada fila cargada por este script.
FUENTE = "CUADERNO"
#: Las tres clases que el cuaderno fabrica (`NORMAL`, `NO_EMBARCADO`,
#: `ENTREGA_TARDIA`); fuera de ellas el archivo no es el del generador.
RESULTADOS = ("NORMAL", "NO_EMBARCADO", "ENTREGA_TARDIA")
SIN_INCIDENCIA = "NINGUNA"
BOM_UTF8 = b"\xef\xbb\xbf"
EQUIPAJE = re.compile(r"^BAG-[0-9]{6}$")
VUELO = re.compile(r"^VUE-[0-9]{4}$")
#: Formato de los instantes del `jsonb`, el de `018_verdad_simulacion.sql` (§14).
FORMATO_UTC = "%Y-%m-%dT%H:%M:%SZ"

SQL_LEER_EXISTENTES = f"""
select equipaje_id, verdad
  from {TABLA}
 where equipaje_id = any(%s)
"""

SQL_INSERTAR = f"""
insert into {TABLA} (equipaje_id, verdad)
values (%s, %s)
on conflict ({CLAVE}) do nothing
"""

SQL_LEER_TODO = f"select equipaje_id, verdad from {TABLA}"


class ErrorVerdad(RuntimeError):
    """Falla de lectura, validación o base de datos; la reporta el CLI."""


@dataclass(frozen=True)
class Fila:
    """Una etiqueta del CSV ya validada, lista para la tabla."""

    equipaje_id: str
    verdad: dict[str, Any]


@dataclass(frozen=True)
class Lote:
    """El archivo completo ya validado."""

    archivo: str
    filas: tuple[Fila, ...]

    @property
    def cuenta(self) -> int:
        return len(self.filas)


@dataclass(frozen=True)
class Carga:
    """Resultado observado de una corrida de carga.

    - ``nuevo``: el archivo entró completo y la tabla no tenía ninguna de sus
      maletas;
    - ``repetido``: todas las maletas del archivo ya tenían **esta** verdad y no
      se escribió nada;
    - ``conflicto``: alguna maleta ya tenía una verdad **distinta** y la corrida
      no la pisó; ``omitidas`` dice cuántas, y la corrida no converge.
    """

    nuevas: int
    omitidas: int
    estado: str
    conflictivas: tuple[str, ...] = ()

    @property
    def converge(self) -> bool:
        """¿La tabla tiene la verdad del archivo para todas sus maletas?"""

        return self.estado != "conflicto"


# ---------------------------------------------------------------------------
# Lectura y validación (antes de conectar)
# ---------------------------------------------------------------------------
def _instante_utc(texto: str, numero: int) -> str:
    """Normaliza un instante ISO-8601 a ``YYYY-MM-DDTHH:MM:SSZ`` (§14)."""

    crudo = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        instante = datetime.fromisoformat(crudo)
    except ValueError:
        raise ErrorVerdad(
            f"línea {numero}: ingreso_faja_real_utc no es un instante ISO-8601 "
            f"({texto})"
        ) from None
    if instante.tzinfo is None:
        raise ErrorVerdad(
            f"línea {numero}: ingreso_faja_real_utc no declara zona horaria "
            f"({texto}); el archivo del cuaderno va en UTC"
        )
    return instante.astimezone(timezone.utc).strftime(FORMATO_UTC)


def _fila(campos: list[str], numero: int) -> Fila:
    """Valida una línea de datos y devuelve su fila; falla cerrado."""

    if len(campos) != len(COLUMNAS):
        raise ErrorVerdad(
            f"línea {numero}: se esperaban {len(COLUMNAS)} campos y llegaron "
            f"{len(campos)}"
        )
    equipaje_id, vuelo_id, resultado, incidencia, tipo, ingreso = (
        campo.strip() for campo in campos
    )

    if not equipaje_id:
        raise ErrorVerdad(f"línea {numero}: {CLAVE} vacía")
    if not EQUIPAJE.match(equipaje_id):
        raise ErrorVerdad(
            f"línea {numero}: {CLAVE} con formato inesperado ({equipaje_id}); "
            "se esperaba BAG-NNNNNN"
        )
    if not VUELO.match(vuelo_id):
        raise ErrorVerdad(
            f"línea {numero}: vuelo_id con formato inesperado ({vuelo_id}); "
            "se esperaba VUE-NNNN"
        )
    if resultado not in RESULTADOS:
        raise ErrorVerdad(
            f"línea {numero}: resultado_simulado fuera de las clases del "
            f"generador ({resultado}); se esperaba uno de "
            + ", ".join(RESULTADOS)
        )
    if incidencia not in ("0", "1"):
        raise ErrorVerdad(
            f"línea {numero}: incidencia_final debe ser 0 o 1 ({incidencia})"
        )
    if not tipo:
        raise ErrorVerdad(f"línea {numero}: tipo_incidencia vacía")
    if incidencia == "0" and tipo != SIN_INCIDENCIA:
        raise ErrorVerdad(
            f"línea {numero}: incoherencia; con incidencia_final=0 "
            f"tipo_incidencia debe ser {SIN_INCIDENCIA} ({tipo})"
        )
    if incidencia == "1" and tipo == SIN_INCIDENCIA:
        raise ErrorVerdad(
            f"línea {numero}: incoherencia; con incidencia_final=1 "
            f"tipo_incidencia no puede ser {SIN_INCIDENCIA}"
        )

    return Fila(
        equipaje_id=equipaje_id,
        verdad={
            "fuente": FUENTE,
            "vuelo_id": vuelo_id,
            "resultado_simulado": resultado,
            "incidencia_final": int(incidencia),
            "tipo_incidencia": tipo,
            # Una maleta que no se embarcó no tiene ingreso a faja: el CSV deja
            # la celda vacía y la tabla guarda `null`, no la cadena vacía.
            "ingreso_faja_real_utc": (
                _instante_utc(ingreso, numero) if ingreso else None
            ),
        },
    )


def leer(archivo: Path) -> Lote:
    """Lee y valida el CSV de la verdad; nunca lo modifica."""

    if not archivo.is_file():
        raise ErrorVerdad(f"no existe {archivo}")
    crudo = archivo.read_bytes()
    if crudo.startswith(BOM_UTF8):
        # El cuaderno escribe con `encoding="utf-8-sig"`, como los CSV de
        # `datasets/`: el BOM no forma parte de la primera columna.
        crudo = crudo[len(BOM_UTF8):]
    try:
        texto = crudo.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ErrorVerdad(f"no es UTF-8 válido: {exc}") from None

    lineas = texto.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lineas and lineas[-1] == "":
        lineas.pop()
    if not lineas or not lineas[0].strip():
        raise ErrorVerdad("archivo vacío o sin cabecera")
    if any(linea == "" for linea in lineas):
        raise ErrorVerdad("contiene líneas vacías entre los datos")

    cabecera = tuple(next(csv.reader([lineas[0]])))
    if cabecera != COLUMNAS:
        raise ErrorVerdad(
            f"cabecera inesperada: se esperaba {list(COLUMNAS)} y llegó "
            f"{list(cabecera)}"
        )

    filas: list[Fila] = []
    vistas: set[str] = set()
    for numero, linea in enumerate(lineas[1:], start=2):
        fila = _fila(next(csv.reader([linea])), numero)
        if fila.equipaje_id in vistas:
            raise ErrorVerdad(
                f"línea {numero}: {CLAVE} duplicada ({fila.equipaje_id}); una "
                "maleta tiene una sola verdad"
            )
        vistas.add(fila.equipaje_id)
        filas.append(fila)

    if not filas:
        raise ErrorVerdad("el archivo no tiene filas de datos")
    return Lote(archivo=str(archivo), filas=tuple(filas))


# ---------------------------------------------------------------------------
# Conexión (solo por DATABASE_URL, nunca por argumentos ni en la salida)
# ---------------------------------------------------------------------------
def dsn_desde_entorno() -> str:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        raise ErrorVerdad(
            "falta DATABASE_URL: exporte la conexión del rol confiable "
            "(AGENT.md §3); nunca se acepta por argumentos ni se versiona en el "
            "repositorio"
        )
    return dsn


def conectar(dsn: str, *, solo_lectura: bool = False) -> psycopg.Connection:
    try:
        conexion = psycopg.connect(dsn, connect_timeout=10)
    except psycopg.Error as exc:
        raise ErrorVerdad(f"no se pudo conectar: {ocultar(str(exc), dsn)}") from None
    if solo_lectura:
        conexion.read_only = True
    return conexion


# ---------------------------------------------------------------------------
# Carga idempotente
# ---------------------------------------------------------------------------
def cargar(conexion: psycopg.Connection, lote: Lote) -> Carga:
    """Carga el archivo en la transacción en curso y dice qué consiguió.

    Nunca borra y nunca sobrescribe: inserta las maletas que no tienen verdad e
    informa las que ya tenían una **distinta** sin tocarlas.
    """

    ids = [fila.equipaje_id for fila in lote.filas]
    with conexion.cursor() as cursor:
        cursor.execute(SQL_LEER_EXISTENTES, (ids,))
        existentes = {fila[0]: fila[1] for fila in cursor.fetchall()}

        nuevas = [fila for fila in lote.filas if fila.equipaje_id not in existentes]
        conflictivas = tuple(
            fila.equipaje_id
            for fila in lote.filas
            if fila.equipaje_id in existentes
            and existentes[fila.equipaje_id] != fila.verdad
        )

        insertadas = 0
        if nuevas:
            cursor.executemany(
                SQL_INSERTAR,
                [(fila.equipaje_id, Jsonb(fila.verdad)) for fila in nuevas],
            )
            insertadas = cursor.rowcount
            if insertadas != len(nuevas):
                raise ErrorVerdad(
                    f"la corrida insertó {insertadas} de {len(nuevas)} filas "
                    "nuevas: otra transacción escribió esas maletas, así que no "
                    "se informa una carga completa"
                )

    if conflictivas:
        return Carga(len(nuevas), len(conflictivas), "conflicto", conflictivas)
    if nuevas:
        return Carga(len(nuevas), 0, "nuevo")
    return Carga(0, 0, "repetido")


# ---------------------------------------------------------------------------
# Modos del CLI
# ---------------------------------------------------------------------------
def plan(archivo: Path) -> int:
    """``--seco``: imprime el plan sin conectar ni escribir."""

    lote = leer(archivo)
    print(
        f"seco{SEPARADOR}{lote.archivo}{SEPARADOR}tabla={TABLA}"
        f"{SEPARADOR}filas={lote.cuenta}{SEPARADOR}clave={CLAVE}"
        f"{SEPARADOR}fuente={FUENTE}"
    )
    print(f"seco{SEPARADOR}filas={lote.cuenta}{SEPARADOR}escritura=ninguna")
    return 0


def _resumen(lote: Lote, carga: Carga) -> None:
    print(
        f"verdad{SEPARADOR}{lote.archivo}{SEPARADOR}tabla={TABLA}"
        f"{SEPARADOR}filas={lote.cuenta}"
        f"{SEPARADOR}filas_nuevas={carga.nuevas}"
        f"{SEPARADOR}filas_omitidas={carga.omitidas}"
        f"{SEPARADOR}estado={carga.estado}"
    )
    print(
        f"verdad{SEPARADOR}filas={lote.cuenta}"
        f"{SEPARADOR}filas_nuevas={carga.nuevas}"
        f"{SEPARADOR}filas_omitidas={carga.omitidas}"
        f"{SEPARADOR}estado={'completo' if carga.converge else 'divergente'}"
    )


def cargar_desde_disco(archivo: Path) -> int:
    """Carga el archivo en una transacción e informa lo observado."""

    lote = leer(archivo)
    dsn = dsn_desde_entorno()
    conexion = conectar(dsn)
    try:
        with conexion.transaction():
            carga = cargar(conexion, lote)
    except psycopg.Error as exc:
        raise ErrorVerdad(ocultar(str(exc), dsn)) from None
    finally:
        conexion.close()

    _resumen(lote, carga)
    if not carga.converge:
        # El motivo va por `stderr` y nombra las maletas: sin ellas el operador
        # no sabe qué revisar. Nada se sobrescribió en este camino.
        ids = ", ".join(carga.conflictivas[:5])
        sobrantes = len(carga.conflictivas) - 5
        resto = "" if sobrantes <= 0 else f" (+{sobrantes} más)"
        print(
            f"error{SEPARADOR}{lote.archivo}{SEPARADOR}"
            f"{carga.omitidas} maleta(s) ya tenían otra verdad y no se "
            f"sobrescribieron: {ids}{resto}. Decide a mano cuál vale; "
            "--verificar muestra qué filas se separan del archivo",
            file=sys.stderr,
        )
        return 1
    return 0


def _separan(
    lote: Lote, guardadas: dict[str, dict[str, Any]]
) -> tuple[list[str], list[str], list[str]]:
    """Separa las filas del CSV de las de la tabla: faltan, sobran y discrepan.

    ``guardadas`` trae solo las filas de este productor (``fuente`` =
    ``CUADERNO``): las del generador y las reconstruidas son de otro y no
    cuentan como divergencia.
    """

    ids_csv = {fila.equipaje_id for fila in lote.filas}
    faltan = sorted(ids_csv - set(guardadas))
    sobran = sorted(set(guardadas) - ids_csv)
    discrepan = sorted(
        fila.equipaje_id
        for fila in lote.filas
        if fila.equipaje_id in guardadas and guardadas[fila.equipaje_id] != fila.verdad
    )
    return faltan, sobran, discrepan


def verificar(archivo: Path) -> int:
    """``--verificar``: solo lee y compara la tabla con el archivo."""

    lote = leer(archivo)
    dsn = dsn_desde_entorno()
    conexion = conectar(dsn, solo_lectura=True)
    try:
        with conexion.transaction():
            with conexion.cursor() as cursor:
                cursor.execute(SQL_LEER_TODO)
                todo = cursor.fetchall()
    except psycopg.Error as exc:
        raise ErrorVerdad(f"no se pudo verificar: {ocultar(str(exc), dsn)}") from None
    finally:
        conexion.close()

    guardadas = {
        equipaje_id: verdad
        for equipaje_id, verdad in todo
        if isinstance(verdad, dict) and verdad.get("fuente") == FUENTE
    }
    otras = len(todo) - len(guardadas)
    faltan, sobran, discrepan = _separan(lote, guardadas)
    coincidentes = lote.cuenta - len(faltan) - len(discrepan)

    conforme = True

    def control(nombre: str, cuerpo: str, ok: bool) -> None:
        nonlocal conforme
        conforme = conforme and ok
        print(
            f"verificar{SEPARADOR}{nombre}{SEPARADOR}{cuerpo}"
            f"{SEPARADOR}estado={'ok' if ok else 'fallo'}"
        )

    control(
        "filas",
        f"csv={lote.cuenta}{SEPARADOR}db={len(guardadas)}"
        f"{SEPARADOR}esperado={lote.cuenta}{SEPARADOR}otras_fuentes={otras}",
        len(guardadas) == lote.cuenta and not faltan and not sobran,
    )
    control(
        "contenido",
        f"csv={lote.cuenta}{SEPARADOR}db={coincidentes}"
        f"{SEPARADOR}esperado={lote.cuenta}",
        coincidentes == lote.cuenta and not discrepan,
    )
    control("faltantes", f"db={len(faltan)}{SEPARADOR}esperado=0", not faltan)
    control("sobrantes", f"db={len(sobran)}{SEPARADOR}esperado=0", not sobran)
    print(
        f"verificar{SEPARADOR}controles=4{SEPARADOR}"
        f"estado={'ok' if conforme else 'fallo'}"
    )

    if not conforme:
        detalle = []
        for etiqueta, ids in (
            ("faltan", faltan),
            ("sobran", sobran),
            ("discrepan", discrepan),
        ):
            if ids:
                muestra = ",".join(ids[:5])
                resto = "" if len(ids) <= 5 else f",…(+{len(ids) - 5})"
                detalle.append(f"{etiqueta}={muestra}{resto}")
        print(
            f"error{SEPARADOR}{lote.archivo}{SEPARADOR}la tabla y el archivo no "
            "coinciden (" + "; ".join(detalle) + "); no se escribió nada",
            file=sys.stderr,
        )
    return 0 if conforme else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cargar_verdad.py",
        description=(
            "Carga de una sola corrida de la verdad del simulador "
            "(notebooks/verdad_simulacion.csv → interno.verdad_simulacion, "
            "AGENT.md §2 y §7.2), con psycopg 3. Nada lee la tabla hoy: es una "
            "importación offline de las etiquetas del cuaderno."
        ),
        epilog=(
            "Modos: --seco valida el archivo e imprime el plan sin conectar ni "
            "escribir; --verificar solo lee (transacción READ ONLY) y compara "
            "filas, contenido, faltantes y sobrantes con la tabla, y sale con "
            "código 1 si algo diverge; sin modo carga el archivo en una "
            "transacción con ON CONFLICT (equipaje_id) DO NOTHING, que nunca "
            "sobrescribe. La clave natural es equipaje_id y cada fila se marca "
            "con verdad->>'fuente' = 'CUADERNO', distinta de 'GENERADOR' y "
            "'RECONSTRUCCION', que son de 018_verdad_simulacion.sql. Repetir la "
            "corrida informa filas_nuevas=0 y estado=repetido. Si una maleta ya "
            "tenía otra verdad, no se pisa: filas_omitidas=N, estado=conflicto y "
            "código 1. Un archivo malformado (cabecera, campos, "
            "equipaje_id duplicado, incidencia_final fuera de 0/1, instante sin "
            "zona) se rechaza ANTES de conectar y no deja nada escrito. La "
            "conexión se toma solo de la variable de entorno DATABASE_URL "
            "(AGENT.md §3): no hay bandera que la acepte y nunca se imprime. "
            "Producción usa el CSV que genera notebooks/00_generar_datasets, que "
            "está ignorado por git (.gitignore:26); --archivo permite cargar "
            "cualquier otra ruta (el fixture de las pruebas, por ejemplo)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--archivo",
        default=ARCHIVO_RELATIVO.as_posix(),
        help=(
            "CSV de la verdad a cargar, con la cabecera "
            f"{','.join(COLUMNAS)} (por omisión: {ARCHIVO_RELATIVO.as_posix()}, "
            "relativo al directorio actual)"
        ),
    )
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument(
        "--seco",
        action="store_true",
        help=(
            "dry-run: valida el archivo e imprime archivo, tabla, filas, clave "
            "y procedencia; no escribe ni conecta"
        ),
    )
    modo.add_argument(
        "--verificar",
        action="store_true",
        help=(
            "solo lectura: compara filas, contenido, faltantes y sobrantes de "
            "la tabla con el archivo y no escribe"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    archivo = Path(argumentos.archivo)
    try:
        if argumentos.seco:
            return plan(archivo)
        if argumentos.verificar:
            return verificar(archivo)
        return cargar_desde_disco(archivo)
    except ErrorVerdad as exc:
        print(f"error{SEPARADOR}{archivo}{SEPARADOR}{exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:  # defensa: ninguna ruta debe escapar sin sanear
        dsn = os.environ.get("DATABASE_URL", "")
        print(
            f"error{SEPARADOR}{archivo}{SEPARADOR}{ocultar(str(exc), dsn)}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
