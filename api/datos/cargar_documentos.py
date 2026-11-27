#!/usr/bin/env python3
"""Cargador idempotente del catálogo de conocimiento del Copiloto (T5 · S1).

Norma: ``AGENT.md`` §6.2 (catálogo documental, validación de importación), §7.1
(``public.documento_conocimiento``), §7.2 (importación idempotente: hash canónico,
una transacción, nunca ``TRUNCATE`` ni borrado) y §3/§8 (la conexión llega solo
por ``DATABASE_URL``, con el rol confiable de migraciones o ``service_role``;
nunca el login del API a través de una bandera).

Qué carga
---------

``datasets/agentes/base_conocimiento.json`` —el archivo versionado, de solo
lectura— en las dos tablas de ``017_documento_conocimiento.sql``:

    public.base_conocimiento       una fila: metadatos del catálogo y huella
    public.documento_conocimiento  los ocho documentos, uno por `documento_id`

El archivo sigue siendo la fuente **del lote**; la fuente de la **petición** es
la tabla, que el servicio lee con ``public.documentos_conocimiento()``
(``api/app/servicios/documentos.py``). ``datasets/`` nunca se modifica.

Modos (documentados también en ``--help``):

- ``--seco``: valida el catálogo e imprime el plan (archivo, tabla, documentos y
  huella) y **no escribe nada**; no abre conexión ni necesita ``DATABASE_URL``.
- ``--verificar``: **solo lee** (transacción ``READ ONLY``) y compara la tabla
  con el archivo: número de documentos, presencia de ``DOC-001``…``DOC-005``,
  contenido documento a documento y huella canónica. Una carga parcial —o una
  fila editada a mano— deja de pasar inadvertida. También detecta un documento
  **retirado del archivo**, porque el cargador por omisión nunca borra filas.
  Lee las tablas directamente: no ejecuta la función del API.
- sin modo: carga el catálogo en **una transacción**. Cada documento usa su
  clave natural (``documento_id``) con ``INSERT … ON CONFLICT (documento_id) DO
  UPDATE``; el camino por omisión **nunca borra**. La corrida compara el
  conjunto de ``documento_id`` de la tabla con el del archivo: una huella igual
  **no** certifica nada por sí sola. Si falta un documento, lo inserta; si
  cambió, lo actualiza; si la tabla tiene filas que el archivo ya no contiene,
  **no escribe nada**, informa ``estado=divergente`` con los ids que faltan y
  los que sobran, y sale con código ``1``. La huella canónica solo se escribe
  cuando la corrida converge.
- ``--reparar``: la carga que converge. Hace lo mismo y además **elimina** las
  filas que el archivo ya no contiene, en la **misma** transacción: un fallo
  deja la tabla como estaba. Es la única vía que borra y es opt-in.

Un mismo contenido, con la tabla igual al archivo, informa ``filas_nuevas=0``,
``filas_actualizadas=0``, ``filas_eliminadas=0`` y ``estado=repetido`` y **no
escribe**; un documento corregido se actualiza en su lugar y no se duplica.

La validación del catálogo es la de §6.2 y **no** se reimplementa aquí: se
reutiliza ``app.servicios.documentos.cargar_base_conocimiento_archivo``, el
mismo código que después lee la tabla, así que el cargador rechaza exactamente
lo que el lector rechazaría. Esa validación corre **antes** de conectar: un JSON
inválido (``id`` duplicado, documento requerido ausente, campo malformado) sale
con código ``1`` y no deja ninguna fila ni metadatos escritos.

El hash se calcula sobre la forma canónica del JSON: UTF-8 sin BOM, sin
depender de la indentación ni del orden de claves, y con los documentos
ordenados por ``id``. Así el mismo contenido produce el mismo hash aunque el
archivo se reimprima.

La conexión llega **solo** por ``DATABASE_URL`` (``AGENT.md`` §3): no hay
bandera que la acepte por argumentos y nunca se imprime la cadena.

Uso local (nunca contra una base viva desde este repositorio)::

    # defina DATABASE_URL con la conexión de su Postgres local, p. ej.
    # postgresql://postgres@127.0.0.1:5432/<base_local>
    python api/datos/cargar_documentos.py --directorio datasets --seco
    python api/datos/cargar_documentos.py --directorio datasets --verificar
    python api/datos/cargar_documentos.py --directorio datasets
    python api/datos/cargar_documentos.py --directorio datasets --reparar

Ver ``api/datos/DOCUMENTOS.md`` para el contrato operativo y
``api/datos/APLICACION.md`` §3 para el orden del despliegue.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

RAIZ_API = Path(__file__).resolve().parents[1]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

# `ocultar` es el saneo de la cadena de conexión que ya usa el importador: las
# credenciales no se duplican ni aparecen en un mensaje de error de este script.
from importar import ocultar  # noqa: E402  (mismo directorio)

from app.servicios.documentos import (  # noqa: E402
    IDS_REQUERIDOS,
    BaseConocimiento,
    Documento,
    ErrorBaseConocimiento,
    cargar_base_conocimiento_archivo,
    dsn_del_almacen,
)

SEPARADOR = " | "
ARCHIVO_RELATIVO = Path("agentes") / "base_conocimiento.json"
TABLA = "public.documento_conocimiento"
TABLA_BASE = "public.base_conocimiento"
#: Clave natural del catálogo cargado (una sola fila en `base_conocimiento`).
BASE_ID = "COPILOTO"
BOM_UTF8 = b"\xef\xbb\xbf"

SQL_UPSERT_BASE = f"""
insert into {TABLA_BASE}
       (base_id, nombre, version, tipo, descripcion, huella_sha256)
