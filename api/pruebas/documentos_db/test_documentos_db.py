#!/usr/bin/env python3
"""Pruebas de comportamiento del catálogo de conocimiento en Postgres (T5 · S1).

Cubren la unidad que muda el catálogo del Copiloto de ``AGENT.md`` §6.2/§7.1
desde ``datasets/agentes/base_conocimiento.json`` a la base, sobre las
migraciones commiteadas ``001_esquema.sql`` y ``002_rls.sql`` y la nueva
``017_documento_conocimiento.sql``:

- **carga idempotente**: el cargador deja los ocho documentos, una segunda
  corrida informa ``filas_nuevas=0`` y ``estado=repetido`` y **no escribe**
  (``actualizado_en`` no cambia);
- **un documento cambiado se actualiza**: la tercera corrida, con otra
  ``respuesta``, informa ``filas_actualizadas=1`` y deja **ocho** filas, no nueve;
- **rechazo sin carga parcial**: un JSON con ``id`` duplicado, con un documento
  requerido ausente o con una fila malformada sale con código distinto de ``0``,
  deja la tabla igual y no escribe metadatos;
- **el lector rewireado devuelve lo mismo que el archivo**: los ocho documentos
  y la cita documental de las mismas preguntas son idénticos por los dos caminos,
  y el lector con ``DATABASE_URL`` no toca el archivo;
- **fallo cerrado**: sin ``DATABASE_URL`` el lector usa el archivo de forma
  explícita y, con la tabla vacía, **no** cae al archivo: falla;
- **ACL de fallo cerrado**: ``api_app`` ejecuta solo la función acotada, no lee
  las tablas, y ``anon``/``authenticated`` no tienen privilegios; RLS queda
  activa y sin políticas en las dos tablas.

Ejecución (necesita ``psycopg``; no se instala nada)::

    api/datos/.venv/bin/python -m unittest discover -s api/pruebas/documentos_db -v

La base es un Postgres 16 desechable en Docker con el puerto publicado solo en
loopback; si Docker o la imagen no están disponibles, las pruebas se omiten con
motivo explícito. El escenario es el catálogo real de ``datasets/`` (ocho
documentos) copiado a un directorio temporal por prueba.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import psycopg

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ = RAIZ_API.parent
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from pg_local import (  # noqa: E402  (mismo directorio)
    LOGIN,
    USUARIO,
    PostgresLocal,
)

from app.servicios import documentos  # noqa: E402

CARGADOR = RAIZ / "api" / "datos" / "cargar_documentos.py"
DATASETS = RAIZ / "datasets"
CATALOGO = DATASETS / "agentes" / "base_conocimiento.json"
SEPARADOR = " | "
ARCHIVO = "agentes/base_conocimiento.json"
TABLA = "public.documento_conocimiento"
TABLA_BASE = "public.base_conocimiento"
TOTAL_DOCUMENTOS = 8
DOCUMENTO_REQUERIDO = "DOC-005"
#: DSN que no puede resolverse: prueba que un modo no abre conexión.
DSN_IMPOSIBLE = "postgresql://nadie@127.0.0.1:1/ninguna"

_PG: PostgresLocal | None = None
_ERROR_ARRANQUE: str | None = None


def setUpModule() -> None:  # noqa: N802 (API de unittest)
    global _PG, _ERROR_ARRANQUE
    pg = PostgresLocal()
    try:
        pg.iniciar()
    except unittest.SkipTest:
        raise
    except Exception as error:  # noqa: BLE001 (se reporta como fallo del módulo)
        _ERROR_ARRANQUE = str(error)
        return
    try:
        for nombre, resultado in pg.aplicar_migraciones().items():
            if resultado.codigo != 0:
                raise RuntimeError(f"la migración {nombre} falló: {resultado.error.strip()}")
        privilegios = pg.simular_privilegios_por_defecto()
        if privilegios.codigo != 0:
            raise RuntimeError(
                f"no se simularon los privilegios por defecto: {privilegios.error.strip()}"
            )
        # La migración se aplica dos veces: es aditiva y no falla al repetirse.
        repetida = pg.psql(archivo="/migraciones/017_documento_conocimiento.sql")
        if repetida.codigo != 0:
            raise RuntimeError(f"la migración no es repetible: {repetida.error.strip()}")
        roles = pg.crear_roles_de_acceso()
        if roles.codigo != 0:
            raise RuntimeError(f"no se crearon los roles de acceso: {roles.error.strip()}")
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


def python_del_cargador() -> str:
    """Intérprete con psycopg 3 (el driver del cargador, ``AGENT.md`` §3)."""

    comprobacion = subprocess.run(
        [sys.executable, "-c", "import psycopg"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if comprobacion.returncode != 0:
        raise unittest.SkipTest(
            f"el intérprete {sys.executable} no tiene psycopg 3: "
            "el cargador no se puede ejercer (no se instala nada)"
        )
    return sys.executable


def entorno(dsn: str | None) -> dict[str, str]:
    limpio = {clave: valor for clave, valor in os.environ.items() if clave != "DATABASE_URL"}
    if dsn is not None:
        limpio["DATABASE_URL"] = dsn
    return limpio


def catalogo(mutar=None) -> dict:
    """Copia en memoria del catálogo real, con la mutación pedida."""

    crudo = json.loads(CATALOGO.read_text(encoding="utf-8-sig"))
    if mutar is not None:
        mutar(crudo)
    return crudo


def escribir(directorio: Path, contenido) -> Path:
    """Escribe un catálogo en ``<directorio>/agentes/base_conocimiento.json``."""

    destino = directorio / ARCHIVO
    destino.parent.mkdir(parents=True, exist_ok=True)
    texto = contenido if isinstance(contenido, str) else json.dumps(contenido, ensure_ascii=False)
    destino.write_text(texto, encoding="utf-8")
    return destino


def correr(argumentos: list[str], directorio: Path, dsn: str | None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [python_del_cargador(), str(CARGADOR), "--directorio", str(directorio), *argumentos],
        capture_output=True,
        text=True,
        timeout=600,
        cwd=RAIZ,
        env=entorno(dsn),
    )


def partes(linea: str) -> dict[str, str]:
    """Campos ``clave=valor`` de una línea `` | `` del cargador."""

    campos: dict[str, str] = {}
    for trozo in linea.split(SEPARADOR):
        if "=" in trozo:
            clave, valor = trozo.split("=", 1)
            campos[clave] = valor
    return campos


class BaseDocumentos(unittest.TestCase):
    """Base desechable por módulo y un directorio temporal por prueba."""

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None
        self.pg = _PG
        self.directorio = Path(tempfile.mkdtemp(prefix="latam-documentos-"))
        self.addCleanup(shutil.rmtree, self.directorio, True)
        self.limpiar()

    # -- utilidades ------------------------------------------------------
    def limpiar(self) -> None:
        self.pg.consulta(f"delete from {TABLA}; delete from {TABLA_BASE};")

    def conectar(self, usuario: str = USUARIO):
        conexion = psycopg.connect(self.pg.dsn(usuario))
        self.addCleanup(conexion.close)
        return conexion

    def catalogo_en_temporal(self, mutar=None) -> Path:
        return escribir(self.directorio, catalogo(mutar))

    def cargar(self, argumentos: list[str] | None = None) -> subprocess.CompletedProcess:
        proceso = correr(list(argumentos or []), self.directorio, self.pg.dsn(USUARIO))
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        return proceso

    def documentos(self) -> int:
        return self.pg.cuenta(TABLA)

    def huella(self) -> str:
        return self.pg.escalar(f"select huella_sha256 from {TABLA_BASE}")


class PruebaPlanSinBase(unittest.TestCase):
    """El plan no necesita Docker ni base: se prueba sin conexión."""

    @classmethod
    def setUpClass(cls) -> None:
        python_del_cargador()

    def test_ayuda_documenta_los_modos_y_la_conexion_por_entorno(self) -> None:
        proceso = subprocess.run(
            [python_del_cargador(), str(CARGADOR), "--help"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=RAIZ,
            env=entorno(None),
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertIn("--seco", proceso.stdout)
        self.assertIn("--verificar", proceso.stdout)
        self.assertIn("DATABASE_URL", proceso.stdout)
        # La conexión no se acepta por argumentos ni se documenta allí.
        self.assertNotIn("--dsn", proceso.stdout)
        self.assertNotIn("--psql", proceso.stdout)

    def test_seco_lista_el_catalogo_y_no_abre_conexion(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latam-documentos-") as temporal:
            escribir(Path(temporal), catalogo())
            proceso = correr(["--seco"], Path(temporal), DSN_IMPOSIBLE)
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        lineas = proceso.stdout.splitlines()
        self.assertEqual(len(lineas), 2, lineas)
        campos = partes(lineas[0])
        self.assertEqual(lineas[0].split(SEPARADOR)[:2], ["seco", ARCHIVO], lineas[0])
        self.assertEqual(campos["tabla"], TABLA)
        self.assertEqual(campos["documentos"], str(TOTAL_DOCUMENTOS))
        self.assertRegex(campos["huella"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            lineas[1],
            f"seco{SEPARADOR}documentos={TOTAL_DOCUMENTOS}{SEPARADOR}escritura=ninguna",
        )


class PruebaCarga(BaseDocumentos):
    """Carga idempotente, actualización en su lugar y rechazo sin escritura."""

    def test_la_carga_inicial_deja_los_ocho_documentos(self) -> None:
        self.catalogo_en_temporal()
        proceso = self.cargar()

        lineas = proceso.stdout.splitlines()
        self.assertEqual(len(lineas), 2, lineas)
        self.assertEqual(lineas[0].split(SEPARADOR)[:2], ["catalogo", ARCHIVO], lineas[0])
        campos = partes(lineas[0])
        self.assertEqual(campos["tabla"], TABLA)
        self.assertEqual(campos["documentos"], str(TOTAL_DOCUMENTOS))
        self.assertEqual(campos["filas_nuevas"], str(TOTAL_DOCUMENTOS))
        self.assertEqual(campos["filas_actualizadas"], "0")
        self.assertEqual(campos["filas_eliminadas"], "0")
        self.assertEqual(campos["estado"], "nuevo")
        self.assertRegex(campos["huella"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            lineas[1],
            f"catalogo{SEPARADOR}documentos={TOTAL_DOCUMENTOS}"
            f"{SEPARADOR}filas_nuevas={TOTAL_DOCUMENTOS}"
            f"{SEPARADOR}filas_actualizadas=0{SEPARADOR}filas_eliminadas=0"
            f"{SEPARADOR}estado=completo",
        )

        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS)
        ids = self.pg.filas(f"select documento_id from {TABLA} order by documento_id")
        self.assertEqual(ids, [f"DOC-00{n}" for n in range(1, TOTAL_DOCUMENTOS + 1)])
        self.assertEqual(self.pg.escalar(f"select count(*) from {TABLA_BASE}"), "1")

    def test_la_segunda_corrida_no_duplica_ni_escribe(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()
        antes = self.pg.escalar(
            f"select max(actualizado_en)::text from {TABLA}"
        )

        proceso = self.cargar()

        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["filas_nuevas"], "0")
        self.assertEqual(campos["filas_actualizadas"], "0")
        self.assertEqual(campos["filas_eliminadas"], "0")
        self.assertEqual(campos["estado"], "repetido")
        # `completo` se calcula: los conjuntos de ids coinciden.
        self.assertEqual(
            partes(proceso.stdout.splitlines()[1])["estado"], "completo"
        )
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS)
        # Sin escritura: ningún disparador de actualización se disparó.
        self.assertEqual(
            self.pg.escalar(f"select max(actualizado_en)::text from {TABLA}"), antes
        )

    def test_un_documento_cambiado_se_actualiza_sin_duplicar(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()
        huella_antes = self.huella()

        def cambiar(crudo: dict) -> None:
            for documento in crudo["documentos"]:
                if documento["id"] == "DOC-002":
                    documento["respuesta"] = "Respuesta corregida en la prueba."

        self.catalogo_en_temporal(cambiar)
        proceso = self.cargar()

        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["filas_nuevas"], "0")
        self.assertEqual(campos["filas_actualizadas"], "1")
        self.assertEqual(campos["filas_eliminadas"], "0")
        self.assertEqual(campos["estado"], "actualizado")
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS)
        self.assertNotEqual(self.huella(), huella_antes)
        self.assertEqual(
            self.pg.escalar(
                f"select respuesta from {TABLA} where documento_id = 'DOC-002'"
            ),
            "Respuesta corregida en la prueba.",
        )

    def test_estado_mixto_con_altas_y_cambios(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()

        def cambiar_y_agregar(crudo: dict) -> None:
            for documento in crudo["documentos"]:
                if documento["id"] == "DOC-002":
                    documento["respuesta"] = "Respuesta corregida en la prueba."
            crudo["documentos"].append(
                {
                    "id": "DOC-009",
                    "categoria": "seguimiento",
                    "pregunta": "¿Cómo sigo mi reclamo por la web?",
                    "respuesta": "Con el código del reporte en el Centro de Ayuda.",
                }
            )

        self.catalogo_en_temporal(cambiar_y_agregar)
        proceso = self.cargar()

        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["documentos"], str(TOTAL_DOCUMENTOS + 1))
        self.assertEqual(campos["filas_nuevas"], "1")
        self.assertEqual(campos["filas_actualizadas"], "1")
        self.assertEqual(campos["estado"], "mixto")
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS + 1)
        self.assertEqual(
            partes(proceso.stdout.splitlines()[1])["estado"], "completo"
        )

    def test_la_carga_restaura_una_fila_borrada(self) -> None:
        """La reparación documentada ("volver a cargar") no es un no-op."""

        self.catalogo_en_temporal()
        self.cargar()
        self.pg.consulta(f"delete from {TABLA} where documento_id = 'DOC-003';")
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS - 1)

        proceso = self.cargar()

        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["filas_nuevas"], "1")
        self.assertEqual(campos["estado"], "nuevo")
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS)
        self.assertEqual(
            partes(proceso.stdout.splitlines()[1])["estado"], "completo"
        )

    def _insertar_sobrante(self, documento_id: str) -> None:
        self.pg.consulta(
            f"insert into {TABLA} (documento_id, base_id, categoria, pregunta, "
            f"respuesta) values ('{documento_id}', 'COPILOTO', 'seguimiento', "
            f"'pregunta de prueba', 'respuesta de prueba');"
        )

    def test_una_fila_sobrante_no_certifica_la_carga(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()
        huella_antes = self.huella()
        self._insertar_sobrante("DOC-009")

        proceso = correr([], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertEqual(partes(proceso.stdout.splitlines()[-1])["estado"], "divergente")
        self.assertIn("DOC-009", proceso.stderr)
        self.assertIn("sobran", proceso.stderr)
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS + 1)
        self.assertEqual(self.huella(), huella_antes)

    def test_un_documento_retirado_del_archivo_es_divergente(self) -> None:
        def retirar(crudo: dict) -> None:
            crudo["documentos"] = [
                documento
                for documento in crudo["documentos"]
                if documento["id"] != "DOC-008"
            ]

        self.catalogo_en_temporal()
        self.cargar()
        huella_antes = self.huella()
        self.catalogo_en_temporal(retirar)

        proceso = correr([], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertEqual(partes(proceso.stdout.splitlines()[-1])["estado"], "divergente")
        self.assertIn("DOC-008", proceso.stderr)
        self.assertIn("sobran", proceso.stderr)
        # La huella certifica contenido: no se actualiza con la tabla divergente.
        self.assertEqual(self.huella(), huella_antes)
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS)
        verificacion = correr(["--verificar"], self.directorio, self.pg.dsn(USUARIO))
        self.assertEqual(verificacion.returncode, 1, verificacion.stdout)
        self.assertIn("estado=fallo", verificacion.stdout)

    def test_reparar_converge_y_elimina_lo_que_el_archivo_no_tiene(self) -> None:
        def retirar(crudo: dict) -> None:
            crudo["documentos"] = [
                documento
                for documento in crudo["documentos"]
                if documento["id"] != "DOC-008"
            ]

        self.catalogo_en_temporal()
        self.cargar()
        self._insertar_sobrante("DOC-009")
        self.catalogo_en_temporal(retirar)

        proceso = self.cargar(["--reparar"])

        campos = partes(proceso.stdout.splitlines()[0])
        self.assertEqual(campos["filas_nuevas"], "0")
        self.assertEqual(campos["filas_actualizadas"], "0")
        self.assertEqual(campos["filas_eliminadas"], "2")
        self.assertEqual(campos["estado"], "reparado")
        self.assertEqual(
            partes(proceso.stdout.splitlines()[1])["estado"], "completo"
        )
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS - 1)
        ids = self.pg.filas(f"select documento_id from {TABLA} order by documento_id")
        self.assertNotIn("DOC-008", ids)
        self.assertNotIn("DOC-009", ids)
        verificacion = correr(["--verificar"], self.directorio, self.pg.dsn(USUARIO))
        self.assertEqual(verificacion.returncode, 0, verificacion.stdout)

    def test_reparar_no_deja_la_tabla_a_medias_si_falla(self) -> None:
        def retirar(crudo: dict) -> None:
            crudo["documentos"] = [
                documento
                for documento in crudo["documentos"]
                if documento["id"] != "DOC-008"
            ]

        self.catalogo_en_temporal()
        self.cargar()
        huella_antes = self.huella()
        self._insertar_sobrante("DOC-009")
        self.pg.consulta(
            "create or replace function public.prueba_falla_borrado() "
            "returns trigger language plpgsql as $$ begin "
            "raise exception 'borrado bloqueado por la prueba'; end $$;"
            f"create trigger prueba_falla_borrado before delete on {TABLA} "
            "for each row execute function public.prueba_falla_borrado();"
        )
        self.addCleanup(
            self.pg.consulta,
            f"drop trigger if exists prueba_falla_borrado on {TABLA};"
            "drop function if exists public.prueba_falla_borrado();",
        )
        self.catalogo_en_temporal(retirar)

        proceso = correr(["--reparar"], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertTrue(
            proceso.stderr.startswith(f"error{SEPARADOR}{ARCHIVO}{SEPARADOR}"),
            proceso.stderr,
        )
        # Nada se escribió: ni el borrado ni las altas de la misma transacción.
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS + 1)
        self.assertEqual(self.huella(), huella_antes)
        self.assertEqual(
            self.pg.escalar(
                f"select count(*) from {TABLA} where documento_id = 'DOC-008'"
            ),
            "1",
        )

    def test_un_id_duplicado_no_escribe_nada(self) -> None:
        def duplicar(crudo: dict) -> None:
            crudo["documentos"].append(dict(crudo["documentos"][0]))

        self.catalogo_en_temporal(duplicar)
        proceso = correr([], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertTrue(
            proceso.stderr.startswith(f"error{SEPARADOR}{ARCHIVO}{SEPARADOR}"),
            proceso.stderr,
        )
        self.assertIn("únic", proceso.stderr)
        self.assertEqual(self.documentos(), 0)
        self.assertEqual(self.pg.cuenta(TABLA_BASE), 0)

    def test_un_documento_requerido_ausente_no_escribe_nada(self) -> None:
        def quitar(crudo: dict) -> None:
            crudo["documentos"] = [
                documento
                for documento in crudo["documentos"]
                if documento["id"] != DOCUMENTO_REQUERIDO
            ]

        self.catalogo_en_temporal(quitar)
        proceso = correr([], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertTrue(
            proceso.stderr.startswith(f"error{SEPARADOR}{ARCHIVO}{SEPARADOR}"),
            proceso.stderr,
        )
        self.assertEqual(self.documentos(), 0)
        self.assertEqual(self.pg.cuenta(TABLA_BASE), 0)

    def test_una_fila_malformada_no_deja_carga_parcial(self) -> None:
        def romper(crudo: dict) -> None:
            crudo["documentos"][2].pop("respuesta")

        self.catalogo_en_temporal(romper)
        proceso = correr([], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertTrue(
            proceso.stderr.startswith(f"error{SEPARADOR}{ARCHIVO}{SEPARADOR}"),
            proceso.stderr,
        )
        # Ninguna de las siete filas válidas quedó escrita.
        self.assertEqual(self.documentos(), 0)
        self.assertEqual(self.pg.cuenta(TABLA_BASE), 0)

    def test_un_rechazo_tras_una_carga_valida_deja_la_tabla_igual(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()
        huella_antes = self.huella()
        respuesta_antes = self.pg.escalar(
            f"select respuesta from {TABLA} where documento_id = 'DOC-002'"
        )

        def duplicar(crudo: dict) -> None:
            crudo["documentos"][0]["respuesta"] = "Cambio que no debe escribirse."
            crudo["documentos"].append(dict(crudo["documentos"][1]))

        self.catalogo_en_temporal(duplicar)
        proceso = correr([], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertEqual(self.documentos(), TOTAL_DOCUMENTOS)
        self.assertEqual(self.huella(), huella_antes)
        self.assertEqual(
            self.pg.escalar(f"select respuesta from {TABLA} where documento_id = 'DOC-002'"),
            respuesta_antes,
        )


class PruebaVerificacion(BaseDocumentos):
    """``--verificar`` solo lee y detecta una carga parcial o ausente."""

    def test_verificar_conforma_tras_la_carga(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()

        proceso = correr(["--verificar"], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        lineas = proceso.stdout.splitlines()
        self.assertEqual(
            lineas[:3],
            [
                f"verificar{SEPARADOR}documentos{SEPARADOR}archivo={TOTAL_DOCUMENTOS}"
                f"{SEPARADOR}db={TOTAL_DOCUMENTOS}"
                f"{SEPARADOR}esperado={TOTAL_DOCUMENTOS}{SEPARADOR}estado=ok",
                f"verificar{SEPARADOR}requeridos{SEPARADOR}archivo=5{SEPARADOR}db=5"
                f"{SEPARADOR}esperado=5{SEPARADOR}estado=ok",
                f"verificar{SEPARADOR}contenido{SEPARADOR}archivo={TOTAL_DOCUMENTOS}"
                f"{SEPARADOR}db={TOTAL_DOCUMENTOS}"
                f"{SEPARADOR}esperado={TOTAL_DOCUMENTOS}{SEPARADOR}estado=ok",
            ],
        )
        # La huella canónica del archivo coincide con la guardada en la tabla.
        self.assertRegex(
            lineas[3],
            rf"^verificar \| huella \| archivo=[0-9a-f]{{64}} \| "
            rf"db=[0-9a-f]{{64}} \| estado=ok$",
        )
        self.assertEqual(lineas[3].split(SEPARADOR)[2].removeprefix("archivo="),
                         lineas[3].split(SEPARADOR)[3].removeprefix("db="))
        self.assertEqual(
            lineas[4], f"verificar{SEPARADOR}controles=4{SEPARADOR}estado=ok"
        )

    def test_verificar_detecta_una_carga_parcial(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()
        self.pg.consulta(f"delete from {TABLA} where documento_id = 'DOC-003';")

        proceso = correr(["--verificar"], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertIn("estado=fallo", proceso.stdout)
        self.assertIn(
            f"verificar{SEPARADOR}documentos{SEPARADOR}archivo={TOTAL_DOCUMENTOS}"
            f"{SEPARADOR}db={TOTAL_DOCUMENTOS - 1}",
            proceso.stdout,
        )

    def test_verificar_sin_catalogo_cargado_falla(self) -> None:
        self.catalogo_en_temporal()

        proceso = correr(["--verificar"], self.directorio, self.pg.dsn(USUARIO))

        self.assertEqual(proceso.returncode, 1, proceso.stdout)
        self.assertIn("estado=fallo", proceso.stdout)


class PruebaLector(BaseDocumentos):
    """El lector rewireado devuelve lo que devolvía el archivo, y nada más."""

    def _cargado(self):
        self.catalogo_en_temporal()
        self.cargar()
        return documentos.cargar_base_conocimiento_archivo(CATALOGO)

    def test_desde_la_tabla_devuelve_lo_mismo_que_el_archivo(self) -> None:
        desde_archivo = self._cargado()

        desde_tabla = documentos.cargar_base_conocimiento(conexion=self.conectar())

        self.assertEqual(desde_tabla.origen, "almacen")
        self.assertEqual(desde_archivo.origen, "archivo")
        self.assertEqual(desde_tabla.nombre, desde_archivo.nombre)
        self.assertEqual(desde_tabla.version, desde_archivo.version)
        self.assertEqual(desde_tabla.tipo, desde_archivo.tipo)
        self.assertEqual(desde_tabla.descripcion, desde_archivo.descripcion)
        self.assertEqual(tuple(desde_tabla.documentos), tuple(desde_archivo.documentos))
        self.assertEqual(
            [documento.como_dict() for documento in desde_tabla.documentos.values()],
            [documento.como_dict() for documento in desde_archivo.documentos.values()],
        )
        # La cita documental de las mismas preguntas es la misma por los dos caminos.
        for pregunta in (
            "¿Cómo consultar mi equipaje?",
            "¿Qué hago si mi maleta no aparece?",
            "¿Qué significa una alerta?",
            "¿Dónde compro un pasaje?",
        ):
            cita_tabla = documentos.recuperar(desde_tabla, pregunta)
            cita_archivo = documentos.recuperar(desde_archivo, pregunta)
            self.assertEqual(
                None if cita_tabla is None else cita_tabla.documento.documento_id,
                None if cita_archivo is None else cita_archivo.documento.documento_id,
                pregunta,
            )
            if cita_tabla is not None and cita_archivo is not None:
                self.assertAlmostEqual(cita_tabla.similitud, cita_archivo.similitud, places=12)
                self.assertEqual(cita_tabla.fuente(), cita_archivo.fuente())

    def test_sin_argumentos_prefiere_el_almacen(self) -> None:
        """La forma sin argumentos lee la tabla cuando hay DSN, no el archivo."""

        self.catalogo_en_temporal()
        self.cargar()
        self.pg.consulta(
            f"update {TABLA} set respuesta = 'Texto que solo está en la tabla' "
            "where documento_id = 'DOC-002';"
        )

        with mock.patch.dict(os.environ, {"DATABASE_URL": self.pg.dsn(USUARIO)}):
            base = documentos.cargar_base_conocimiento()

        self.assertEqual(base.origen, "almacen")
        self.assertEqual(
            base.documentos["DOC-002"].respuesta,
            "Texto que solo está en la tabla",
        )
        self.assertEqual(len(base.documentos), TOTAL_DOCUMENTOS)

    def test_sin_argumentos_y_sin_dsn_usa_el_archivo_por_omision(self) -> None:
        """Sin `DATABASE_URL` la forma sin argumentos lee el archivo versionado."""

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            base = documentos.cargar_base_conocimiento()

        self.assertEqual(base.origen, "archivo")
        self.assertEqual(len(base.documentos), TOTAL_DOCUMENTOS)
        self.assertEqual(
            documentos.cargar_base_conocimiento_archivo(CATALOGO).documentos["DOC-001"],
            base.documentos["DOC-001"],
        )

    def test_con_la_tabla_vacia_falla_cerrado_sin_caer_al_archivo(self) -> None:
        self.catalogo_en_temporal()

        with self.assertRaises(documentos.ErrorBaseConocimiento) as contexto:
            documentos.cargar_base_conocimiento(conexion=self.conectar())

        self.assertIn(TABLA, str(contexto.exception))

    def test_el_lector_no_acepta_una_ruta(self) -> None:
        """La firma no admite ruta: forzar el archivo es una función aparte."""

        with self.assertRaises(TypeError):
            documentos.cargar_base_conocimiento(CATALOGO)  # type: ignore[call-arg]


class PruebaAlmacen(BaseDocumentos):
    """RLS y ACL de las dos tablas nuevas, con el rol del API."""

    def test_api_app_ejecuta_la_funcion_y_no_lee_las_tablas(self) -> None:
        self.catalogo_en_temporal()
        self.cargar()

        with self.conectar(LOGIN) as conexion, conexion.cursor() as cursor:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(f"select documento_id from {TABLA}")
            conexion.rollback()
            cursor.execute("select public.documentos_conocimiento()::text")
            crudo = json.loads(cursor.fetchone()[0])

        self.assertEqual(crudo["version"], "1.1")
        self.assertEqual(crudo["tipo"], "DEMOSTRATIVA")
        self.assertEqual(len(crudo["documentos"]), TOTAL_DOCUMENTOS)
        self.assertEqual(
            [documento["id"] for documento in crudo["documentos"]],
            [f"DOC-00{n}" for n in range(1, TOTAL_DOCUMENTOS + 1)],
        )
        primero = crudo["documentos"][0]
        # `fuente_url` es opcional y su clave **no** viaja cuando el documento no
        # la declara (DOC-001): así la forma es la del archivo, no `null`.
        self.assertEqual(
            sorted(primero),
            [
                "alias",
                "categoria",
                "id",
                "pregunta",
                "preguntas_alternativas",
                "respuesta",
            ],
        )
        con_url = next(
            documento for documento in crudo["documentos"] if documento["id"] == "DOC-003"
        )
        self.assertTrue(con_url["fuente_url"].startswith("https://"))
        self.assertNotIn("fuente_url", primero)

    def test_los_roles_de_aplicacion_no_tienen_privilegios(self) -> None:
        for rol in ("anon", "authenticated"):
            for privilegio in ("select", "insert", "update", "delete"):
                with self.subTest(rol=rol, privilegio=privilegio):
                    self.assertEqual(
                        self.pg.escalar(
                            f"select has_table_privilege('{rol}', '{TABLA}', "
                            f"'{privilegio}')"
                        ),
                        "f",
                    )
            self.assertEqual(
                self.pg.escalar(
                    f"select has_function_privilege('{rol}', "
                    "'public.documentos_conocimiento()', 'execute')"
                ),
                "f",
            )

    def test_rls_activa_y_sin_politicas_en_las_dos_tablas(self) -> None:
        for tabla in (TABLA, TABLA_BASE):
            with self.subTest(tabla=tabla):
                self.assertEqual(
                    self.pg.escalar(
                        "select relrowsecurity from pg_class "
                        f"where oid = '{tabla}'::regclass"
                    ),
                    "t",
                )
                self.assertEqual(
                    self.pg.escalar(
                        "select count(*) from pg_policies "
                        f"where schemaname = 'public' and tablename = "
                        f"'{tabla.split('.', 1)[1]}'"
                    ),
                    "0",
                )

    def test_service_role_puede_cargar_y_reparar(self) -> None:
        for privilegio in ("select", "insert", "update", "delete"):
            with self.subTest(privilegio=privilegio):
                self.assertEqual(
                    self.pg.escalar(
                        f"select has_table_privilege('service_role', '{TABLA}', "
                        f"'{privilegio}')"
                    ),
                    "t",
                )

    def test_el_api_no_puede_borrar_ni_ejecutar_con_delete(self) -> None:
        for rol in ("api_app", "anon", "authenticated"):
            with self.subTest(rol=rol):
                self.assertEqual(
                    self.pg.escalar(
                        f"select has_table_privilege('{rol}', '{TABLA}', 'delete')"
                    ),
                    "f",
                )

    def test_el_cargador_no_necesita_ejecutar_el_lector(self) -> None:
        """El rol confiable escribe tablas y no ejecuta la función del API."""

        self.assertEqual(
            self.pg.escalar(
                "select has_function_privilege('service_role', "
                "'public.documentos_conocimiento()', 'execute')"
            ),
            "f",
        )
        self.assertEqual(
            self.pg.escalar(
                "select has_function_privilege('api_app', "
                "'public.documentos_conocimiento()', 'execute')"
            ),
            "t",
        )


if __name__ == "__main__":
    unittest.main()
