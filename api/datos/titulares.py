#!/usr/bin/env python3
"""Asignación del titular de unas pocas maletas de la demostración (T28 · S8).

Norma: ``AGENT.md`` §8 (``pasajero`` solo ve los equipajes con
``pasajero_id = sub``) y ``api/datos/APLICACION.md`` §5.0 (el rol y el
aeropuerto salen **solo** de ``app_metadata``). La semilla se importa con
``pasajero_id`` nulo **a propósito**: el alcance del pasajero se fija asignando
el titular, no adivinándolo desde los CSV.

Qué hace y qué no:

- Asigna ``public.equipaje.pasajero_id`` para una lista corta y explícita de
  maletas (por omisión ``BAG-000040`` y otras dos) a la cuenta que se indique
  por ``--correo`` o por ``--sub``. Es la **única** columna que escribe.
- Es idempotente: si la maleta ya pertenece a ese ``sub`` informa
  ``sin_cambios`` y no reescribe nada.
- Se niega a tocar más de :data:`MAXIMO_EQUIPAJES` maletas en una corrida y, si
  alguna no existe, aborta **antes** de escribir la primera.
- Verifica que el ``sub`` sea un usuario real del Auth Admin (``GET
  /auth/v1/admin/users/{sub}``) y **nunca crea usuarios**.
- ``--seco`` imprime el plan sin red y sin base.
- La conexión se lee solo de ``TITULAR_DSN`` (rol confiable: dueño de las
  migraciones o miembro de ``service_role``; ``api_app`` no puede escribir esta
  columna), nunca por argumentos y nunca se imprime.

Uso (lo ejecuta una persona, no el servicio)::

    export TITULAR_DSN='<dsn del rol confiable>'
    export SUPABASE_URL='https://<ref>.supabase.co'
    export SUPABASE_SERVICE_KEY='<clave de servicio>'

    python api/datos/titulares.py --correo ana.torres@gmail.com --seco
    python api/datos/titulares.py --correo ana.torres@gmail.com
    python api/datos/titulares.py --sub <uuid> --equipaje BAG-000040
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from dataclasses import dataclass
from typing import Mapping, Protocol, Sequence

import usuarios

SEPARADOR = usuarios.SEPARADOR

#: Variable del DSN del rol confiable. Nunca se acepta por ``argv``.
VARIABLE_DSN = "TITULAR_DSN"

#: Lista corta por omisión: tres maletas reales de ``datasets/base/equipajes.csv``.
EQUIPAJES_POR_OMISION = ("BAG-000040", "BAG-000317", "BAG-000742")
MAXIMO_EQUIPAJES = 10
FORMATO_EQUIPAJE = re.compile(r"^BAG-[0-9]{6}$")


class ErrorTitulares(Exception):
    """Fallo de entorno, de red o de base: mensaje saneado."""


class ErrorArgumentos(Exception):
    """Argumento inválido: no se ejecuta nada (código 2)."""


class Repositorio(Protocol):
    """Lo único que este comando toca de ``public.equipaje``."""

    def existe(self, equipaje_id: str) -> bool:
        ...

    def pasajero(self, equipaje_id: str) -> str | None:
        ...

    def asignar(self, equipaje_id: str, sub: str) -> None:
        ...


@dataclass(frozen=True)
class Cambio:
    accion: str
    equipaje_id: str
    sub: str


class RepositorioSQL:
    """Repositorio real: una transacción y solo ``pasajero_id``."""

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conexion = None

    def __enter__(self) -> "RepositorioSQL":
        try:
            import psycopg
        except ImportError:
            raise ErrorTitulares(
                "falta psycopg 3 en este entorno: use el entorno local del "
                "proyecto (api/datos/README.md)"
            ) from None
        try:
            self._conexion = psycopg.connect(self._dsn, connect_timeout=10)
        except psycopg.Error:
            raise ErrorTitulares(
                f"no se pudo conectar para asignar titulares; revise {VARIABLE_DSN} "
                "(no se imprime)"
            ) from None
        return self

    def __exit__(self, tipo, valor, traza) -> None:
        if self._conexion is None:
            return
        if tipo is None:
            self._conexion.commit()
        else:
            self._conexion.rollback()
        self._conexion.close()

    def existe(self, equipaje_id: str) -> bool:
        with self._conexion.cursor() as cursor:
            cursor.execute(
                "select 1 from public.equipaje where equipaje_id = %s",
                (equipaje_id,),
            )
            return cursor.fetchone() is not None

    def pasajero(self, equipaje_id: str) -> str | None:
        with self._conexion.cursor() as cursor:
            cursor.execute(
                "select pasajero_id::text from public.equipaje where equipaje_id = %s",
                (equipaje_id,),
            )
            fila = cursor.fetchone()
            return fila[0] if fila else None

    def asignar(self, equipaje_id: str, sub: str) -> None:
        with self._conexion.cursor() as cursor:
            cursor.execute(
                "update public.equipaje set pasajero_id = %s where equipaje_id = %s",
                (sub, equipaje_id),
            )


def dsn_desde_entorno(entorno: Mapping[str, str]) -> str:
    dsn = str(entorno.get(VARIABLE_DSN, "")).strip()
    if not dsn:
        raise ErrorTitulares(
            f"falta {VARIABLE_DSN}: expórtelo en el entorno de la persona que "
            "opera; nunca se acepta por argumentos ni se imprime"
        )
    return dsn


# ---------------------------------------------------------------------------
# Validación y operación
# ---------------------------------------------------------------------------
def maletas_de(argumentos: argparse.Namespace) -> tuple[str, ...]:
    """Deduce la lista, valida el formato y aplica el tope de la corrida."""
    crudas = argumentos.equipaje or list(EQUIPAJES_POR_OMISION)
    vistas: dict[str, None] = {}
    for cruda in crudas:
        equipaje = cruda.strip().upper()
        if not FORMATO_EQUIPAJE.match(equipaje):
            raise ErrorArgumentos(
                f"código de equipaje inválido: {cruda!r} (formato BAG-NNNNNN)"
            )
        vistas.setdefault(equipaje, None)
    maletas = tuple(vistas)
    if len(maletas) > MAXIMO_EQUIPAJES:
        raise ErrorArgumentos(
            f"esta corrida tocaría {len(maletas)} maletas: el máximo son diez "
            f"({MAXIMO_EQUIPAJES}); divida la asignación en corridas explícitas"
        )
    return maletas


def titular_de(argumentos: argparse.Namespace) -> tuple[str | None, str | None]:
    if argumentos.correo and argumentos.sub:
        raise ErrorArgumentos("indique --correo o --sub, no ambos")
    if argumentos.correo:
        return usuarios.correo_normalizado(argumentos.correo), None
    if argumentos.sub:
        try:
            return None, str(uuid.UUID(argumentos.sub.strip()))
        except ValueError:
            raise ErrorArgumentos("--sub debe ser el uuid del JWT (sub)") from None
    raise ErrorArgumentos("indique el titular con --correo o con --sub")


def resolver_sub(cliente: usuarios.ClienteUsuarios, correo: str | None,
                 sub: str | None) -> str:
    """Resuelve y verifica el usuario en Auth; nunca lo crea."""
    if sub is not None:
        usuario = cliente.obtener(sub)
        return str(usuario.get("id", sub))
    usuario = cliente.buscar(correo or "")
    if usuario is None:
        raise ErrorTitulares(
            f"no existe en Auth el correo {correo}: este comando no crea usuarios"
        )
    resuelto = str(usuario.get("id", ""))
    if not resuelto:
        raise ErrorTitulares(f"Auth devolvió un usuario sin id para {correo}")
    return resuelto


def plan(correo: str | None, sub: str | None, maletas: Sequence[str]) -> int:
    titular = f"sub={sub}" if sub is not None else f"correo={correo}"
    print(SEPARADOR.join((
        "plan", "titular", titular, f"equipajes={len(maletas)}", "estado=seco",
    )))
    for equipaje in maletas:
        print(SEPARADOR.join(("plan", "equipaje", equipaje)))
    return 0


def asignar(cliente: usuarios.ClienteUsuarios, repositorio: Repositorio,
            correo: str | None, sub: str | None,
            maletas: Sequence[str]) -> int:
    resuelto = resolver_sub(cliente, correo, sub)
    faltantes = [equipaje for equipaje in maletas if not repositorio.existe(equipaje)]
    if faltantes:
        raise ErrorTitulares(
            "no existe(n) en public.equipaje: " + ", ".join(faltantes)
        )
    print(SEPARADOR.join((
        "resuelto", f"correo={correo}" if correo else f"sub={resuelto}",
        f"sub={resuelto}",
    )))
    cambios: list[Cambio] = []
    for equipaje in maletas:
        if repositorio.pasajero(equipaje) == resuelto:
            cambios.append(Cambio("sin_cambios", equipaje, resuelto))
            continue
        repositorio.asignar(equipaje, resuelto)
        cambios.append(Cambio("asignado", equipaje, resuelto))
    for cambio in cambios:
        print(SEPARADOR.join((
            cambio.accion, cambio.equipaje_id, f"pasajero_id={cambio.sub}",
        )))
    asignados = sum(1 for cambio in cambios if cambio.accion == "asignado")
    print(SEPARADOR.join((
        "resumen", f"equipajes={len(maletas)}", f"asignados={asignados}",
        f"sin_cambios={len(maletas) - asignados}", "estado=ok",
    )))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="titulares.py",
        description=(
            "Asigna equipaje.pasajero_id a una cuenta real de Supabase Auth para "
            "una lista corta de maletas. No crea usuarios ni toca otras columnas."
        ),
        epilog=(
            f"El DSN se lee solo de {VARIABLE_DSN} y la clave de servicio solo de "
            f"{usuarios.VARIABLE_URL}/{usuarios.VARIABLE_CLAVE}."
        ),
    )
    parser.add_argument("--correo", help="correo de la cuenta titular")
    parser.add_argument("--sub", help="sub (uuid) del JWT de la cuenta titular")
    parser.add_argument(
        "--equipaje", action="append", metavar="BAG-NNNNNN",
        help=(
            "maleta a asignar; repita la bandera por maleta (máximo diez). "
            f"Por omisión: {', '.join(EQUIPAJES_POR_OMISION)}"
        ),
    )
    parser.add_argument(
        "--seco", action="store_true",
        help="imprime el plan; no escribe, no conecta y no exige claves",
    )
    return parser


def main(argv: list[str] | None = None, *,
         transporte: usuarios.Transporte | None = None,
         repositorio: Repositorio | None = None,
         entorno: Mapping[str, str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    ambiente = dict(os.environ if entorno is None else entorno)
    try:
        maletas = maletas_de(argumentos)
        correo, sub = titular_de(argumentos)
        if argumentos.seco:
            return plan(correo, sub, maletas)
        cliente = usuarios.ClienteUsuarios(
            transporte if transporte is not None
            else usuarios.construir_transporte(ambiente)
        )
        if repositorio is not None:
            return asignar(cliente, repositorio, correo, sub, maletas)
        with RepositorioSQL(dsn_desde_entorno(ambiente)) as repositorio_sql:
            return asignar(cliente, repositorio_sql, correo, sub, maletas)
    except ErrorArgumentos as exc:
        print(f"error{SEPARADOR}{usuarios.sanear(str(exc))}", file=sys.stderr)
        return 2
    except ErrorTitulares as exc:
        print(f"error{SEPARADOR}{usuarios.sanear(str(exc))}", file=sys.stderr)
        return 1
    except (usuarios.ErrorUsuarios, usuarios.ErrorArgumentos) as exc:
        secretos = [ambiente.get(usuarios.VARIABLE_CLAVE, "")]
        print(f"error{SEPARADOR}{usuarios.sanear(str(exc), secretos)}",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
