#!/usr/bin/env python3
"""Pruebas del limitador de peticiones por principal autenticado (§8 · T10).

Cubren la fila «Límites» de ``AGENT.md`` §8 («60 req/min por usuario en
``copiloto``, 240 req/min en lectura; respuesta ``LIMITE_EXCEDIDO``») en la
capa pura que la unidad ``T10`` deja lista para que un router futuro la aplique
**después** de autenticar y **antes** de tocar el almacén:

- dos cubos separados por principal: ``copiloto`` (60) y lectura (240, un solo
  cubo compartido por todas las lecturas);
- ventana deslizante de 60 s con fronteras exactas: un evento del instante
  ``t`` deja de contar justo en ``t + 60`` y no antes;
- la decisión se calcula con el reloj **inyectado** (falso y determinista);
  ninguna prueba duerme ni depende del reloj de la máquina;
- peticiones solapadas desde varios hilos: exactamente 60 se permiten y las
  demás se rechazan, sin carreras que dejen pasar una de más;
- los rechazos no consumen cupo ni memoria: martillar con peticiones
  rechazadas no agranda el estado;
- limpieza acotada de principales inactivos, manual y automática, sin borrar
  al principal que sigue activo;
- instancias independientes: no hay un singleton mutable global;
- el principal vacío o de otro tipo y la clase desconocida fallan con
  ``ValueError`` sin crear estado; un reloj que retrocede falla sin mutar el
  estado.

El limitador no autentica, no lee la petición cruda, no registra logs y no
importa FastAPI: el principal lo entrega la guarda de la ruta. Por eso estas
pruebas no montan una app ni una base de datos.

Ejecución::

    api/.venv/bin/python -m unittest discover -s api/pruebas/limites -v

No se descarga, instala ni abre nada: solo biblioteca estándar.
"""

from __future__ import annotations

import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.seguridad.limites import (  # noqa: E402  (import tras fijar sys.path)
    COPILOTO,
    LECTURA,
    LIMITE_COPILOTO,
    LIMITE_LECTURA,
    VENTANA_SEGUNDOS,
    Decision,
    Limitador,
)

#: Sujetos simulados (UUID, sin datos personales: ``AGENT.md`` §8).
PRINCIPAL = "11111111-1111-4111-8111-111111111111"
OTRO_PRINCIPAL = "22222222-2222-4222-8222-222222222222"

#: Espera máxima de las pruebas con hilos: una prueba nunca se cuelga.
ESPERA_MAXIMA = 10.0


class RelojFalso:
    """Reloj monótono controlado por la prueba (segundos)."""

    def __init__(self, inicio: float = 1000.0) -> None:
        self.ahora = inicio

    def __call__(self) -> float:
        return self.ahora

    def avanzar(self, segundos: float) -> None:
        self.ahora += segundos

    def fijar(self, ahora: float) -> None:
        self.ahora = ahora


def consumir(
    limitador: Limitador, principal: str, clase: str, veces: int
) -> list[Decision]:
    """Pide ``veces`` permisos seguidos y devuelve todas las decisiones."""

    return [limitador.permitir(principal, clase) for _ in range(veces)]


class LimitesPorClase(unittest.TestCase):
    """Cupos separados de ``copiloto`` y lectura (60 / 240 por minuto)."""

    def setUp(self) -> None:
        self.reloj = RelojFalso()
        self.limitador = Limitador(reloj=self.reloj)

    def test_copiloto_permite_sesenta_y_rechaza_la_sesenta_y_uno(self) -> None:
        decisiones = consumir(self.limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)

        self.assertTrue(all(decision.permitido for decision in decisiones))
        self.assertEqual(
            [decision.restantes for decision in decisiones],
            list(range(LIMITE_COPILOTO - 1, -1, -1)),
        )

        rechazo = self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.assertFalse(rechazo.permitido)
        self.assertEqual(rechazo.restantes, 0)
        self.assertEqual(rechazo.reintentar_en, VENTANA_SEGUNDOS)

    def test_lectura_permite_doscientas_cuarenta_y_rechaza_la_siguiente(self) -> None:
        decisiones = consumir(self.limitador, PRINCIPAL, LECTURA, LIMITE_LECTURA)

        self.assertTrue(all(decision.permitido for decision in decisiones))
        self.assertEqual(decisiones[0].restantes, LIMITE_LECTURA - 1)
        self.assertEqual(decisiones[-1].restantes, 0)

        rechazo = self.limitador.permitir(PRINCIPAL, LECTURA)
        self.assertFalse(rechazo.permitido)
        self.assertEqual(rechazo.restantes, 0)
        self.assertEqual(rechazo.reintentar_en, VENTANA_SEGUNDOS)

    def test_los_cubos_no_se_mezclan(self) -> None:
        consumir(self.limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)
        self.assertFalse(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)

        lectura = self.limitador.permitir(PRINCIPAL, LECTURA)
        self.assertTrue(lectura.permitido)
        self.assertEqual(lectura.restantes, LIMITE_LECTURA - 1)

        consumir(self.limitador, PRINCIPAL, LECTURA, LIMITE_LECTURA - 1)
        self.assertFalse(self.limitador.permitir(PRINCIPAL, LECTURA).permitido)
        # Agotar lectura no devuelve cupo de copiloto.
        self.assertFalse(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)

    def test_principales_distintos_tienen_cupos_independientes(self) -> None:
        consumir(self.limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)
        self.assertFalse(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)

        otro = self.limitador.permitir(OTRO_PRINCIPAL, COPILOTO)
        self.assertTrue(otro.permitido)
        self.assertEqual(otro.restantes, LIMITE_COPILOTO - 1)

        lectura = self.limitador.permitir(OTRO_PRINCIPAL, LECTURA)
        self.assertTrue(lectura.permitido)
        self.assertEqual(lectura.restantes, LIMITE_LECTURA - 1)

    def test_volumen_normal_del_piloto_no_se_rechaza(self) -> None:
        """Un operador dentro del volumen de §8 nunca recibe un rechazo."""

        for _ in range(LIMITE_COPILOTO):
            self.assertTrue(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)
        for _ in range(LIMITE_LECTURA):
            self.assertTrue(self.limitador.permitir(PRINCIPAL, LECTURA).permitido)


