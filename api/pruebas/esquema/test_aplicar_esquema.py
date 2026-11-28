#!/usr/bin/env python3
"""Pruebas de comportamiento del instalador del esquema (T1 · S1).

Cubren la regla de ``S1``: ``api/datos/aplicar_esquema.sh`` aplica las 18
migraciones de ``api/migraciones/`` en el orden documentado y ese plan cierra
con ``018_verdad_simulacion.sql``, porque ``018`` reemplaza la función de
generación de ``015`` para que escriba la verdad de cada equipaje en
``interno.verdad_simulacion``. Sin ``018`` en el plan, un despliegue limpio con
ese script aplica 17 de las 18 migraciones y la verdad del simulador no se
escribe.

Sin base (solo ``bash``):

- ``--seco`` imprime el plan completo, del paso 1 al 18, sin credenciales;
- ``--ayuda`` documenta las 18 migraciones y deja dicho que
  ``019_riesgo_simulacion.sql`` no forma parte de la cadena.

Con base (Postgres 17 desechable en Docker, ``--network none``, con ``pg_cron``
real, la misma imagen local que usa ``api/pruebas/cron_db``):

- el instalador real aplica la cadena entera dentro del contenedor y termina en
  ``018``; el único stderr son los ``NOTICE`` de ``017``, nunca un error ni el
  DSN;
- la consulta de verificación que imprime ``--seco``, **ejecutada** sobre esa
  base, distingue la ``018`` aplicada (el generador vivo menciona la tabla) de
  la sola presencia de ``interno.verdad_simulacion``, que existe desde ``001``;
- reaplicar ``018`` rellena la verdad faltante de una maleta ``GENERADOR`` con
  ``fuente = 'RECONSTRUCCION'`` y no pisa la verdad que ya existía.

La escritura **viva** de la verdad al generar (el bloque 6e que instala ``018``)
se cubre con el escenario sembrado de ``api/pruebas/generador_db``; aquí no se
siembra el escenario completo.

Ejecución (sin dependencias externas; sin Docker, las pruebas de base se omiten
con motivo explícito)::

    python3 -m unittest discover -s api/pruebas/esquema -p "test_aplicar_esquema.py" -v
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
INSTALADOR = RAIZ / "api" / "datos" / "aplicar_esquema.sh"
MIGRACIONES = RAIZ / "api" / "migraciones"

# Orden de dependencia documentado en el propio script: 010 antes que 008
# (la agenda de 008 llama a la función de 010) y 018 al final, porque reemplaza
# la función de generación de 015 y escribe en `interno.verdad_simulacion`.
SECUENCIA_ESPERADA = [
    "001_esquema",
    "002_rls",
    "003_alerta",
    "004_simulacion",
    "005_puntaje_riesgo",
    "006_consultas",
    "007_publicacion_riesgo",
    "009_consulta_fuente_opcional",
    "010_generador",
    "008_cron",
    "011_decision_alerta",
    "012_metricas_modelo",
    "013_perfil_vuelo",
    "014_operador_asignacion",
    "015_detector_alertas",
    "016_nombre_zona",
    "017_documento_conocimiento",
    "018_verdad_simulacion",
]

# Una línea del plan de `--seco`: número de paso y archivo.
LINEA_PLAN = re.compile(r"^\s+(\d+)\.\s+api/migraciones/([a-z0-9_]+)\.sql$")
# Una línea del plan que se aplica: `[3/18] api/migraciones/003_alerta.sql`.
LINEA_PASO = re.compile(r"^\[(\d+)/(\d+)\] api/migraciones/([a-z0-9_]+)\.sql$")
# El alias de cada columna de la consulta de verificación, al final de su línea.
ETIQUETA = re.compile(r"\bas\s+([a-z_]+)\s*[,;]\s*$")

#: Imagen local con pg_cron real (la misma de `api/pruebas/cron_db`). Trae los
#: roles del proyecto Supabase (`anon`, `authenticated`, `service_role`), que
#: `002_rls.sql` y `017`/`018` necesitan.
IMAGEN = "public.ecr.aws/supabase/postgres:17.11.0.006"
#: `cron.database_name` de la imagen: `008_cron.sql` solo se agenda aquí.
BASE = "postgres"
USUARIO = "postgres"
#: DSN del propio contenedor (trust, loopback): no es un secreto, no sale de él.
DSN_CONFIABLE = f"postgresql://{USUARIO}@127.0.0.1:5432/{BASE}"

#: Función de generación sin la verdad, en una transacción que se revierte: el
#: control negativo de que la verificación mira la función y no la tabla.
GENERADOR_SIN_VERDAD = """
create or replace function public.avanzar_simulacion_generador(
    p_pasos integer default 1,
    p_clave_idempotencia text default null,
    p_origen text default 'MANUAL',
    p_alcance text default null,
    p_hasta_utc timestamptz default null,
    p_ahora_utc timestamptz default null
) returns jsonb language sql as $$ select '{}'::jsonb $$;
"""

#: Dos maletas `GENERADOR` como las deja `010`/`015` antes de `018`: una sin
#: verdad y otra con la verdad que el generador escribió en vivo. Los
#: identificadores cumplen la forma de `010_generador.sql` (VUE-9 + franja,
#: BAG-9 + franja + ordinal).
SEMILLA_DE_RELLENO = """
begin;
insert into public.vuelo (
    vuelo_id, fecha_operacion, origen, destino,
    salida_programada_utc, salida_real_utc,
    llegada_programada_utc, llegada_real_utc,
    retraso_salida_min, retraso_llegada_min, cantidad_equipajes, origen_generacion)
