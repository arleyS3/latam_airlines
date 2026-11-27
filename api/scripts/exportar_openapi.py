#!/usr/bin/env python3
"""Exporta el OpenAPI publicado y genera los tipos TypeScript (T15 · S2·S3).

Una sola orden reproducible, sin red para el API y sin credenciales:

1. captura el documento **real** que publica ``crear_app()`` en
   ``GET /api/v1/openapi.json`` y lo escribe canónico —claves ordenadas,
   UTF-8 sin BOM, sangría de dos espacios, salto final— en
   ``api/pruebas/contrato/snapshot_openapi.json``;
2. genera ``web/src/api/tipos.gen.ts`` desde ese snapshot con la versión de
   ``openapi-typescript`` **fijada exacta** en ``web/package.json`` y
   ``node_modules`` local del proyecto (nunca ``npx``: la salida debe ser la
   misma en cualquier máquina).

``AGENT.md`` §4.4 y §9: el OpenAPI es la fuente de verdad y los tipos del
frontend se generan; si un PR cambia un campo sin regenerarlos, la revisión lo
rechaza. Las pruebas ``test_openapi_snapshot.py`` y ``test_tipos_generados.py``
comprueban que el snapshot y el archivo generado son exactamente esto.

Uso::

    api/.venv/bin/python api/scripts/exportar_openapi.py               # snapshot + tipos
    api/.venv/bin/python api/scripts/exportar_openapi.py --solo-snapshot
    api/.venv/bin/python api/scripts/exportar_openapi.py --solo-tipos \\
        --entrada api/pruebas/contrato/snapshot_openapi.json --salida-tipos /tmp/tipos.gen.ts

``--solo-tipos`` no importa la aplicación: solo necesita ``node`` y el
``node_modules`` local, así que también sirve para verificar la generación en
un directorio temporal.

Códigos de salida: ``0`` correcto; ``2`` falta el entorno (``node`` o
``web/node_modules``); ``1`` error de contrato o de escritura.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

#: ``api/`` (``api/scripts/exportar_openapi.py`` → ``scripts`` → ``api``).
RAIZ_API = Path(__file__).resolve().parents[1]
RAIZ_REPO = RAIZ_API.parent
RAIZ_WEB = RAIZ_REPO / "web"

RUTA_SNAPSHOT = RAIZ_API / "pruebas" / "contrato" / "snapshot_openapi.json"
RUTA_PAQUETE = RAIZ_WEB / "package.json"
RUTA_TIPOS = RAIZ_WEB / "src" / "api" / "tipos.gen.ts"

DEPENDENCIA = "openapi-typescript"
#: Relativa a ``web/``: el CLI del paquete instalado, no una descarga al vuelo.
CLI_RELATIVA = Path("node_modules") / DEPENDENCIA / "bin" / "cli.js"
INSTALADO_RELATIVA = Path("node_modules") / DEPENDENCIA / "package.json"

#: Ruta publicada del documento (§4.4).
RUTA_OPENAPI = "/api/v1/openapi.json"


class EntornoIncompleto(RuntimeError):
    """Falta una pieza del entorno local (``node`` o ``node_modules``)."""


def canonico(documento: dict[str, Any]) -> bytes:
    """Forma canónica del snapshot: ordenada, UTF-8, sin BOM y sin reloj."""

    texto = json.dumps(documento, ensure_ascii=False, indent=2, sort_keys=True)
    return (texto + "\n").encode("utf-8")


def documento_publicado() -> dict[str, Any]:
    """Documento que publica ``crear_app()``, sin red, sin base y sin credenciales."""

    if str(RAIZ_API) not in sys.path:
        sys.path.insert(0, str(RAIZ_API))

    from fastapi.testclient import TestClient  # importación perezosa: solo aquí

    from app.main import crear_app

    respuesta = TestClient(crear_app()).get(RUTA_OPENAPI)
    if respuesta.status_code != 200:
        raise RuntimeError(
            f"el servicio no publica {RUTA_OPENAPI}: {respuesta.status_code}"
        )
    return respuesta.json()


def escribir_snapshot(destino: Path, documento: dict[str, Any] | None = None) -> Path:
    """Escribe el snapshot canónico del documento publicado."""

    documento = documento_publicado() if documento is None else documento
    if not documento.get("paths"):
        raise RuntimeError("el documento publicado no declara rutas")
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(canonico(documento))
    return destino


def version_fijada(paquete: Path = RUTA_PAQUETE) -> str:
    """Versión exacta que ``web/package.json`` exige para el generador."""

    datos = json.loads(paquete.read_text(encoding="utf-8"))
    fijada = str(datos.get("devDependencies", {}).get(DEPENDENCIA, ""))
    if not fijada:
        raise RuntimeError(
            f"{paquete} no declara {DEPENDENCIA} en devDependencies"
        )
    if not fijada[0].isdigit() or any(parte in fijada for parte in "^~*<>"):
        raise RuntimeError(
            f"{DEPENDENCIA} debe estar fijado exacto en {paquete}: {fijada!r} "
            "cambiaría la salida generada entre máquinas"
        )
    return fijada


def version_instalada(web: Path = RAIZ_WEB) -> str:
    """Versión del generador que hay realmente en ``web/node_modules``."""

    instalado = json.loads((web / INSTALADO_RELATIVA).read_text(encoding="utf-8"))
    return str(instalado["version"])


def verificar_entorno(web: Path = RAIZ_WEB) -> str:
    """Comprueba ``node`` y el ``node_modules`` local; devuelve la versión usada."""

    if shutil.which("node") is None:
        raise EntornoIncompleto(
            "no hay `node` en PATH; instala Node.js para generar los tipos"
        )
    if not (web / CLI_RELATIVA).is_file():
        raise EntornoIncompleto(
            f"falta {web / CLI_RELATIVA}; instala la dependencia fijada con:\n"
            f"    npm --prefix {web} install --no-package-lock"
        )
    return version_instalada(web)


def generar_tipos(entrada: Path, salida: Path, web: Path = RAIZ_WEB) -> Path:
    """Genera los tipos desde ``entrada`` con el CLI local y la versión fijada."""

    if not entrada.is_file():
        raise RuntimeError(
            f"falta el snapshot {entrada}; ejecuta antes --solo-snapshot"
        )

    instalada = verificar_entorno(web)
    fijada = version_fijada(web / "package.json")
    if instalada != fijada:
        raise EntornoIncompleto(
            f"{DEPENDENCIA} instalado ({instalada}) no es el fijado ({fijada}); "
            f"reinstálalo con: npm --prefix {web} install --no-package-lock"
        )

    salida.parent.mkdir(parents=True, exist_ok=True)
    resultado = subprocess.run(
        ["node", str(web / CLI_RELATIVA), str(entrada), "--output", str(salida)],
        capture_output=True,
        text=True,
        check=False,
    )
    if resultado.returncode != 0 or not salida.is_file():
        raise RuntimeError(
            f"{DEPENDENCIA} falló (código {resultado.returncode}):\n"
            f"{resultado.stdout}{resultado.stderr}"
        )
    return salida


def _argumentos(argv: list[str] | None) -> argparse.Namespace:
    analizador = argparse.ArgumentParser(
        description=(
            "Captura el OpenAPI publicado y genera los tipos TypeScript del "
            "contrato único (T15)."
        )
    )
    grupo = analizador.add_mutually_exclusive_group()
    grupo.add_argument(
        "--solo-snapshot",
        action="store_true",
        help="solo escribe el snapshot; no genera tipos",
    )
    grupo.add_argument(
        "--solo-tipos",
        action="store_true",
        help="solo genera tipos desde un snapshot ya escrito (no importa la app)",
    )
    analizador.add_argument(
        "--salida-snapshot",
        type=Path,
        default=RUTA_SNAPSHOT,
        help=f"snapshot de salida (por omisión {RUTA_SNAPSHOT})",
    )
    analizador.add_argument(
        "--entrada",
        type=Path,
        default=RUTA_SNAPSHOT,
        help=f"snapshot de entrada para los tipos (por omisión {RUTA_SNAPSHOT})",
    )
    analizador.add_argument(
        "--salida-tipos",
        type=Path,
        default=RUTA_TIPOS,
        help=f"archivo generado (por omisión {RUTA_TIPOS})",
    )
    analizador.add_argument(
        "--web",
        type=Path,
        default=RAIZ_WEB,
        help=f"raíz del proyecto web con node_modules (por omisión {RAIZ_WEB})",
    )
    return analizador.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    opciones = _argumentos(argv)
    try:
        if not opciones.solo_tipos:
            ruta = escribir_snapshot(opciones.salida_snapshot)
            print(f"snapshot escrito: {ruta}")
        if not opciones.solo_snapshot:
            ruta = generar_tipos(opciones.entrada, opciones.salida_tipos, opciones.web)
            print(f"tipos generados: {ruta}")
    except EntornoIncompleto as error:
        print(f"entorno incompleto: {error}", file=sys.stderr)
        return 2
    except (RuntimeError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