class FronterasDeLaVentana(unittest.TestCase):
    """Ventana deslizante exacta de 60 s con reloj inyectado."""

    def setUp(self) -> None:
        self.reloj = RelojFalso(inicio=0.0)
        self.limitador = Limitador(reloj=self.reloj)

    def test_liberacion_exacta_a_los_sesenta_segundos(self) -> None:
        consumir(self.limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)

        self.reloj.fijar(VENTANA_SEGUNDOS - 0.001)
        self.assertFalse(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)

        self.reloj.fijar(VENTANA_SEGUNDOS)
        permitida = self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.assertTrue(permitida.permitido)
        # Todos los eventos del instante 0 vencen a la vez justo en t = 60.
        self.assertEqual(permitida.restantes, LIMITE_COPILOTO - 1)

    def test_la_frontera_expira_evento_por_evento(self) -> None:
        for _ in range(LIMITE_COPILOTO):
            self.assertTrue(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)
            self.reloj.avanzar(1.0)

        # Eventos en t = 0..59; el reloj quedó en t = 60 y solo vence el de t = 0.
        permitida = self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.assertTrue(permitida.permitido)
        self.assertEqual(permitida.restantes, 0)

        rechazo = self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.assertFalse(rechazo.permitido)
        # El evento más antiguo que queda es t = 1 y vence en t = 61.
        self.assertEqual(rechazo.reintentar_en, 1.0)

    def test_reintentar_en_es_el_tiempo_restante_del_evento_mas_antiguo(self) -> None:
        consumir(self.limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)

        self.reloj.avanzar(20.0)
        rechazo = self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.assertFalse(rechazo.permitido)
        self.assertEqual(rechazo.reintentar_en, VENTANA_SEGUNDOS - 20.0)

    def test_el_reloj_inyectado_es_determinista(self) -> None:
        def guion(limitador: Limitador, reloj: RelojFalso) -> list[tuple]:
            consumir(limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)
            salida = []
            for instante in (0.0, 30.0, 59.999, 60.0):
                reloj.fijar(instante)
                decision = limitador.permitir(PRINCIPAL, COPILOTO)
                salida.append(
                    (decision.permitido, decision.restantes, decision.reintentar_en)
                )
            return salida

        def ejecutar() -> list[tuple]:
            reloj = RelojFalso(inicio=0.0)
            return guion(Limitador(reloj=reloj), reloj)

        self.assertEqual(ejecutar(), ejecutar())

    def test_un_reloj_que_retrocede_falla_sin_mutar_el_estado(self) -> None:
        self.assertTrue(self.limitador.permitir(PRINCIPAL, COPILOTO).permitido)
        self.reloj.avanzar(-1.0)

        with self.assertRaises(ValueError):
            self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.assertEqual(self.limitador.eventos_en_memoria, 1)
        self.assertEqual(self.limitador.principales_activos, 1)


class PeticionesSolapadas(unittest.TestCase):
    """Concurrencia real: el cupo no se supera aunque las peticiones se pisen."""

    def test_peticiones_solapadas_no_exceden_el_cupo(self) -> None:
        reloj = RelojFalso()
        limitador = Limitador(reloj=reloj)
        total = LIMITE_COPILOTO + 1
        barrera = threading.Barrier(total)

        def peticion(_numero: int) -> Decision:
            barrera.wait(timeout=ESPERA_MAXIMA)
            return limitador.permitir(PRINCIPAL, COPILOTO)

        with ThreadPoolExecutor(max_workers=total) as ejecutor:
            decisiones = list(ejecutor.map(peticion, range(total)))

        self.assertEqual(
            sum(1 for decision in decisiones if decision.permitido), LIMITE_COPILOTO
        )
        self.assertEqual(
            sum(1 for decision in decisiones if not decision.permitido), 1
        )
        self.assertEqual(limitador.eventos_en_memoria, LIMITE_COPILOTO)
        self.assertEqual(limitador.principales_activos, 1)

    def test_rechazos_repetidos_no_consumen_memoria(self) -> None:
        reloj = RelojFalso()
        limitador = Limitador(reloj=reloj)
        consumir(limitador, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)
        reloj.avanzar(30.0)

        for _ in range(100):
            self.assertFalse(limitador.permitir(PRINCIPAL, COPILOTO).permitido)

        self.assertEqual(limitador.eventos_en_memoria, LIMITE_COPILOTO)
        self.assertEqual(limitador.principales_activos, 1)


