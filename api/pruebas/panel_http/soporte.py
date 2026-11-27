#!/usr/bin/env python3
"""Soporte de las pruebas HTTP del panel de decisiones (T3 · S1).

Arma una app **real** (``app.main.crear_app``) con la verificación JWT
commiteada y un almacén Postgres desechable. Lo que esta carpeta reutiliza se
importa **de solo lectura** desde las piezas ya commiteadas, sin copiarlas ni
modificarlas:

- ``api/pruebas/rampa_http/soporte.py``: el contenedor Postgres 16 efímero
  (puerto solo en loopback), las filas de solo lectura de ``datasets/`` que
  forman el escenario de alertas, el rol de acceso no privilegiado ``api_login``
  (solo disfruta de ``api_app``, §8), la app real con el verificador inyectado y
  los tokens sintéticos firmados de verdad;
- ``api/migraciones/011_decision_alerta.sql``: la tabla de auditoría
  ``public.decision_alerta`` y su RLS por rol y aeropuerto, que es la fuente
  única que agrega la ruta.

Sobre ese escenario esta unidad agrega **solo** lo suyo: aplica ``011`` sobre el
escenario de alertas y siembra decisiones humanas sintéticas cuya espera es
exacta (``decidido_en`` lo fija el disparador con ``now()`` de la transacción y
la alerta nace con ``now() - interval 'N minutes'`` en la **misma** transacción,
así que ``minutos_hasta_decision`` es ``N`` sin depender del reloj).

Las tres bases adicionales cubren los estados vacíos y el incoherente:

- :func:`crear_base_vacia` — ``001``–``003`` + ``011`` sin ninguna fila;
- :func:`crear_base_sin_decision` — ``001``–``003`` sin ``011`` instalada;
- :data:`BASE_FUTURO` — copia del escenario **antes** de sembrar decisiones, con
  una sola decisión cuya alerta está en el futuro (espera negativa).

Nada aquí toca la red: el JWKS se sirve con una función inyectada, el reloj del
caché es falso y la base es un contenedor local publicado solo en loopback.
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

RAIZ_API = Path(__file__).resolve().parents[2]
RAIZ_PRUEBAS = RAIZ_API / "pruebas"
if str(RAIZ_API) not in sys.path:
    sys.path.insert(0, str(RAIZ_API))


def _cargar(nombre: str, ruta: Path) -> ModuleType:
    """Carga un módulo de apoyo commiteado sin copiarlo ni instalarlo."""

    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    if especificacion is None or especificacion.loader is None:  # pragma: no cover
        raise ImportError(f"no se pudo cargar {ruta}")
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


#: Arnés commiteado de las alertas de rampa (app real, escenario y tokens).
rampa = _cargar("panel_http_rampa", RAIZ_PRUEBAS / "rampa_http" / "soporte.py")

#: Firmas efímeras y tokens de ``pruebas/autenticacion`` (reexportado).
autenticacion = rampa.autenticacion
PostgresLocal = rampa.PostgresLocal
crear_app = rampa.crear_app
token = rampa.token
cabecera = rampa.cabecera

#: Base del escenario de alertas con las decisiones sintéticas de esta unidad.
BASE = rampa.BASE
#: Rol de login del camino de petición (miembro de ``api_app``, §8).
LOGIN = rampa.LOGIN

#: Migración de esta unidad: la auditoría de decisiones que la ruta agrega.
MIGRACION = "011_decision_alerta.sql"
#: Migraciones del corte de alertas que el arnés de ``rampa_db`` ya conoce.
MIGRACIONES_CORTE = ("001_esquema.sql", "002_rls.sql", "003_alerta.sql")

#: Base con ``011`` y **cero** decisiones: el estado vacío de la ruta.
BASE_VACIA = "latam_panel_vacia"
#: Base sin ``011``: la ruta no puede fallar cerrada por una migración ausente.
BASE_SIN_DECISION = "latam_panel_sin_decision"
#: Copia del escenario con una sola decisión cuya espera es negativa.
BASE_FUTURO = "latam_panel_futuro"

#: ``actor_sub`` de las decisiones sintéticas (el sujeto verificado de §8).
ACTOR = "99999999-9999-4999-8999-999999999999"
#: Motivo del operador: marcador que **nunca** debe viajar en el agregado.
MOTIVO_SEMILLA = "motivo-privado-del-operador-que-no-se-agrega"
#: Claves de idempotencia sintéticas (formato uuid del contrato, §4.2).
CLAVES = tuple(
    f"00000000-0000-4000-8000-00000000000{numero}" for numero in range(1, 9)
)
#: Huella canónica sintética (64 hex, como el SHA-256 de ``011``).
HUELLA = "a" * 64

#: Escenario de decisiones, determinista en la espera.
#:
#: ``(alerta_id, caso_id, alerta_base, aeropuerto, tipo_alerta, minutos,
#: decision, motivo)``. La alerta base solo aporta equipaje, vuelo y nodos: los
#: tres campos que el escenario cambia se copian iguales a su caso, así que la
#: FK compuesta de ``003`` sigue satisfecha.
ESCENARIO: tuple[tuple[str, str, str, str, str, int, str, str | None], ...] = (
    ("ALT-00901", "CAS-9001", "ALT-00001", "SCL", "CARGA_SIN_ESCANEO", 12, "CONFIRMADA", None),
    ("ALT-00902", "CAS-9002", "ALT-00002", "SCL", "ENTREGA_NO_CONFIRMADA", 40, "RECHAZADA", MOTIVO_SEMILLA),
    ("ALT-00903", "CAS-9003", "ALT-00003", "SCL", "CARGA_SIN_ESCANEO", 20, "ESCALADA", None),
    ("ALT-00904", "CAS-9004", "ALT-00011", "LIM", "ENTREGA_NO_CONFIRMADA", 5, "CONFIRMADA", None),
)

#: Escenario incoherente: la alerta nace **después** de la decisión.
ESCENARIO_FUTURO: tuple[
    tuple[str, str, str, str, str, int, str, str | None], ...
] = (
    ("ALT-00909", "CAS-9009", "ALT-00004", "SCL", "CARGA_SIN_ESCANEO", -5, "CONFIRMADA", None),
)


def _literal(valor: object) -> str:
    if valor is None:
        return "null"
    return "'" + str(valor).replace("'", "''") + "'"


def _insertar_con_fecha(
    tabla: str, columnas: list[str], fila: dict[str, str], fecha: str
) -> str:
    """``INSERT`` de una fila del CSV con ``fecha_alerta_utc`` resuelta por SQL."""

    valores = ", ".join(
        fecha if columna == "fecha_alerta_utc" else _literal(fila[columna])
        for columna in columnas
    )
    return f"insert into public.{tabla} ({', '.join(columnas)}) values ({valores});"


def _insertar_decision(
    alerta_id: str,
    decision: str,
    aeropuerto: str,
    motivo: str | None,
    clave: str,
) -> str:
    """Decisión humana con la forma de ``011``; ``decidido_en`` lo pone el trigger."""

    valores = ", ".join(
        [
            _literal(alerta_id),
            _literal(decision),
            _literal(ACTOR),
            _literal(aeropuerto),
            _literal(motivo),
            "false",
            _literal(f"panel:prueba:{alerta_id}"),
            _literal(clave),
            _literal(HUELLA),
        ]
    )
    return (
        "insert into public.decision_alerta (alerta_id, decision, actor_sub, "
        "aeropuerto, motivo, riesgo_mostrado, idempotencia_alcance, "
        f"clave_idempotencia, huella_peticion) values ({valores});"
    )


def _sql_escenario(entradas: tuple[tuple[Any, ...], ...]) -> str:
    """Escenario en **una** transacción: la espera de cada decisión es exacta."""

    lineas = ["begin;"]
    for indice, entrada in enumerate(entradas):
        (
            alerta_id,
            caso_id,
            alerta_base,
            aeropuerto,
            tipo_alerta,
            minutos,
            decision,
            motivo,
        ) = entrada
        base = next(
            fila for fila in rampa.ALERTAS if fila["alerta_id"] == alerta_base
        )
        caso = next(
            fila for fila in rampa.CASOS if fila["caso_id"] == base["caso_id"]
        )
        signo = "-" if minutos >= 0 else "+"
        fecha = f"(now() {signo} interval '{abs(minutos)} minutes')"
        caso_nuevo = dict(
            caso,
            caso_id=caso_id,
            aeropuerto=aeropuerto,
            tipo_alerta=tipo_alerta,
        )
        alerta_nueva = dict(
            base,
            alerta_id=alerta_id,
            caso_id=caso_id,
            aeropuerto=aeropuerto,
            tipo_alerta=tipo_alerta,
        )
        lineas.append(
            _insertar_con_fecha(
                "caso_busqueda", rampa.CASOS_COLUMNAS, caso_nuevo, fecha
            )
        )
        lineas.append(
            _insertar_con_fecha("alerta", rampa.ALERTAS_COLUMNAS, alerta_nueva, fecha)
        )
        lineas.append(
            _insertar_decision(alerta_id, decision, aeropuerto, motivo, CLAVES[indice])
        )
    lineas.append("commit;")
    return "\n".join(lineas)


def _aplicar(pg: Any, base: str, migracion: str = MIGRACION) -> None:
    resultado = pg.psql(archivo=f"/migraciones/{migracion}", base=base)
    if resultado.codigo != 0:
        raise RuntimeError(
            f"la migración {migracion} falló en {base}: {resultado.error.strip()}"
        )


def _base_con(pg: Any, prefijo: str, migraciones: tuple[str, ...]) -> str:
    """Base nueva con las migraciones indicadas, aplicadas en orden."""

    nombre = f"{prefijo}_{uuid.uuid4().hex[:8]}"
    creada = pg.crear_base(nombre)
    if creada.codigo != 0:
        raise RuntimeError(f"no se creó la base {nombre}: {creada.error.strip()}")
    for migracion in migraciones:
        _aplicar(pg, nombre, migracion)
    return nombre


def preparar(pg: Any) -> None:
    """Escenario del corte, ``011`` y las decisiones sintéticas de la unidad."""

    rampa.preparar(pg)
    _aplicar(pg, BASE)
    # Copia del escenario **antes** de sembrar: la base incoherente necesita
    # las filas de ``datasets/`` y arrancar sin decisiones.
    copia = pg.psql(f"create database {BASE_FUTURO} template {BASE};")
    if copia.codigo != 0:
        raise RuntimeError(
            f"no se copió el escenario a {BASE_FUTURO}: {copia.error.strip()}"
        )
    escenario = pg.psql(_sql_escenario(ESCENARIO), base=BASE)
    if escenario.codigo != 0:
        raise RuntimeError(
            f"el escenario de decisiones no se cargó: {escenario.error.strip()}"
        )
    incoherente = pg.psql(_sql_escenario(ESCENARIO_FUTURO), base=BASE_FUTURO)
    if incoherente.codigo != 0:
        raise RuntimeError(
            f"el escenario incoherente no se cargó: {incoherente.error.strip()}"
        )


def crear_base_vacia(pg: Any) -> str:
    """Base con ``001``–``003`` y ``011``: la tabla existe y no tiene filas."""

    return _base_con(pg, "latam_panel_vacia", (*MIGRACIONES_CORTE, MIGRACION))


def crear_base_sin_decision(pg: Any) -> str:
    """Base **sin** ``011``: la auditoría de decisiones no está instalada."""

    return _base_con(pg, "latam_panel_sin_decision", MIGRACIONES_CORTE)


def contar_decisiones(pg: Any, base: str = BASE) -> int:
    """Filas de auditoría en la base indicada (contraste del agregado)."""

    return int(pg.escalar("select count(*) from public.decision_alerta", base=base))


__all__ = [
    "ACTOR",
    "BASE",
    "BASE_FUTURO",
    "BASE_SIN_DECISION",
    "BASE_VACIA",
    "CLAVES",
    "ESCENARIO",
    "ESCENARIO_FUTURO",
    "HUELLA",
    "LOGIN",
    "MIGRACION",
    "MIGRACIONES_CORTE",
    "MOTIVO_SEMILLA",
    "PostgresLocal",
    "autenticacion",
    "cabecera",
    "contar_decisiones",
    "crear_app",
    "crear_base_sin_decision",
    "crear_base_vacia",
    "preparar",
    "rampa",
    "token",
]