values ('VUE-92607011915', '2026-07-01', 'SCL', 'LIM',
        '2026-07-01T19:15:00Z', '2026-07-01T19:20:00Z',
        '2026-07-01T22:55:00Z', '2026-07-01T23:00:00Z', 5, 5, 2, 'GENERADOR');

insert into public.equipaje (
    equipaje_id, vuelo_id, fecha_checkin_utc, anticipacion_checkin_min, peso_kg,
    tipo_equipaje, origen_generacion)
values ('BAG-9260701191501', 'VUE-92607011915', '2026-07-01T17:30:00Z', 105, 12.5, 'Regular', 'GENERADOR'),
       ('BAG-9260701191502', 'VUE-92607011915', '2026-07-01T17:31:00Z', 104, 13.5, 'Regular', 'GENERADOR');

insert into interno.verdad_simulacion (equipaje_id, verdad)
values ('BAG-9260701191502', '{"fuente": "GENERADOR", "marca": "previa"}'::jsonb);
commit;
"""

MALETA_SIN_VERDAD = "BAG-9260701191501"
MALETA_CON_VERDAD = "BAG-9260701191502"


def entorno_minimo() -> dict[str, str]:
    """Entorno sin credenciales: ninguna cadena de conexión llega al script."""
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
    }


def correr(instalador: Path = INSTALADOR, *argumentos: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(instalador), *argumentos],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        cwd=RAIZ,
        env=entorno_minimo(),
    )


def pasos_del_plan(salida: str) -> list[tuple[int, str]]:
    """Pasos `(número, archivo)` del plan que imprime `--seco`."""
    pasos: list[tuple[int, str]] = []
    for linea in salida.splitlines():
        coincidencia = LINEA_PLAN.match(linea)
        if coincidencia:
            pasos.append((int(coincidencia.group(1)), coincidencia.group(2)))
    return pasos


def consulta_de_verificacion(salida: str) -> tuple[str, list[str]]:
    """SQL de verificación que imprime `--seco` y el orden de sus etiquetas."""
    lineas = salida.splitlines()
    inicio = next(i for i, linea in enumerate(lineas) if linea.strip() == "select")
    fin = next(i for i in range(inicio, len(lineas)) if lineas[i].strip().endswith(";"))
    bloque = lineas[inicio:fin + 1]
    etiquetas = [
        coincidencia.group(1)
        for coincidencia in (ETIQUETA.search(linea) for linea in bloque)
        if coincidencia
    ]
    return "\n".join(bloque), etiquetas


def filas_etiquetadas(salida: str, etiquetas: list[str]) -> list[dict[str, str]]:
    """Filas de `psql -A -t` que tienen exactamente las columnas de la consulta."""
    return [
        dict(zip(etiquetas, linea.split("|")))
        for linea in salida.splitlines()
        if len(linea.split("|")) == len(etiquetas)
    ]


def texto_plano(salida: str) -> str:
    """Salida con los saltos de línea colapsados, para comparar frases enteras."""
    return " ".join(salida.split())


class PruebasPlanSinBase(unittest.TestCase):
    """El plan que se imprime no necesita base ni credenciales."""

    def test_seco_imprime_el_plan_completo_y_cierra_con_la_018(self):
        proceso = correr(INSTALADOR, "--seco")
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        self.assertNotIn("FALTA", proceso.stdout)

        pasos = pasos_del_plan(proceso.stdout)
        self.assertEqual(
            [numero for numero, _ in pasos],
            list(range(1, len(pasos) + 1)),
            "el plan numera los pasos de forma continua",
        )
        self.assertEqual([nombre for _, nombre in pasos], SECUENCIA_ESPERADA)

    def test_ayuda_documenta_las_18_migraciones_y_la_018_al_final(self):
        proceso = correr(INSTALADOR, "--ayuda")
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertEqual(proceso.stderr, "")
        self.assertIn("aplica las 18 migraciones del piloto", proceso.stdout)
        self.assertIn("016, 017 y 018", proceso.stdout)
        self.assertIn("verdad del simulador", proceso.stdout)
        # `019` sigue siendo un paso independiente y la ayuda lo dice, para que
        # nadie cuente 18 de los 19 archivos del directorio.
        self.assertIn(
            "`019_riesgo_simulacion.sql` no forma parte de esta cadena",
            texto_plano(proceso.stdout),
        )


def docker_disponible() -> bool:
    """Docker operativo y la imagen ya presente en el equipo (nunca se descarga)."""
    if shutil.which("docker") is None:
        return False
    return _docker("image", "inspect", IMAGEN).returncode == 0


def _docker(*argumentos: str, entrada: str | None = None, timeout: int = 300):
    return subprocess.run(
        ["docker", *argumentos],
        input=entrada,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@dataclass(frozen=True)
class Resultado:
    codigo: int
    salida: str
    error: str


class InstaladorEnDocker:
    """Postgres 17 desechable, aislado de red, con el instalador real dentro."""

    def __init__(self) -> None:
        self.nombre = f"latam-instalador-{uuid.uuid4().hex[:10]}"
        self._activo = False

    # -- ciclo de vida ---------------------------------------------------
    def iniciar(self) -> None:
        if not docker_disponible():
            raise unittest.SkipTest(
                f"sin Docker operativo o sin la imagen local {IMAGEN}: "
                "no se ejecuta el instalador completo "
                "(no se descarga ni se instala nada)"
            )
        if not INSTALADOR.is_file() or not MIGRACIONES.is_dir():
            raise RuntimeError("faltan el instalador o el directorio de migraciones")
        proceso = _docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--name",
            self.nombre,
            "--network",
            "none",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e",
            f"POSTGRES_DB={BASE}",
            "-v",
            f"{MIGRACIONES}:/migraciones:ro",
            "-v",
            f"{INSTALADOR}:/datos/aplicar_esquema.sh:ro",
            IMAGEN,
        )
        if proceso.returncode != 0:
            raise RuntimeError(
                f"no se pudo iniciar el postgres local: {proceso.stderr.strip()}"
            )
        self._activo = True
        self._esperar_listo()

    def _esperar_listo(self, limite: int = 150) -> None:
        # El entrypoint de la imagen usa un servidor temporal sin TCP: solo el
        # definitivo escucha en loopback, así que la señal de listo es una
        # consulta por TCP.
        inicio = time.monotonic()
        while time.monotonic() - inicio < limite:
            listo = _docker(
                "exec", self.nombre, "psql", "-X", "-q", "-h", "127.0.0.1",
                "-U", USUARIO, "-d", BASE, "-c", "select 1", timeout=20,
            )
            if listo.returncode == 0:
                return
            time.sleep(0.5)
        raise RuntimeError(f"el postgres local no respondió a tiempo: {self.logs()}")

    def logs(self) -> str:
        return _docker("logs", "--tail", "40", self.nombre).stderr

    def detener(self) -> None:
        if self._activo:
            _docker("stop", "--time", "2", self.nombre)
            self._activo = False

    # -- ejecución -------------------------------------------------------
    def red(self) -> str:
        return _docker(
            "inspect", "-f", "{{.HostConfig.NetworkMode}}", self.nombre
        ).stdout.strip()

    def instalar(self) -> Resultado:
        """Ejecuta el instalador real con un DSN del propio contenedor."""
        proceso = _docker(
            "exec",
            "-e",
            f"APLICAR_DSN={DSN_CONFIABLE}",
            self.nombre,
            "bash",
            "/datos/aplicar_esquema.sh",
            timeout=600,
        )
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def psql(self, sql: str | None = None, archivo: str | None = None,
             timeout: int = 300) -> Resultado:
        argumentos = [
            "exec", "-i", "-e", "PGTZ=UTC", self.nombre,
            "psql", "-X", "-q", "-A", "-t", "-F", "|",
            "-h", "127.0.0.1", "-U", USUARIO, "-d", BASE,
            "-v", "ON_ERROR_STOP=1",
        ]
        argumentos += ["-f", archivo] if archivo else ["-f", "-"]
        proceso = _docker(
            *argumentos, entrada=None if archivo else (sql or ""), timeout=timeout
        )
        return Resultado(proceso.returncode, proceso.stdout, proceso.stderr)

    def consulta(self, sql: str) -> str:
        resultado = self.psql(sql)
        if resultado.codigo != 0:
            raise RuntimeError(f"la consulta falló: {resultado.error.strip()}")
        return resultado.salida

    def escalar(self, sql: str) -> str:
        return self.consulta(sql).strip()


_PG: InstaladorEnDocker | None = None
_INSTALACION: Resultado | None = None
_ERROR_ARRANQUE: str = ""


def setUpModule() -> None:  # noqa: N802 (nombre que exige unittest)
    global _PG, _INSTALACION, _ERROR_ARRANQUE
    pg = InstaladorEnDocker()
    try:
        pg.iniciar()
        # Precondición que el instalador no hace (`APLICACION.md` §1): la
        # extensión `pg_cron` habilitada en la base que agenda.
        extension = pg.psql("create extension if not exists pg_cron;")
        if extension.codigo != 0:
            raise RuntimeError(
                f"la imagen local no pudo crear pg_cron: {extension.error.strip()}"
            )
        instalacion = pg.instalar()
        if instalacion.codigo != 0:
            raise RuntimeError(
                "el instalador no aplicó la cadena: "
                f"código {instalacion.codigo}; "
                f"stderr: {instalacion.error.strip()[:2000]}"
            )
    except unittest.SkipTest:
        raise
    except Exception as error:  # noqa: BLE001 (se reporta como fallo del módulo)
        _ERROR_ARRANQUE = str(error)
        pg.detener()
        return
    _PG, _INSTALACION = pg, instalacion
    PruebasInstaladorCompleto.pg = pg
    PruebasInstaladorCompleto.instalacion = instalacion


def tearDownModule() -> None:  # noqa: N802 (nombre que exige unittest)
    if _PG is not None:
        _PG.detener()


class PruebasInstaladorCompleto(unittest.TestCase):
    """El instalador real sobre una base desechable, y la verdad que deja."""

    pg: InstaladorEnDocker
    instalacion: Resultado

    def setUp(self) -> None:
        if _ERROR_ARRANQUE:
            self.fail(f"la base desechable no arrancó: {_ERROR_ARRANQUE}")

    def test_instalador_aplica_las_18_migraciones_en_el_orden_del_plan(self):
        resultado = self.instalacion
        self.assertEqual(resultado.codigo, 0, resultado.error)

        pasos = [
            (int(m.group(1)), m.group(2), m.group(3))
            for m in (LINEA_PASO.match(linea) for linea in resultado.salida.splitlines())
            if m
        ]
        self.assertEqual([nombre for _, _, nombre in pasos], SECUENCIA_ESPERADA)
        self.assertEqual(
            [numero for numero, _, _ in pasos], list(range(1, len(SECUENCIA_ESPERADA) + 1))
        )
        self.assertEqual({total for _, total, _ in pasos}, {"18"})
        self.assertIn("las 18 migraciones quedaron aplicadas", resultado.salida)

        # El DSN nunca sale: ni en la salida ni en el error.
        self.assertNotIn("postgresql://", resultado.salida + resultado.error)
        # El único stderr son los NOTICE de `017`; ningún error.
        self.assertEqual(
            [l for l in resultado.error.splitlines() if "NOTICE:" not in l], []
        )
        # Y la base de la prueba no alcanza ninguna red: `--network none`.
        self.assertEqual(self.pg.red(), "none")

    def test_la_verificacion_impresa_distingue_la_018_de_la_sola_tabla(self):
        sql, etiquetas = consulta_de_verificacion(correr(INSTALADOR, "--seco").stdout)
        self.assertIn("generador_escribe_verdad", etiquetas)
        self.assertIn("verdad_simulacion", etiquetas)

        # Cadena aplicada: la tabla existe desde `001` y el generador vivo es el
        # de `018`, así que la comprobación se ejecuta y sale `t`.
        aplicada = filas_etiquetadas(self.pg.psql(sql).salida, etiquetas)
        self.assertEqual(len(aplicada), 1, aplicada)
        self.assertEqual(aplicada[0]["verdad_simulacion"], "interno.verdad_simulacion")
        self.assertEqual(aplicada[0]["generador_escribe_verdad"], "t")
        self.assertEqual(aplicada[0]["alerta_asignacion"], "2")
        self.assertEqual(
            [nombre for nombre, valor in aplicada[0].items() if valor == ""], []
        )

        # Control negativo: con un generador que no menciona la tabla —en una
        # transacción que se revierte— la columna dice `f` aunque la tabla siga
        # existiendo; al revertir vuelve a `t`. La presencia de la tabla, sola,
        # no puede producir ese `t`.
        entrada = "\n".join([
            "begin;",
            GENERADOR_SIN_VERDAD,
            sql,
            "rollback;",
            sql,
        ])
        control = self.pg.psql(entrada)
        self.assertEqual(control.codigo, 0, control.error)
        self.assertEqual(
            [
                fila["generador_escribe_verdad"]
                for fila in filas_etiquetadas(control.salida, etiquetas)
            ],
            ["f", "t"],
        )

    def test_018_rellena_la_verdad_faltante_y_no_pisa_la_existente(self):
        preparacion = self.pg.psql(SEMILLA_DE_RELLENO)
        self.assertEqual(preparacion.codigo, 0, preparacion.error)

        antes = int(self.pg.escalar("select count(*) from interno.verdad_simulacion;"))
        reaplicada = self.pg.psql(archivo="/migraciones/018_verdad_simulacion.sql")
        self.assertEqual(reaplicada.codigo, 0, reaplicada.error)

        # Una sola fila nueva: el relleno de la maleta que no tenía verdad.
        self.assertEqual(
            int(self.pg.escalar("select count(*) from interno.verdad_simulacion;")),
            antes + 1,
        )
        rellenada = self.pg.escalar(
            "select verdad->>'fuente' || '|' || (verdad->>'vuelo_id') || '|' || "
            "jsonb_array_length(verdad->'ciclo')::text || '|' || "
            "(verdad->'incidencia')::text "
            f"from interno.verdad_simulacion where equipaje_id = '{MALETA_SIN_VERDAD}';"
        )
        self.assertEqual(rellenada, "RECONSTRUCCION|VUE-92607011915|0|null")

        # La verdad que el generador ya había escrito no se toca.
        intacta = self.pg.escalar(
            "select verdad->>'fuente' || '|' || (verdad->>'marca') "
            f"from interno.verdad_simulacion where equipaje_id = '{MALETA_CON_VERDAD}';"
        )
        self.assertEqual(intacta, "GENERADOR|previa")


if __name__ == "__main__":
    unittest.main(verbosity=2)