class LimpiezaAcotada(unittest.TestCase):
    """Los principales inactivos se eliminan y la memoria vuelve a cero."""

    def setUp(self) -> None:
        self.reloj = RelojFalso()
        self.limitador = Limitador(reloj=self.reloj)

    def test_limpieza_manual_elimina_principales_inactivos(self) -> None:
        for numero in range(40):
            self.assertTrue(
                self.limitador.permitir(f"principal-{numero}", COPILOTO).permitido
            )
        self.assertEqual(self.limitador.principales_activos, 40)

        self.reloj.avanzar(VENTANA_SEGUNDOS)
        self.assertEqual(self.limitador.limpiar(), 40)
        self.assertEqual(self.limitador.principales_activos, 0)
        self.assertEqual(self.limitador.eventos_en_memoria, 0)
        self.assertEqual(self.limitador.limpiar(), 0)

    def test_limpieza_automatica_en_la_siguiente_peticion(self) -> None:
        for numero in range(10):
            self.limitador.permitir(f"principal-{numero}", LECTURA)
        self.assertEqual(self.limitador.principales_activos, 10)

        self.reloj.avanzar(VENTANA_SEGUNDOS)
        nuevo = self.limitador.permitir(PRINCIPAL, LECTURA)
        self.assertTrue(nuevo.permitido)
        self.assertEqual(self.limitador.principales_activos, 1)
        self.assertEqual(self.limitador.eventos_en_memoria, 1)

    def test_limpieza_conserva_al_principal_activo(self) -> None:
        self.limitador.permitir(PRINCIPAL, COPILOTO)  # t = 0
        self.reloj.avanzar(30.0)
        self.limitador.permitir(OTRO_PRINCIPAL, COPILOTO)  # t = 30

        self.reloj.avanzar(30.0)  # t = 60: solo vence el evento de t = 0
        self.assertEqual(self.limitador.limpiar(), 1)
        self.assertEqual(self.limitador.principales_activos, 1)
        self.assertEqual(self.limitador.eventos_en_memoria, 1)

        siguiente = self.limitador.permitir(OTRO_PRINCIPAL, COPILOTO)
        self.assertTrue(siguiente.permitido)
        self.assertEqual(siguiente.restantes, LIMITE_COPILOTO - 2)

    def test_principales_activos_cuentan_ambos_cubos(self) -> None:
        self.limitador.permitir(PRINCIPAL, COPILOTO)
        self.limitador.permitir(PRINCIPAL, LECTURA)
        self.limitador.permitir(OTRO_PRINCIPAL, LECTURA)

        self.assertEqual(self.limitador.principales_activos, 2)
        self.assertEqual(self.limitador.eventos_en_memoria, 3)


class InstanciasYValidacion(unittest.TestCase):
    """No hay singleton global y la identidad se valida antes de tocar estado."""

    def test_dos_instancias_no_comparten_estado(self) -> None:
        reloj = RelojFalso()
        primero = Limitador(reloj=reloj)
        segundo = Limitador(reloj=reloj)

        consumir(primero, PRINCIPAL, COPILOTO, LIMITE_COPILOTO)
        self.assertFalse(primero.permitir(PRINCIPAL, COPILOTO).permitido)

        decision = segundo.permitir(PRINCIPAL, COPILOTO)
        self.assertTrue(decision.permitido)
        self.assertEqual(decision.restantes, LIMITE_COPILOTO - 1)

    def test_principal_invalido_no_crea_estado(self) -> None:
        limitador = Limitador(reloj=RelojFalso())

        for principal in ("", "   ", None, 123):
            with self.assertRaises(ValueError):
                limitador.permitir(principal, COPILOTO)  # type: ignore[arg-type]

        self.assertEqual(limitador.principales_activos, 0)
        self.assertEqual(limitador.eventos_en_memoria, 0)

    def test_clase_desconocida_no_crea_estado(self) -> None:
        limitador = Limitador(reloj=RelojFalso())

        with self.assertRaises(ValueError):
            limitador.permitir(PRINCIPAL, "otra")  # type: ignore[arg-type]

        self.assertEqual(limitador.principales_activos, 0)
        self.assertEqual(limitador.eventos_en_memoria, 0)


if __name__ == "__main__":
    unittest.main()
