#!/usr/bin/env python3
"""Carga única de la base documental en ``app.state`` (T5 · S1 · §6.2).

Fija el arranque perezoso del catálogo en el router del Copiloto:

- **Una sola carga** aunque la primera vez la pidan varias peticiones a la vez:
  el cerrojo de doble comprobación de ``_base_documental`` evita que cada
  concurrente abra su propia conexión al almacén (medido: sin cerrojo, cuatro
  primeras llamadas simultáneas abrían cuatro conexiones).
- **Sin argumentos**: la fuente la decide el lector
  (``app.servicios.documentos.cargar_base_conocimiento()``), no el router.
- **Inyección respetada**: si ``app.state`` ya trae una base, no se carga otra.

No necesita base ni Docker: el cargador se sustituye por un doble que cuenta
llamadas y tarda a propósito, que es lo que hace visible la carrera.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto -v
"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.routers import copiloto as router_copiloto  # noqa: E402


class AplicacionFalsa:
    """Lo único que ``_base_documental`` necesita de la app: ``state``."""

    def __init__(self) -> None:
        self.state = SimpleNamespace()


class PruebaCargaUnica(unittest.TestCase):
    def test_varias_primeras_peticiones_comparten_una_sola_carga(self) -> None:
        app = AplicacionFalsa()
        llamadas: list[int] = []
        cerrojo = threading.Lock()

        def cargador_lento() -> object:
            with cerrojo:
                llamadas.append(1)
            time.sleep(0.05)
            return object()

        with mock.patch.object(
            router_copiloto, "cargar_base_conocimiento", cargador_lento
        ):
            resultados: list[object] = []

            def pedir() -> None:
                resultados.append(router_copiloto._base_documental(app))

            hilos = [threading.Thread(target=pedir) for _ in range(4)]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join(timeout=10)

        self.assertEqual(len(llamadas), 1, "cuatro primeras peticiones, una carga")
        self.assertEqual(len(resultados), 4)
        self.assertIs(resultados[0], resultados[1])
        self.assertIs(resultados[0], app.state.base_conocimiento)

    def test_una_base_inyectada_no_se_reemplaza(self) -> None:
        app = AplicacionFalsa()
        inyectada = object()
        app.state.base_conocimiento = inyectada

        with mock.patch.object(
            router_copiloto,
            "cargar_base_conocimiento",
            side_effect=AssertionError("no debe cargarse"),
        ):
            self.assertIs(router_copiloto._base_documental(app), inyectada)

    def test_el_router_no_pasa_ruta_al_lector(self) -> None:
        """La firma del lector no admite ruta: el router llama sin argumentos."""

        app = AplicacionFalsa()
        recibido: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def cargador(*args: object, **kwargs: object) -> object:
            recibido.append((args, kwargs))
            return object()

        with mock.patch.object(router_copiloto, "cargar_base_conocimiento", cargador):
            router_copiloto._base_documental(app)

        self.assertEqual(recibido, [((), {})])


if __name__ == "__main__":
    unittest.main()