values (%s, %s, %s, %s, %s, %s)
on conflict (base_id) do update
   set nombre        = excluded.nombre,
       version       = excluded.version,
       tipo          = excluded.tipo,
       descripcion   = excluded.descripcion,
       huella_sha256 = excluded.huella_sha256
"""

SQL_UPSERT_DOCUMENTO = f"""
insert into {TABLA}
       (documento_id, base_id, categoria, pregunta, respuesta,
        preguntas_alternativas, alias, fuente_url)
values (%s, %s, %s, %s, %s, %s, %s, %s)
on conflict (documento_id) do update
   set base_id                = excluded.base_id,
       categoria              = excluded.categoria,
       pregunta               = excluded.pregunta,
       respuesta              = excluded.respuesta,
       preguntas_alternativas = excluded.preguntas_alternativas,
       alias                  = excluded.alias,
       fuente_url             = excluded.fuente_url
"""

#: Retirada de las filas que el archivo ya no contiene. Solo se ejecuta con
#: ``--reparar``; el cargador por omisión nunca borra.
SQL_BORRAR_SOBRANTES = f"delete from {TABLA} where documento_id = any(%s)"


class ErrorCatalogo(RuntimeError):
    """Falla de lectura, validación o base de datos; la reporta el CLI."""


@dataclass(frozen=True)
class Lote:
    """El catálogo ya validado y canonizado, listo para cargarse."""

    archivo: str
    base: BaseConocimiento
    canonico: bytes
    huella: str

    @property
    def documentos(self) -> tuple[Documento, ...]:
        return tuple(self.base.documentos.values())

    @property
    def cuenta(self) -> int:
        return len(self.base.documentos)


@dataclass(frozen=True)
class Carga:
    """Resultado de una corrida de carga sobre la tabla.

    ``estado`` es el resultado observado, no una etiqueta fija:

    - ``nuevo`` / ``actualizado`` / ``mixto``: la corrida escribió altas, cambios
      o ambas cosas, y la tabla quedó igual al archivo;
    - ``reparado``: además eliminó filas que el archivo ya no contiene
      (``--reparar``) y la tabla quedó igual al archivo;
    - ``metadatos``: solo cambiaron los metadatos del catálogo;
    - ``repetido``: no había nada que escribir;
    - ``divergente``: la tabla y el archivo no tienen el mismo conjunto de
      ``documento_id`` y la corrida **no escribió nada**; ``faltantes`` y
      ``sobrantes`` dicen qué ids las separan.
    """

    nuevas: int
    actualizadas: int
    eliminadas: int
    estado: str
    faltantes: tuple[str, ...] = ()
    sobrantes: tuple[str, ...] = ()

    @property
    def converge(self) -> bool:
        """¿La tabla quedó igual al archivo después de la corrida?"""

        return self.estado != "divergente"


# ---------------------------------------------------------------------------
# Canonización y lectura del catálogo (solo lectura)
# ---------------------------------------------------------------------------
def canonizar(crudo: bytes) -> bytes:
    """Forma canónica del JSON: sin BOM, sin depender de formato ni de orden.

    El mismo contenido produce el mismo hash aunque el archivo se reimprima con
    otra indentación o con las claves en otro orden, y los documentos quedan
    ordenados por ``id`` (su clave natural). El orden de los documentos no
    cambia el resultado de la carga: cada uno es una fila con su clave.
    """

    texto = crudo[len(BOM_UTF8):] if crudo.startswith(BOM_UTF8) else crudo
    try:
        contenido = json.loads(texto.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise ErrorCatalogo(f"no es UTF-8 válido ({exc.reason})") from None
    except json.JSONDecodeError as exc:
        raise ErrorCatalogo(f"JSON inválido ({exc.msg}, línea {exc.lineno})") from None

    if not isinstance(contenido, dict):
        raise ErrorCatalogo("la raíz debe ser un objeto JSON con la lista 'documentos'")
    documentos = contenido.get("documentos")
    if isinstance(documentos, list):
        contenido = {**contenido, "documentos": sorted(documentos, key=_clave_de_orden)}

    return (
        json.dumps(contenido, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def _clave_de_orden(documento: object) -> tuple[int, str]:
    """Orden estable de los documentos: por ``id`` y, si falta, al final."""

    identificador = documento.get("id") if isinstance(documento, dict) else None
    if isinstance(identificador, str):
        return (0, identificador)
    return (1, "")


def leer(directorio: Path) -> Lote:
    """Lee, canoniza y valida el catálogo; nunca modifica ``datasets/``."""

    archivo = directorio / ARCHIVO_RELATIVO
    if not archivo.is_file():
        raise ErrorCatalogo(f"no existe {archivo}")
    canonico = canonizar(archivo.read_bytes())
    try:
        base = cargar_base_conocimiento_archivo(archivo)
    except ErrorBaseConocimiento as exc:
        raise ErrorCatalogo(str(exc)) from None
    return Lote(
        archivo=ARCHIVO_RELATIVO.as_posix(),
        base=base,
        canonico=canonico,
        huella=hashlib.sha256(canonico).hexdigest(),
    )


# ---------------------------------------------------------------------------
# Conexión (solo por DATABASE_URL, nunca por argumentos ni en la salida)
# ---------------------------------------------------------------------------
def dsn_desde_entorno() -> str:
    dsn = dsn_del_almacen()
    if dsn is None:
        raise ErrorCatalogo(
            "falta DATABASE_URL: exporte la conexión del rol confiable "
            "(AGENT.md §3); nunca se acepta por argumentos ni se versiona en el "
            "repositorio"
        )
    return dsn


def conectar(dsn: str, *, solo_lectura: bool = False) -> psycopg.Connection:
    try:
        conexion = psycopg.connect(dsn, connect_timeout=10)
    except psycopg.Error as exc:
        raise ErrorCatalogo(f"no se pudo conectar: {ocultar(str(exc), dsn)}") from None
    if solo_lectura:
        conexion.read_only = True
    return conexion


# ---------------------------------------------------------------------------
# Carga idempotente
# ---------------------------------------------------------------------------
def _firma(documento: Documento) -> tuple[object, ...]:
    """Columnas que identifican el contenido de una fila, para comparar."""

    return (
        BASE_ID,
        documento.categoria,
        documento.pregunta,
        documento.respuesta,
        list(documento.preguntas_alternativas),
        list(documento.alias),
        documento.fuente_url,
    )


def _leer_firmas(cursor) -> dict[str, tuple[object, ...]]:
    cursor.execute(
        f"select documento_id, base_id, categoria, pregunta, respuesta, "
        f"preguntas_alternativas, alias, fuente_url from {TABLA}"
    )
    return {fila[0]: tuple(fila[1:]) for fila in cursor.fetchall()}


def _leer_huella(cursor) -> str | None:
    """Huella canónica guardada del catálogo, o ``None`` si no hay fila base."""

    cursor.execute(
        f"select huella_sha256 from {TABLA_BASE} where base_id = %s",
        (BASE_ID,),
    )
    fila = cursor.fetchone()
    return None if fila is None else fila[0]


def _filas(lote: Lote, documentos: list[Documento]) -> list[tuple[object, ...]]:
    return [(documento.documento_id, *_firma(documento)) for documento in documentos]


def cargar(
    conexion: psycopg.Connection,
    lote: Lote,
    *,
    reparar: bool = False,
) -> Carga:
    """Carga el catálogo en la transacción en curso y dice qué consiguió.

    Una huella igual **no** certifica nada por sí sola: el éxito exige que el
    conjunto de ``documento_id`` de la tabla coincida con el del archivo.

    - Sin ``reparar``: inserta lo que falta y actualiza lo que cambió, pero si
      la tabla tiene filas que el archivo ya no contiene **no escribe nada** y
      devuelve ``divergente`` con los ids que separan a los dos conjuntos. La
      huella no se toca: no puede certificar una tabla que no es el archivo.
    - Con ``reparar``: además elimina esas filas, en la **misma** transacción,
      de modo que un fallo deja la tabla como estaba.

    En ambos caminos la huella solo se escribe cuando la corrida converge.
    """

    with conexion.cursor() as cursor:
        huella_almacen = _leer_huella(cursor)
        existentes = _leer_firmas(cursor)
        ids_archivo = {documento.documento_id for documento in lote.documentos}
        faltantes = tuple(sorted(ids_archivo - set(existentes)))
        sobrantes = tuple(sorted(set(existentes) - ids_archivo))
        actualizadas = [
            documento
            for documento in lote.documentos
            if documento.documento_id in existentes
            and existentes[documento.documento_id] != _firma(documento)
        ]
        nuevas = [
            documento
            for documento in lote.documentos
            if documento.documento_id in faltantes
        ]

        if sobrantes and not reparar:
            # Nada se escribe: insertar aquí dejaría la tabla igual de divergente
            # y la huella no puede certificar un conjunto que no es el archivo.
            return Carga(
                0,
                0,
                0,
                "divergente",
                faltantes=faltantes,
                sobrantes=sobrantes,
            )

        sin_cambios = not faltantes and not sobrantes and not actualizadas
        if sin_cambios and huella_almacen == lote.huella:
            # Mismo contenido y misma tabla: se informa 0 y no se escribe nada.
            return Carga(0, 0, 0, "repetido")

        pendientes = [*nuevas, *actualizadas]
        # La fila base va primero: es la clave a la que apunta la FK de los
        # documentos.
        cursor.execute(
            SQL_UPSERT_BASE,
            (
                BASE_ID,
                lote.base.nombre,
                lote.base.version,
                lote.base.tipo,
                lote.base.descripcion,
                lote.huella,
            ),
        )
        if pendientes:
            cursor.executemany(SQL_UPSERT_DOCUMENTO, _filas(lote, pendientes))
        if reparar and sobrantes:
            cursor.execute(SQL_BORRAR_SOBRANTES, (list(sobrantes),))

    if reparar and sobrantes:
        return Carga(len(nuevas), len(actualizadas), len(sobrantes), "reparado")
    if nuevas and actualizadas:
        return Carga(len(nuevas), len(actualizadas), 0, "mixto")
    if nuevas:
        return Carga(len(nuevas), 0, 0, "nuevo")
    if actualizadas:
        return Carga(0, len(actualizadas), 0, "actualizado")
    # Solo cambiaron los metadatos del catálogo (nombre, versión, tipo o
    # descripción): ningún documento cambió y la huella se actualizó.
    return Carga(0, 0, 0, "metadatos")


# ---------------------------------------------------------------------------
# Modos del CLI
# ---------------------------------------------------------------------------
def plan(directorio: Path) -> int:
    """``--seco``: imprime el plan sin conectar ni escribir."""

    lote = leer(directorio)
    print(
        f"seco{SEPARADOR}{lote.archivo}{SEPARADOR}tabla={TABLA}"
        f"{SEPARADOR}documentos={lote.cuenta}{SEPARADOR}huella={lote.huella}"
    )
    print(f"seco{SEPARADOR}documentos={lote.cuenta}{SEPARADOR}escritura=ninguna")
    return 0


def cargar_desde_disco(directorio: Path, reparar: bool = False) -> int:
    """Carga el catálogo en una transacción; ``reparar`` converge la tabla."""

    lote = leer(directorio)
    dsn = dsn_desde_entorno()
    conexion = conectar(dsn)
    try:
        with conexion.transaction():
            carga = cargar(conexion, lote, reparar=reparar)
    except psycopg.Error as exc:
        raise ErrorCatalogo(ocultar(str(exc), dsn)) from None
    finally:
        conexion.close()

    print(
        f"catalogo{SEPARADOR}{lote.archivo}{SEPARADOR}tabla={TABLA}"
        f"{SEPARADOR}documentos={lote.cuenta}"
        f"{SEPARADOR}filas_nuevas={carga.nuevas}"
        f"{SEPARADOR}filas_actualizadas={carga.actualizadas}"
        f"{SEPARADOR}filas_eliminadas={carga.eliminadas}"
        f"{SEPARADOR}estado={carga.estado}{SEPARADOR}huella={lote.huella}"
    )
    print(
        f"catalogo{SEPARADOR}documentos={lote.cuenta}"
        f"{SEPARADOR}filas_nuevas={carga.nuevas}"
        f"{SEPARADOR}filas_actualizadas={carga.actualizadas}"
        f"{SEPARADOR}filas_eliminadas={carga.eliminadas}"
        f"{SEPARADOR}estado={'completo' if carga.converge else 'divergente'}"
    )
    if not carga.converge:
        # El motivo va por `stderr` y nombra los ids: sin ellos, el operador no
        # sabe qué reparar. Nada se escribió en este camino.
        detalle = []
        if carga.faltantes:
            detalle.append("faltan=" + ",".join(carga.faltantes))
        if carga.sobrantes:
            detalle.append("sobran=" + ",".join(carga.sobrantes))
        print(
            f"error{SEPARADOR}{lote.archivo}{SEPARADOR}la tabla y el archivo no "
            "tienen los mismos documentos ("
            + "; ".join(detalle)
            + "); no se escribió nada: vuelve a cargar con --reparar",
            file=sys.stderr,
        )
        return 1
    return 0


def verificar(directorio: Path) -> int:
    """``--verificar``: solo lee y compara la tabla con el archivo.

    Lee las tablas directamente (``SELECT`` del rol confiable), sin ejecutar la
    función del API: el cargador no necesita ese privilegio.
    """

    lote = leer(directorio)
    dsn = dsn_desde_entorno()
    conexion = conectar(dsn, solo_lectura=True)
    try:
        with conexion.transaction():
            with conexion.cursor() as cursor:
                huella_almacen = _leer_huella(cursor)
                guardados = _leer_firmas(cursor)
    except psycopg.Error as exc:
        raise ErrorCatalogo(f"no se pudo verificar: {ocultar(str(exc), dsn)}") from None
    finally:
        conexion.close()

    en_tabla = len(guardados)
    requeridos_archivo = sum(
        1 for requerido in IDS_REQUERIDOS if requerido in lote.base.documentos
    )
    requeridos_tabla = sum(1 for requerido in IDS_REQUERIDOS if requerido in guardados)
    coincidentes = sum(
        1
        for documento in lote.documentos
        if guardados.get(documento.documento_id) == _firma(documento)
    )

    conforme = True

    def control(nombre: str, archivo: object, db: object, esperado: object) -> None:
        nonlocal conforme
        ok = archivo == db == esperado
        conforme = conforme and ok
        print(
            f"verificar{SEPARADOR}{nombre}{SEPARADOR}archivo={archivo}"
            f"{SEPARADOR}db={db}{SEPARADOR}esperado={esperado}"
            f"{SEPARADOR}estado={'ok' if ok else 'fallo'}"
        )

    control("documentos", lote.cuenta, en_tabla, lote.cuenta)
    control("requeridos", requeridos_archivo, requeridos_tabla, len(IDS_REQUERIDOS))
    control("contenido", lote.cuenta, coincidentes, lote.cuenta)

    huella_ok = huella_almacen == lote.huella
    conforme = conforme and huella_ok
    print(
        f"verificar{SEPARADOR}huella{SEPARADOR}archivo={lote.huella}"
        f"{SEPARADOR}db={huella_almacen or 'ninguna'}"
        f"{SEPARADOR}estado={'ok' if huella_ok else 'fallo'}"
    )
    print(
        f"verificar{SEPARADOR}controles=4"
        f"{SEPARADOR}estado={'ok' if conforme else 'fallo'}"
    )
    return 0 if conforme else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cargar_documentos.py",
        description=(
            "Cargador idempotente del catálogo del Copiloto "
            "(datasets/agentes/base_conocimiento.json → "
            "public.documento_conocimiento, AGENT.md §6.2 y §7.1), con psycopg 3."
        ),
        epilog=(
            "Modos: --seco valida el catálogo e imprime el plan sin conectar ni "
            "escribir; --verificar solo lee (transacción READ ONLY) y compara "
            "documentos, requeridos, contenido y huella con la tabla; sin modo "
            "carga el catálogo en una transacción con ON CONFLICT (documento_id) "
            "DO UPDATE y huella canónica del JSON; --reparar carga y además "
            "elimina las filas que el archivo ya no contiene, en la misma "
            "transacción. Una huella igual NO certifica la carga por sí sola: la "
            "corrida compara el conjunto de documento_id de la tabla con el del "
            "archivo. Si la tabla tiene filas que el archivo no tiene y no se "
            "pasó --reparar, no se escribe nada, el estado es divergente y sale "
            "con código 1 nombrando los ids que faltan y los que sobran; la "
            "huella no se toca. Sin divergencia, estado=nuevo es una carga "
            "inicial, actualizado una corrección de documentos, mixto las dos "
            "cosas, metadatos una corrección de solo nombre, versión, tipo o "
            "descripción, reparado una corrida con --reparar que retiró filas, y "
            "repetido una corrida sin nada que escribir. El resumen informa "
            "estado=completo solo cuando los conjuntos coinciden. Un catálogo "
            "inválido "
            "(id duplicado, documento requerido ausente, campo malformado) se "
            "rechaza ANTES de conectar y no deja nada escrito. La conexión se "
            "toma solo de la variable de entorno DATABASE_URL (AGENT.md §3): no "
            "hay bandera que la acepte y nunca se imprime. datasets/ nunca se "
            "modifica."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--directorio",
        default="datasets",
        help=(
            "directorio con agentes/base_conocimiento.json "
            "(por omisión: datasets)"
        ),
    )
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument(
        "--seco",
        action="store_true",
        help=(
            "dry-run: valida el catálogo e imprime archivo, tabla, documentos y "
            "huella; no escribe ni conecta"
        ),
    )
    modo.add_argument(
        "--verificar",
        action="store_true",
        help=(
            "solo lectura: compara documentos, requeridos, contenido y huella "
            "de la tabla con el archivo y no escribe"
        ),
    )
    modo.add_argument(
        "--reparar",
        action="store_true",
        help=(
            "carga y converge: además elimina las filas que el archivo ya no "
            "contiene, en una sola transacción; sin esta bandera la carga nunca "
            "borra y una fila sobrante deja la corrida en divergente (código 1)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    directorio = Path(argumentos.directorio)
    try:
        if argumentos.seco:
            return plan(directorio)
        if argumentos.verificar:
            return verificar(directorio)
        return cargar_desde_disco(directorio, reparar=argumentos.reparar)
    except (ErrorCatalogo, ErrorBaseConocimiento) as exc:
        print(f"error{SEPARADOR}{ARCHIVO_RELATIVO.as_posix()}{SEPARADOR}{exc}",
              file=sys.stderr)
        return 1
    except psycopg.Error as exc:  # defensa: ninguna ruta debe escapar sin sanear
        dsn = dsn_del_almacen() or ""
        print(
            f"error{SEPARADOR}{ARCHIVO_RELATIVO.as_posix()}{SEPARADOR}"
            f"{ocultar(str(exc), dsn)}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
