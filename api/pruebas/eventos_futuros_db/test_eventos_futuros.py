#!/usr/bin/env python3
"""Pruebas de regresión: un evento futuro nunca es visible al rol del API.

``public.evento_escaneo`` guarda legítimamente filas futuras: el generador
materializa un vuelo completo por franja de 5 minutos, así que los eventos se
extienden hasta ~5,5 h por delante de su reloj (``api/datos/GENERADOR.md``). Lo
que mantiene eso invisible para el pasajero **no** es el generador, es la
política RLS de ``api/migraciones/002_rls.sql``:

    evento_lectura_por_rol (SELECT, to api_app)
      fecha_hora_utc <= seguridad.corte_utc()
      and seguridad.equipaje_visible(equipaje_id)

con

    seguridad.corte_utc() = least(coalesce(request.corte_utc, now()), now())

es decir: el horizonte pedido por quien llama se recorta contra el reloj de la
base, de modo que un corte futuro no puede ampliar el alcance de la política.

Ninguna suite fijaba esa garantía. Esta la fija sobre una base desechable, con
el tramo mínimo de migraciones (``001_esquema.sql`` y ``002_rls.sql``) y el rol
``api_app`` real, no el propietario de las tablas:

1. **Futuro invisible.** Un evento a ``now() + 2 horas`` de una maleta que el
   rol sí puede ver devuelve **cero** filas para ``api_app``.
2. **Pasado visible (control).** Un evento a ``now() - 1 minuto`` de la misma
   maleta sí se devuelve: sin este control, el test 1 pasaría porque el rol no
   lee nada.
3. **El corte no se puede ampliar.** Con ``request.corte_utc = now() + 5 h`` el
   evento futuro del test 1 sigue invisible y ``seguridad.corte_utc()`` es
   exactamente ``now()``: es el ``least(…, now())``.
4. **Un corte pasado recorta también el pasado.** Con
   ``request.corte_utc = now() - 1 h`` el evento de hace un minuto desaparece,
   mientras el de hace tres horas sigue visible: el corte es una cota en las dos
   direcciones, no un interruptor.
5. **``equipaje_visible`` sigue aplicando.** Los eventos de una maleta de otro
   pasajero quedan ocultos aunque su fecha sea pasada y el corte sea el reloj
   de la base.
6. **El propietario lo ve todo.** Como dueño de las tablas, las cinco filas
   (futuras incluidas) se devuelven: lo que oculta no es la ausencia ni una fila
   malformada, es RLS.

Ejecución::

    python3 -m unittest discover -s api/pruebas/eventos_futuros_db -v

Sin Docker o sin la imagen local ``postgres:16-alpine`` la suite se **omite** con
motivo explícito; nunca falla por entorno.

Evidencia de sensibilidad (que las aserciones muerden). Reescribir la política
sin la cota de fecha debe hacer fallar el test 1; quitar ``least(…)`` debe hacer
fallar solo el test 3; borrar la política deja a ``api_app`` sin leer nada y lo
caza el control del test 2::

    EVENTOS_FUTUROS_MUTACION=sin_cota \\
        python3 -m unittest discover -s api/pruebas/eventos_futuros_db -v
    EVENTOS_FUTUROS_MUTACION=sin_recorte \\
        python3 -m unittest discover -s api/pruebas/eventos_futuros_db -v
    EVENTOS_FUTUROS_MUTACION=sin_politica \\
        python3 -m unittest discover -s api/pruebas/eventos_futuros_db -v

Las mutaciones viven en ``pg_local.py`` y solo existen para esa evidencia.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from pg_local import (  # noqa: E402  (mismo directorio de pruebas)
    ErrorPostgres,
    PostgresLocal,
    mutacion_solicitada,
)

# -- referencias del escenario sintético ------------------------------------

P1 = "11111111-1111-4111-8111-111111111111"
P2 = "22222222-2222-4222-8222-222222222222"

VUELO = "VUE-9001"
NODO = "SCL01"
PROPIO = "BAG-900001"
AJENO = "BAG-900002"

#: ``now() + 2 h``: el evento que jamás debe ver el pasajero.
EV_FUTURO_PROPIO = "EVT-9000001"
#: ``now() - 1 min``: el pasado reciente, control de visibilidad.
EV_RECIENTE_PROPIO = "EVT-9000002"
#: ``now() - 3 h``: pasado antiguo, sigue visible incluso con un corte de 1 h.
EV_ANTIGUO_PROPIO = "EVT-9000003"
#: Maleta de otro pasajero: la oculta ``equipaje_visible``, no la fecha.
EV_ANTIGUO_AJENO = "EVT-9000004"
EV_FUTURO_AJENO = "EVT-9000005"

EVENTOS = (
    EV_FUTURO_PROPIO,
    EV_RECIENTE_PROPIO,
    EV_ANTIGUO_PROPIO,
    EV_ANTIGUO_AJENO,
    EV_FUTURO_AJENO,
)

#: ``now() + 5 h`` pedido por quien llama: una petición no puede pedir futuro.
CORTE_FUTURO = "now() + interval '5 hours'"
#: ``now() - 1 h``: anterior al evento de hace un minuto y posterior al de 3 h.
CORTE_PASADO = "now() - interval '1 hour'"

_PG: PostgresLocal | None = None
_ERROR_ARRANQUE: str | None = None


# -- utilidades SQL ---------------------------------------------------------


def _q(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def claims_pasajero(sub: str) -> str:
    """Claims mínimos de un pasajero: ``sub`` y ``app_metadata.rol`` (§8)."""

    return json.dumps(
        {"sub": sub, "app_metadata": {"rol": "pasajero", "aeropuerto": "SCL"}},
        separators=(",", ":"),
    )


CLAIMS_P1 = claims_pasajero(P1)
CLAIMS_P2 = claims_pasajero(P2)


def _fixture() -> str:
    """Escenario mínimo: un vuelo, un nodo, dos maletas y cinco eventos.

    Las fechas son relativas a ``now()`` en el instante de la carga, que es el
    mismo reloj que usan las políticas después: no se inyecta ningún reloj
    distinto porque lo que se prueba es justamente el recorte contra ``now()``.
    """

    return f"""
    insert into public.vuelo (vuelo_id, fecha_operacion, origen, destino,
        salida_programada_utc, salida_real_utc, llegada_programada_utc,
        llegada_real_utc, retraso_salida_min, retraso_llegada_min,
        cantidad_equipajes)
    values ({_q(VUELO)}, current_date, 'SCL', 'LIM',
        now(), now(), now() + interval '3 hours', now() + interval '3 hours',
        0, 0, 2);

    insert into public.nodo (nodo_id, aeropuerto, nombre_zona, x_m, y_m)
    values ({_q(NODO)}, 'SCL', 'Zona de prueba', 0, 0);

    insert into public.equipaje (equipaje_id, vuelo_id, pasajero_id,
        fecha_checkin_utc, anticipacion_checkin_min, peso_kg, tipo_equipaje)
    values ({_q(PROPIO)}, {_q(VUELO)}, {_q(P1)},
            now() - interval '1 day', 120, 12.50, 'Regular'),
           ({_q(AJENO)}, {_q(VUELO)}, {_q(P2)},
            now() - interval '1 day', 120, 12.50, 'Regular');

    insert into public.evento_escaneo (evento_id, equipaje_id, vuelo_id,
        nodo_id, aeropuerto, tipo_evento, fecha_hora_utc, tecnologia,
        resultado_lectura)
    values ({_q(EV_FUTURO_PROPIO)}, {_q(PROPIO)}, {_q(VUELO)}, {_q(NODO)},
            'SCL', 'CARGA_CONFIRMADA', now() + interval '2 hours', 'QR',
            'CONFIRMADO'),
           ({_q(EV_RECIENTE_PROPIO)}, {_q(PROPIO)}, {_q(VUELO)}, {_q(NODO)},
            'SCL', 'CHECKIN', now() - interval '1 minute', 'QR', 'CONFIRMADO'),
           ({_q(EV_ANTIGUO_PROPIO)}, {_q(PROPIO)}, {_q(VUELO)}, {_q(NODO)},
            'SCL', 'CLASIFICACION_ORIGEN', now() - interval '3 hours', 'BLE',
            'CONFIRMADO'),
           ({_q(EV_ANTIGUO_AJENO)}, {_q(AJENO)}, {_q(VUELO)}, {_q(NODO)},
            'SCL', 'CHECKIN', now() - interval '1 minute', 'QR', 'CONFIRMADO'),
           ({_q(EV_FUTURO_AJENO)}, {_q(AJENO)}, {_q(VUELO)}, {_q(NODO)},
            'SCL', 'CARGA_CONFIRMADA', now() + interval '2 hours', 'QR',
            'CONFIRMADO');
    """


def _preparar(pg: PostgresLocal) -> None:
    for nombre, resultado in pg.aplicar_migraciones().items():
        if resultado.codigo != 0:
            raise ErrorPostgres(
                f"la migración {nombre} falló: {resultado.error.strip()}"
            )
    pg.ejecutar(_fixture())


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
        _preparar(pg)
        mutacion = mutacion_solicitada()
        if mutacion is not None:
            resultado = pg.aplicar_mutacion(mutacion)
            if resultado.codigo != 0:
                raise ErrorPostgres(
                    f"la mutación {mutacion} falló: {resultado.error.strip()}"
                )
    except Exception as error:  # noqa: BLE001
        _ERROR_ARRANQUE = str(error)
        pg.detener()
    else:
        _PG = pg


def tearDownModule() -> None:  # noqa: N802 (API de unittest)
    if _PG is not None:
        _PG.detener()


# -- lectura como el rol del API -------------------------------------------


def _transaccion(
    sentencias: list[str],
    claims: str | None = None,
    corte: str | None = None,
) -> str:
    """Una transacción por "petición", como el router: claims, corte y rol.

    ``corte`` es una **expresión SQL** (``now() + interval …``) para que se
    evalúe con el mismo reloj de la transacción que la política.
    """

    assert _PG is not None
    if _ERROR_ARRANQUE is not None:
        raise AssertionError(_ERROR_ARRANQUE)
    lineas = ["begin;"]
    if claims is not None:
        lineas.append(
            "do $claims$ begin perform set_config('request.jwt.claims', "
            f"{_q(claims)}, true); end $claims$;"
        )
    if corte is not None:
        lineas.append(
            "do $corte$ begin perform set_config('request.corte_utc', "
            f"({corte})::text, true); end $corte$;"
        )
    lineas += ["set local role api_app;", *sentencias, "rollback;"]
    resultado = _PG.psql("\n".join(lineas))
    if resultado.codigo != 0:
        raise ErrorPostgres(f"la consulta de la prueba falló: {resultado.error.strip()}")
    return resultado.salida


def _campo(sentencia: str, claims: str | None = None, corte: str | None = None) -> str:
    lineas = _transaccion([sentencia], claims=claims, corte=corte).splitlines()
    return lineas[0].strip() if lineas else ""


def visibles(
    claims: str | None = None, corte: str | None = None
) -> list[str]:
    """``evento_id`` legibles por ``api_app``, en orden."""

    salida = _transaccion(
        ["select evento_id from public.evento_escaneo order by evento_id;"],
        claims=claims,
        corte=corte,
    )
    return [linea for linea in salida.splitlines() if linea != ""]


def contar(evento_id: str, claims: str | None = None, corte: str | None = None) -> int:
    """Cuántas veces ``api_app`` ve ese evento (0 o 1)."""

    return int(
        _campo(
            "select count(*) from public.evento_escaneo "
            f"where evento_id = {_q(evento_id)};",
            claims=claims,
            corte=corte,
        )
    )


class BaseEventosFuturos(unittest.TestCase):
    """Guardia de arranque común: el escenario y las migraciones deben existir."""

    def setUp(self) -> None:
        if _ERROR_ARRANQUE is not None:
            self.fail(_ERROR_ARRANQUE)
        assert _PG is not None


# -- 1. Futuro invisible ----------------------------------------------------


class PruebasEventoFuturoInvisible(BaseEventosFuturos):
    def test_un_evento_futuro_no_es_visible_para_el_pasajero(self):
        """``fecha_hora_utc <= seguridad.corte_utc()`` oculta el futuro."""

        self.assertEqual(contar(EV_FUTURO_PROPIO, claims=CLAIMS_P1), 0)

    def test_el_pasajero_solo_ve_los_eventos_pasados_de_su_maleta(self):
        self.assertEqual(
            visibles(claims=CLAIMS_P1),
            [EV_RECIENTE_PROPIO, EV_ANTIGUO_PROPIO],
        )


# -- 2. Pasado visible (control) -------------------------------------------


class PruebasEventoPasadoVisible(BaseEventosFuturos):
    def test_un_evento_pasado_si_es_visible_para_el_pasajero(self):
        """Control: el rol lee de verdad; el test 1 no pasa por falta de acceso."""

        self.assertEqual(contar(EV_RECIENTE_PROPIO, claims=CLAIMS_P1), 1)

    def test_el_evento_pasado_es_visible_sin_corte_explicito(self):
        self.assertIn(EV_RECIENTE_PROPIO, visibles(claims=CLAIMS_P1))


# -- 3. El corte no se puede ampliar --------------------------------------


class PruebasCorteNoAmpliable(BaseEventosFuturos):
    def test_un_corte_futuro_no_hace_visible_el_evento_futuro(self):
        """``least(…, now())`` recorta el horizonte pedido por quien llama."""

        self.assertEqual(
            contar(EV_FUTURO_PROPIO, claims=CLAIMS_P1, corte=CORTE_FUTURO), 0
        )

    def test_el_corte_efectivo_nunca_pasa_del_reloj_de_la_base(self):
        con_corte_futuro = _campo(
            "select seguridad.corte_utc() = now();",
            claims=CLAIMS_P1,
            corte=CORTE_FUTURO,
        )
        self.assertEqual(con_corte_futuro, "t")
        self.assertEqual(_campo("select seguridad.corte_utc() = now();", claims=CLAIMS_P1), "t")

    def test_un_corte_futuro_no_cambia_el_conjunto_visible(self):
        self.assertEqual(
            visibles(claims=CLAIMS_P1, corte=CORTE_FUTURO),
            [EV_RECIENTE_PROPIO, EV_ANTIGUO_PROPIO],
        )


# -- 4. Un corte pasado recorta también el pasado -------------------------


class PruebasCortePasado(BaseEventosFuturos):
    def test_un_corte_pasado_oculta_el_evento_posterior_al_corte(self):
        self.assertEqual(
            contar(EV_RECIENTE_PROPIO, claims=CLAIMS_P1, corte=CORTE_PASADO), 0
        )

    def test_un_corte_pasado_deja_visible_lo_anterior_al_corte(self):
        """El corte es una cota, no un interruptor: lo previo sigue leyéndose."""

        self.assertEqual(
            contar(EV_ANTIGUO_PROPIO, claims=CLAIMS_P1, corte=CORTE_PASADO), 1
        )
        self.assertEqual(
            visibles(claims=CLAIMS_P1, corte=CORTE_PASADO), [EV_ANTIGUO_PROPIO]
        )


# -- 5. equipaje_visible sigue aplicando ----------------------------------


class PruebasAlcanceDeEquipaje(BaseEventosFuturos):
    def test_el_evento_pasado_de_otra_maleta_no_es_visible(self):
        """La fecha pasada no alcanza: ``equipaje_visible`` también manda."""

        self.assertEqual(contar(EV_ANTIGUO_AJENO, claims=CLAIMS_P1), 0)
        self.assertEqual(contar(EV_ANTIGUO_AJENO, claims=CLAIMS_P2), 1)

    def test_ningun_evento_de_la_maleta_ajena_es_visible(self):
        self.assertNotIn(EV_ANTIGUO_AJENO, visibles(claims=CLAIMS_P1))
        self.assertNotIn(EV_FUTURO_AJENO, visibles(claims=CLAIMS_P1))

    def test_el_pasajero_ajeno_ve_su_pasado_y_no_su_futuro(self):
        self.assertEqual(visibles(claims=CLAIMS_P2), [EV_ANTIGUO_AJENO])


# -- 6. El propietario lo ve todo ----------------------------------------


class PruebasPropietarioVeTodo(BaseEventosFuturos):
    def test_el_propietario_ve_las_cinco_filas(self):
        """Sin RLS para el dueño: lo oculto no es ausencia ni fila malformada."""

        assert _PG is not None
        self.assertEqual(set(_PG.filas("select evento_id from public.evento_escaneo;")),
                         set(EVENTOS))

    def test_el_propietario_ve_los_eventos_futuros(self):
        assert _PG is not None
        self.assertEqual(
            int(
                _PG.escalar(
                    "select count(*) from public.evento_escaneo "
                    "where fecha_hora_utc > now();"
                )
            ),
            2,
        )


if __name__ == "__main__":
    unittest.main()
