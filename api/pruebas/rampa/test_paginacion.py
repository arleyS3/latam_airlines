#!/usr/bin/env python3
"""Pruebas de comportamiento de la paginación del listado de alertas (T07 · S7).

Cubren la capa **pura** de paginación de ``GET /api/v1/rampa/alertas``
(``AGENT.md`` §4.2, §5.3): sin SQL, sin HTTP, sin autenticación, sin
dependencias nuevas y sin leer ``datasets/``.

Reglas verificadas:

- el orden estable de §5.3: prioridad con ``ALTA`` primero,
  ``fecha_alerta_utc`` descendente y ``alerta_id`` ascendente como desempate;
  con empates de prioridad y de fecha el recorrido no duplica ni omite filas;
- ``limite`` 1–200 con 50 por defecto; fuera de rango o no entero es un error
  estructurado y seguro (``PETICION_INVALIDA``/400) que no devuelve el valor
  recibido;
- el ``cursor`` es opaco, versionado y transporta la clave de continuación
  (posición keyset), no el filtro ni la identidad del llamador;
- el cursor queda atado al **alcance efectivo** de aeropuerto y filtros
  (``airport``, ``estado``, ``prioridad``): reutilizarlo con otro alcance, con
  otra versión o con otra forma es un error estructurado. Atar el cursor no
  autoriza nada: la autorización sigue siendo de RLS y de la ruta;
- cursor malformado, con claves de más o de menos, con tipos incorrectos o de
  tamaño excesivo se rechaza sin reflejar el texto recibido ni datos internos;
- ``datos`` de la colección usa ``items`` + ``siguiente_cursor`` (§4.2) y cada
  elemento se serializa con ``AlertaAutorizada.como_dict`` de
  ``app.servicios.rampa`` (mismo contrato que el detalle, sin copiarlo).

Ejecución (solo biblioteca estándar)::

    python3 -m unittest discover -s api/pruebas/rampa -p 'test_paginacion.py' -v
"""

from __future__ import annotations

import base64
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parents[2]
MODULO = RAIZ_API / "app" / "servicios" / "paginacion_rampa.py"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))

from app.servicios import paginacion_rampa as paginacion  # noqa: E402
from app.servicios import rampa  # noqa: E402
from app.servicios.rampa import AlertaAutorizada  # noqa: E402

#: Instante base de las pruebas; UTC con zona, como exige §2/§4.2.
BASE = datetime(2026, 9, 10, 4, 0, 0, tzinfo=timezone.utc)

#: Orden exacto de ``AlertaResumen`` (§9), el ``items[]`` del listado.
CAMPOS_RESUMEN = (
    "alerta_id",
    "aeropuerto",
    "tipo_alerta",
    "prioridad",
    "estado_alerta",
    "fecha_alerta_utc",
    "equipaje_id",
    "vuelo_id",
    "ultimo_nodo_confirmado",
    "nodo_objetivo",
)


def alerta(
    numero: int,
    *,
    prioridad: str = "ALTA",
    fecha: datetime | None = None,
    aeropuerto: str = "LIM",
    estado: str = "PENDIENTE_REVISION",
) -> AlertaAutorizada:
    """Registro ya autorizado, con la forma que consume la capa pura."""

    ultimo, objetivo = ("SCL02", "SCL06") if aeropuerto == "SCL" else ("LIM03", "LIM06")
    return AlertaAutorizada(
        alerta_id=f"ALT-{numero:05d}",
        aeropuerto=aeropuerto,
        tipo_alerta="ENTREGA_NO_CONFIRMADA",
        prioridad=prioridad,
        estado_alerta=estado,
        fecha_alerta_utc=fecha or BASE,
        equipaje_id=f"BAG-{numero:06d}",
        vuelo_id="VUE-0152",
        ultimo_nodo_confirmado=ultimo,
        nodo_objetivo=objetivo,
    )


def identificadores(pagina: paginacion.PaginaAlertas) -> list[str]:
    return [item.alerta_id for item in pagina.items]


def decodificar(token: str) -> object:
    """Payload JSON del token, decodificado de forma independiente del módulo."""

    relleno = "=" * (-len(token) % 4)
    return json.loads(base64.urlsafe_b64decode(token + relleno))


def codificar(payload: object) -> str:
    datos = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


def codificar_bytes(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


class PruebasLimite(unittest.TestCase):
    def test_limite_por_defecto_es_50(self) -> None:
        pagina = paginacion.paginar_alertas([alerta(n) for n in range(1, 61)])
        self.assertEqual(len(pagina.items), 50)
        self.assertEqual(pagina.items[0].alerta_id, "ALT-00001")
        self.assertIsNotNone(pagina.siguiente_cursor)

    def test_limite_1_y_200_son_validos(self) -> None:
        alertas = [alerta(n) for n in range(1, 4)]
        self.assertEqual(len(paginacion.paginar_alertas(alertas, limite=1).items), 1)
        self.assertEqual(len(paginacion.paginar_alertas(alertas, limite=200).items), 3)

    def test_limite_entero_en_texto_se_acepta(self) -> None:
        alertas = [alerta(n) for n in range(1, 4)]
        pagina = paginacion.paginar_alertas(alertas, limite="2")
        self.assertEqual(len(pagina.items), 2)

    def test_limite_fuera_de_rango_falla_estructurado(self) -> None:
        for valor in (0, 201, -1, "0", "201"):
            with self.subTest(valor=valor):
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas([], limite=valor)
                error = caso.exception
                self.assertEqual(error.campo, "limite")
                self.assertEqual(error.motivo, "LIMITE_FUERA_DE_RANGO")
                self.assertEqual(error.codigo, "PETICION_INVALIDA")
                self.assertEqual(error.estado_http, 400)
                self.assertEqual(set(error.como_detalle()), {"campo", "motivo"})
                self.assertNotIn(str(valor), json.dumps(error.como_detalle()))

    def test_limite_no_entero_falla_estructurado(self) -> None:
        for valor in ("", "abc", "5.0", True, 5.5, [50]):
            with self.subTest(valor=valor):
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas([], limite=valor)
                self.assertEqual(caso.exception.campo, "limite")
                self.assertEqual(caso.exception.motivo, "LIMITE_NO_ENTERO")
                self.assertEqual(
                    set(caso.exception.como_detalle()), {"campo", "motivo"}
                )


class PruebasOrden(unittest.TestCase):
    def test_prioridad_alta_primero_aunque_media_sea_mas_reciente(self) -> None:
        media = alerta(1, prioridad="MEDIA", fecha=BASE + timedelta(hours=5))
        alta = alerta(2, prioridad="ALTA", fecha=BASE)
        pagina = paginacion.paginar_alertas([media, alta])
        self.assertEqual(identificadores(pagina), ["ALT-00002", "ALT-00001"])

    def test_fecha_descendente_dentro_de_la_prioridad(self) -> None:
        vieja = alerta(1, fecha=BASE)
        nueva = alerta(2, fecha=BASE + timedelta(minutes=1))
        pagina = paginacion.paginar_alertas([vieja, nueva])
        self.assertEqual(identificadores(pagina), ["ALT-00002", "ALT-00001"])

    def test_empate_de_fecha_desempata_por_alerta_id_ascendente(self) -> None:
        desordenadas = [alerta(3), alerta(1), alerta(2)]
        pagina = paginacion.paginar_alertas(desordenadas)
        self.assertEqual(
            identificadores(pagina), ["ALT-00001", "ALT-00002", "ALT-00003"]
        )

    def test_recorrido_completo_con_empates_no_duplica_ni_omite(self) -> None:
        alertas = [
            alerta(1, prioridad="MEDIA", fecha=BASE),
            alerta(2, prioridad="ALTA", fecha=BASE),
            alerta(3, prioridad="ALTA", fecha=BASE),
            alerta(4, prioridad="ALTA", fecha=BASE + timedelta(minutes=1)),
            alerta(5, prioridad="MEDIA", fecha=BASE + timedelta(minutes=2)),
        ]
        vistos: list[str] = []
        cursor: str | None = None
        while True:
            pagina = paginacion.paginar_alertas(alertas, limite=2, cursor=cursor)
            vistos.extend(identificadores(pagina))
            cursor = pagina.siguiente_cursor
            if cursor is None:
                break
        self.assertEqual(
            vistos, ["ALT-00004", "ALT-00002", "ALT-00003", "ALT-00005", "ALT-00001"]
        )
        self.assertEqual(len(vistos), len(set(vistos)))


class PruebasAlcance(unittest.TestCase):
    def _cursor(self, alertas, **filtros) -> str:
        pagina = paginacion.paginar_alertas(alertas, limite=1, **filtros)
        self.assertIsNotNone(pagina.siguiente_cursor)
        return pagina.siguiente_cursor

    def test_cursor_sin_filtros_sigue_sin_filtros(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        cursor = self._cursor(alertas)
        pagina = paginacion.paginar_alertas(alertas, limite=1, cursor=cursor)
        self.assertEqual(identificadores(pagina), ["ALT-00002"])

    def test_cursor_con_filtros_sigue_con_los_mismos_filtros(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        filtros = {
            "aeropuerto": "LIM",
            "estado": "PENDIENTE_REVISION",
            "prioridad": "ALTA",
        }
        cursor = self._cursor(alertas, **filtros)
        pagina = paginacion.paginar_alertas(alertas, limite=1, cursor=cursor, **filtros)
        self.assertEqual(identificadores(pagina), ["ALT-00002"])

    def test_cursor_de_otro_aeropuerto_se_rechaza(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        cursor = self._cursor(alertas, aeropuerto="LIM")
        with self.assertRaises(paginacion.ErrorPaginacion) as caso:
            paginacion.paginar_alertas(alertas, cursor=cursor, aeropuerto="SCL")
        self.assertEqual(caso.exception.campo, "cursor")
        self.assertEqual(caso.exception.motivo, "CURSOR_FUERA_DE_ALCANCE")
        self.assertNotIn(cursor, json.dumps(caso.exception.como_detalle()))

    def test_cursor_de_otro_filtro_se_rechaza(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        filtros = {
            "aeropuerto": "LIM",
            "estado": "PENDIENTE_REVISION",
            "prioridad": "ALTA",
        }
        cursor = self._cursor(alertas, **filtros)
        for otros in (
            {
                "aeropuerto": "LIM",
                "estado": "PENDIENTE_REVISION",
                "prioridad": "MEDIA",
            },
            {"aeropuerto": "LIM", "prioridad": "ALTA"},
            {"aeropuerto": "LIM", "estado": "PENDIENTE_REVISION"},
        ):
            with self.subTest(alcance=otros):
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas(alertas, cursor=cursor, **otros)
                self.assertEqual(caso.exception.motivo, "CURSOR_FUERA_DE_ALCANCE")

    def test_cursor_sin_filtros_no_sirve_para_un_alcance_filtrado(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        cursor = self._cursor(alertas)
        with self.assertRaises(paginacion.ErrorPaginacion) as caso:
            paginacion.paginar_alertas(alertas, cursor=cursor, aeropuerto="LIM")
        self.assertEqual(caso.exception.motivo, "CURSOR_FUERA_DE_ALCANCE")

    def test_cursor_filtrado_no_sirve_para_el_alcance_sin_filtros(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        cursor = self._cursor(alertas, prioridad="ALTA")
        with self.assertRaises(paginacion.ErrorPaginacion) as caso:
            paginacion.paginar_alertas(alertas, cursor=cursor)
        self.assertEqual(caso.exception.motivo, "CURSOR_FUERA_DE_ALCANCE")


class PruebasFiltros(unittest.TestCase):
    def test_filtro_fuera_de_catalogo_falla_estructurado(self) -> None:
        for filtro, campo, valor in (
            ({"aeropuerto": "XXX"}, "airport", "XXX"),
            ({"estado": "OTRO"}, "estado", "OTRO"),
            ({"prioridad": "BAJA"}, "prioridad", "BAJA"),
        ):
            with self.subTest(campo=campo):
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas([], **filtro)
                error = caso.exception
                self.assertEqual(error.campo, campo)
                self.assertEqual(error.motivo, "FILTRO_FUERA_DE_CATALOGO")
                self.assertNotIn(valor, json.dumps(error.como_detalle()))


class PruebasCursor(unittest.TestCase):
    def test_cursor_es_opaco_versionado_y_no_expone_el_alcance(self) -> None:
        alertas = [alerta(n) for n in (1, 2)]
        cursor = paginacion.paginar_alertas(
            alertas, limite=1, aeropuerto="LIM"
        ).siguiente_cursor
        self.assertIsInstance(cursor, str)
        self.assertNotIn("ALT-", cursor)
        payload = decodificar(cursor)
        self.assertIsInstance(payload, dict)
        self.assertEqual(set(payload), {"a", "k", "v"})
        self.assertEqual(payload["v"], paginacion.VERSION_CURSOR)
        self.assertEqual(len(payload["a"]), 32)
        self.assertNotIn("LIM", payload["a"])

    def test_version_desconocida_se_rechaza(self) -> None:
        cursor = paginacion.paginar_alertas(
            [alerta(n) for n in (1, 2)], limite=1
        ).siguiente_cursor
        payload = decodificar(cursor)
        payload["v"] = paginacion.VERSION_CURSOR + 1
        with self.assertRaises(paginacion.ErrorPaginacion) as caso:
            paginacion.paginar_alertas([alerta(1)], cursor=codificar(payload))
        self.assertEqual(caso.exception.campo, "cursor")
        self.assertEqual(caso.exception.motivo, "CURSOR_VERSION_NO_SOPORTADA")

    def test_version_con_tipo_booleano_se_rechaza(self) -> None:
        cursor = paginacion.paginar_alertas(
            [alerta(n) for n in (1, 2)], limite=1
        ).siguiente_cursor
        payload = decodificar(cursor)
        payload["v"] = True
        with self.assertRaises(paginacion.ErrorPaginacion) as caso:
            paginacion.paginar_alertas([alerta(1)], cursor=codificar(payload))
        self.assertEqual(caso.exception.motivo, "CURSOR_VERSION_NO_SOPORTADA")

    def test_cursor_malformado_se_rechaza_sin_reflejarlo(self) -> None:
        for token in (
            "",
            "*no-es-base64*",
            "AAAA",
            codificar_bytes(b"\xff\xfe"),
            codificar([]),
            codificar({}),
            codificar({"a": "x", "k": [1, 2, 3], "v": 1}),
        ):
            with self.subTest(token=token):
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas([], cursor=token)
                self.assertEqual(caso.exception.campo, "cursor")
                self.assertEqual(caso.exception.motivo, "CURSOR_MALFORMADO")
                detalle = caso.exception.como_detalle()
                self.assertEqual(set(detalle), {"campo", "motivo"})
                if token:
                    self.assertNotIn(token, json.dumps(detalle))

    def test_cursor_con_claves_de_mas_o_de_menos_se_rechaza(self) -> None:
        cursor = paginacion.paginar_alertas(
            [alerta(n) for n in (1, 2)], limite=1
        ).siguiente_cursor
        base = decodificar(cursor)
        variantes = []
        con_extra = dict(base)
        con_extra["extra"] = 1
        variantes.append(con_extra)
        sin_clave = dict(base)
        del sin_clave["k"]
        variantes.append(sin_clave)
        for payload in variantes:
            with self.subTest(claves=sorted(payload)):
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas([alerta(1)], cursor=codificar(payload))
                self.assertEqual(caso.exception.motivo, "CURSOR_MALFORMADO")

    def test_cursor_con_posicion_invalida_se_rechaza(self) -> None:
        cursor = paginacion.paginar_alertas(
            [alerta(n) for n in (1, 2)], limite=1
        ).siguiente_cursor
        base = decodificar(cursor)
        for posicion in (
            ["URGENTE", 0, "ALT-00001"],
            ["ALTA", "no-entero", "ALT-00001"],
            ["ALTA", 0, "BAG-000001"],
            ["ALTA", 0],
            "no-es-lista",
        ):
            with self.subTest(posicion=posicion):
                payload = dict(base)
                payload["k"] = posicion
                with self.assertRaises(paginacion.ErrorPaginacion) as caso:
                    paginacion.paginar_alertas([alerta(1)], cursor=codificar(payload))
                self.assertEqual(caso.exception.motivo, "CURSOR_MALFORMADO")

    def test_cursor_de_tamano_excesivo_se_rechaza(self) -> None:
        token = "A" * (paginacion.MAX_CURSOR_LONGITUD + 1)
        with self.assertRaises(paginacion.ErrorPaginacion) as caso:
            paginacion.paginar_alertas([], cursor=token)
        self.assertEqual(caso.exception.campo, "cursor")
        self.assertEqual(caso.exception.motivo, "CURSOR_DEMASIADO_LARGO")
        self.assertNotIn(token, json.dumps(caso.exception.como_detalle()))

    def test_posicion_intermedia_inexistente_reanuda_por_clave(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        posicion = paginacion.PosicionCursor(
            prioridad="ALTA", fecha_alerta_utc=BASE, alerta_id="ALT-00002"
        )
        pagina = paginacion.paginar_alertas(
            alertas, cursor=paginacion.codificar_cursor(posicion)
        )
        self.assertEqual(identificadores(pagina), ["ALT-00003"])

    def test_posicion_posterior_a_toda_la_pagina_devuelve_lista_vacia(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        # En el orden de §5.3 lo posterior es la prioridad ``MEDIA``: todas las
        # filas de la lista son ``ALTA``, así que la página queda vacía.
        posicion = paginacion.PosicionCursor(
            prioridad="MEDIA",
            fecha_alerta_utc=BASE,
            alerta_id="ALT-99999",
        )
        pagina = paginacion.paginar_alertas(
            alertas, cursor=paginacion.codificar_cursor(posicion)
        )
        self.assertEqual(pagina.items, ())
        self.assertIsNone(pagina.siguiente_cursor)


class PruebasPagina(unittest.TestCase):
    def test_coleccion_usa_items_y_siguiente_cursor(self) -> None:
        pagina = paginacion.paginar_alertas([alerta(1)])
        datos = pagina.como_dict()
        self.assertEqual(list(datos), ["items", "siguiente_cursor"])
        self.assertEqual(tuple(datos["items"][0]), CAMPOS_RESUMEN)
        self.assertTrue(datos["items"][0]["fecha_alerta_utc"].endswith("Z"))
        self.assertIsNone(datos["siguiente_cursor"])

    def test_lista_vacia_no_inventa_cursor(self) -> None:
        pagina = paginacion.paginar_alertas([])
        self.assertEqual(pagina.items, ())
        self.assertIsNone(pagina.siguiente_cursor)
        self.assertEqual(pagina.como_dict(), {"items": [], "siguiente_cursor": None})

    def test_ultima_pagina_no_inventa_cursor(self) -> None:
        alertas = [alerta(n) for n in (1, 2, 3)]
        primera = paginacion.paginar_alertas(alertas, limite=2)
        segunda = paginacion.paginar_alertas(
            alertas, limite=2, cursor=primera.siguiente_cursor
        )
        self.assertEqual(identificadores(segunda), ["ALT-00003"])
        self.assertIsNone(segunda.siguiente_cursor)


class PruebasCapaPura(unittest.TestCase):
    def test_sin_base_de_datos_http_ni_dependencias_nuevas(self) -> None:
        codigo = MODULO.read_text(encoding="utf-8")
        for dependencia in (
            "psycopg",
            "fastapi",
            "starlette",
            "httpx",
            "requests",
            "sqlalchemy",
            "asyncpg",
        ):
            with self.subTest(dependencia=dependencia):
                self.assertNotIn(dependencia, codigo)
        self.assertNotIn("execute(", codigo)

    def test_reutiliza_catalogos_y_tipo_de_rampa_sin_copiarlos(self) -> None:
        self.assertIs(paginacion.PRIORIDADES, rampa.PRIORIDADES)
        self.assertIs(paginacion.AEROPUERTOS, rampa.AEROPUERTOS)
        self.assertIs(paginacion.ESTADOS_ALERTA, rampa.ESTADOS_ALERTA)

    def test_fija_la_clave_keyset_y_el_orden_para_la_capa_sql(self) -> None:
        self.assertEqual(
            paginacion.CAMPOS_KEYSET, ("prioridad", "fecha_alerta_utc", "alerta_id")
        )
        self.assertEqual(
            paginacion.ORDEN_SQL,
            "((prioridad = 'ALTA')) DESC, fecha_alerta_utc DESC, alerta_id ASC",
        )


if __name__ == "__main__":
    unittest.main()
