#!/usr/bin/env python3
"""Aprovisionamiento de las identidades de la demostración (T28 · S8).

Norma: ``AGENT.md`` §8 (los claims de autorización salen **solo** de
``app_metadata.rol`` y ``app_metadata.aeropuerto``; nunca de ``user_metadata``,
que el usuario puede editar) y el catálogo de roles de §2
(``pasajero``/``operador``/``presentador``). El runbook operativo de esta
herramienta es ``api/datos/USUARIOS.md``.

Qué hace esta unidad y qué no:

- Habla con el **Auth Admin API** de Supabase (``/auth/v1/admin/users``) usando
  ``SUPABASE_URL`` y ``SUPABASE_SERVICE_KEY``, leídas **solo** del entorno. No
  hay bandera que acepte la URL ni la clave y nunca se escriben en un archivo.
- La contraseña se lee también del entorno, de la variable que nombra
  ``--contrasena-env``; jamás viaja por ``argv``.
- Escribe el rol y, cuando el rol lo tiene, el aeropuerto del catálogo
  ``SCL``/``LIM`` en ``app_metadata``. Nunca escribe ``user_metadata``.
- Se niega a correr si la clave parece la **clave pública** del proyecto
  (``sb_publishable_…`` o un JWT con ``role=anon``): administrar usuarios con
  la clave del navegador no funciona y confundirlas es un fallo de seguridad.
- Sanea todo error: no repite la clave, la contraseña ni el cuerpo completo de
  la respuesta del Auth Admin.

Subcomandos y modos:

- ``crear --correo … --rol … [--aeropuerto SCL|LIM]``: alta nueva; si el
  correo ya existe, falla y sugiere ``actualizar``;
- ``actualizar --correo … --rol … [--aeropuerto …]``: reescribe solo
  ``app_metadata``; no crea usuarios ni toca contraseñas;
- ``listar``: correo, ``rol`` y ``aeropuerto`` de ``app_metadata``;
- ``eliminar --correo …`` (repetible): borra las cuentas antes de una demo
  pública; un correo inexistente se informa y no es un error;
- ``--sembrar``: crea o actualiza, de forma **idempotente**, las cinco cuentas
  de demostración documentadas en ``api/datos/USUARIOS.md``;
- ``--seco``: imprime el plan, no escribe, no abre conexión y no exige claves.

Registro de operadores (``014_operador_asignacion.sql``):

- Cada alta, corrección o borrado **sincroniza** ``public.operador`` para que el
  despacho automático sepa quién puede recibir alertas y de qué aeropuerto. Un
  ``operador`` queda registrado activo; ``pasajero`` y ``presentador`` **nunca**
  se registran (si el ``sub`` tenía fila, se retira con ``activo = false``, sin
  borrarla).
- La escritura la hace ``public.registrar_operador(...)``, no SQL de tabla: es la
  única vía del registro y la valida el motor. La conexión se lee solo de
  ``TITULAR_DSN`` (rol confiable: dueño de las migraciones o miembro de
  ``service_role``) y nunca se imprime ni se acepta por argumentos.
- Sin ``TITULAR_DSN`` la corrida de Auth sigue funcionando y **avisa** por la
  salida de error que el registro no se actualizó.

Uso (la persona ejecuta, nunca el servicio)::

    export SUPABASE_URL='https://<ref>.supabase.co'
    export SUPABASE_SERVICE_KEY='<clave de servicio>'
    export LATAM_CLAVE_DEMO='<clave de la demo>'
    export TITULAR_DSN='<dsn del rol confiable>'   # solo para el registro

    python api/datos/usuarios.py --sembrar --seco --contrasena-env LATAM_CLAVE_DEMO
    python api/datos/usuarios.py --sembrar --contrasena-env LATAM_CLAVE_DEMO
    python api/datos/usuarios.py --contrasena-env LATAM_CLAVE_DEMO crear \
        --correo ana.torres@gmail.com --rol pasajero
    python api/datos/usuarios.py actualizar --correo c.ramos@latamairlines.test \
        --rol operador --aeropuerto SCL
    python api/datos/usuarios.py listar
    python api/datos/usuarios.py eliminar --correo ana.torres@gmail.com
"""

from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Iterable, Mapping, Protocol, Sequence

SEPARADOR = " | "

#: Variables de entorno. Se leen solo de aquí y nunca se imprimen.
VARIABLE_URL = "SUPABASE_URL"
VARIABLE_CLAVE = "SUPABASE_SERVICE_KEY"

#: DSN del rol confiable para ``public.operador``. Es el mismo nombre que usa
#: ``api/datos/titulares.py``: el registro vive en la base del piloto y lo escribe
#: el rol confiable (dueño de las migraciones o miembro de ``service_role``),
#: nunca el login del API (``api/datos/APLICACION.md`` §0.2).
VARIABLE_DSN = "TITULAR_DSN"

#: Catálogo de roles de ``AGENT.md`` §2 y aeropuertos de su vocabulario.
ROLES = ("pasajero", "operador", "presentador")
ROLES_CON_AEROPUERTO = ("operador",)
AEROPUERTOS = ("SCL", "LIM")

LARGO_MINIMO_CLAVE = 8
TIEMPO_MAXIMO_SEGUNDOS = 15
PAGINA_USUARIOS = 1000
MAXIMO_PAGINAS = 20

PREFIJO_CLAVE_PUBLICA = "sb_publishable_"
ROLES_PUBLICOS = frozenset({"anon", "publishable"})
CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NOMBRE_VARIABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ErrorUsuarios(Exception):
    """Fallo de entorno o del Auth Admin: mensaje ya saneado."""


class ErrorArgumentos(Exception):
    """Argumento inválido: no se ejecuta nada (código 2)."""


@dataclass(frozen=True)
class CuentaDemo:
    correo: str
    rol: str
    aeropuerto: str | None = None


#: Las cinco cuentas de ``api/datos/USUARIOS.md``. Los pasajeros usan un buzón
#: personal (``gmail.com``), que es lo que un pasajero tendría; los roles de la
#: aerolínea usan ``latamairlines.test``, nombre bajo la TLD reservada ``.test``
#: (RFC 2606/6761) que nadie puede registrar, de modo que no se suplanta el
#: dominio real de la aerolínea. Aun así, con direcciones plausibles el envío de
#: correo de Auth debe quedar desactivado: el buzón puede ser de una persona real.
CUENTAS_DEMO = (
    CuentaDemo("ana.torres@gmail.com", "pasajero"),
    CuentaDemo("luis.mendoza@gmail.com", "pasajero"),
    CuentaDemo("c.ramos@latamairlines.test", "operador", "SCL"),
    CuentaDemo("j.quispe@latamairlines.test", "operador", "LIM"),
    CuentaDemo("presentacion@latamairlines.test", "presentador"),
)


@dataclass(frozen=True)
class Respuesta:
    codigo: int
    datos: object


@dataclass(frozen=True)
class Resultado:
    accion: str
    correo: str
    sub: str
    rol: str
    aeropuerto: str | None


class Transporte(Protocol):
    def solicitar(self, metodo: str, ruta: str, *, cuerpo=None, consulta=None) -> Respuesta:
        ...


class Registro(Protocol):
    """Lo único que estas herramientas tocan del registro de operadores."""

    def sincronizar(self, sub: str, aeropuerto: str | None, activo: bool) -> str:
        ...


# ---------------------------------------------------------------------------
# Saneado
# ---------------------------------------------------------------------------
def sanear(texto: str, secretos: Iterable[str] = ()) -> str:
    """Una línea, sin los secretos conocidos y con tope de longitud."""
    limpio = " ".join(str(texto).split())
    for secreto in secretos:
        if secreto and len(secreto) >= 4:
            limpio = limpio.replace(secreto, "[oculto]")
    return limpio[:400]


def _motivo(crudo: bytes, secretos: Sequence[str]) -> str:
    """Extrae solo campos conocidos del error; nunca repite el cuerpo completo."""
    try:
        datos = json.loads(crudo.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "sin detalle"
    if not isinstance(datos, dict):
        return "sin detalle"
    partes = []
    for campo in ("error_code", "code", "msg", "message", "error_description"):
        valor = datos.get(campo)
        if isinstance(valor, str) and valor.strip():
            partes.append(f"{campo}={valor.strip()}")
    if not partes:
        return "sin detalle"
    return sanear(" / ".join(partes), secretos)


# ---------------------------------------------------------------------------
# Guardia de clave y transporte real
# ---------------------------------------------------------------------------
def _carga_jwt(valor: str) -> dict | None:
    partes = valor.split(".")
    if len(partes) != 3:
        return None
    relleno = "=" * (-len(partes[1]) % 4)
    try:
        crudo = base64.urlsafe_b64decode(partes[1] + relleno)
        carga = json.loads(crudo.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    return carga if isinstance(carga, dict) else None


def es_clave_publica_anonima(clave: str) -> bool:
    """True si la clave es la publicable/anon del proyecto, no una de servicio."""
    valor = clave.strip()
    if valor.startswith(PREFIJO_CLAVE_PUBLICA):
        return True
    carga = _carga_jwt(valor)
    if carga is None:
        return False
    return str(carga.get("role", "")).strip().lower() in ROLES_PUBLICOS


class TransporteAdmin:
    """Cliente mínimo del Auth Admin API con errores saneados."""

    def __init__(self, url_base: str, clave: str, *, abrir=None, secretos: Iterable[str] = ()):
        self.url_base = url_base.strip().rstrip("/")
        self.clave = clave.strip()
        self._abrir = abrir or urllib.request.urlopen
        self._secretos = tuple(secreto for secreto in secretos if secreto)

    def solicitar(self, metodo: str, ruta: str, *, cuerpo=None, consulta=None) -> Respuesta:
        url = self.url_base + ruta
        if consulta:
            url += "?" + urllib.parse.urlencode(consulta)
        datos = None
        if cuerpo is not None:
            datos = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
        peticion = urllib.request.Request(url, data=datos, method=metodo)
        peticion.add_header("apikey", self.clave)
        peticion.add_header("Authorization", f"Bearer {self.clave}")
        peticion.add_header("Accept", "application/json")
        if datos is not None:
            peticion.add_header("Content-Type", "application/json")
        secretos = (self.clave, *self._secretos)
        try:
            with self._abrir(peticion, timeout=TIEMPO_MAXIMO_SEGUNDOS) as respuesta:
                return Respuesta(respuesta.status, self._leer(respuesta.read()))
        except urllib.error.HTTPError as exc:
            return Respuesta(exc.code, {"motivo": _motivo(exc.read(), secretos)})
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ErrorUsuarios(sanear(
                f"no se pudo contactar el Auth Admin de Supabase ({exc.__class__.__name__}); "
                f"revise la red y {VARIABLE_URL}",
                secretos,
            )) from None

    @staticmethod
    def _leer(crudo: bytes) -> object:
        try:
            return json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}


def construir_transporte(entorno: Mapping[str, str], *,
                         secretos: Iterable[str] = ()) -> TransporteAdmin:
    """Transporte real; exige entorno válido y rechaza la clave pública."""
    clave = str(entorno.get(VARIABLE_CLAVE, "")).strip()
    url = str(entorno.get(VARIABLE_URL, "")).strip()
    if not clave:
        raise ErrorUsuarios(
            f"falta {VARIABLE_CLAVE}: expórtela en el entorno de la persona que "
            "opera; nunca se acepta por argumentos ni se escribe en un archivo"
        )
    if es_clave_publica_anonima(clave):
        raise ErrorUsuarios(
            f"{VARIABLE_CLAVE} parece la clave pública (publishable/anon) del "
            "proyecto: se rechaza para no administrar identidades con una clave "
            "sin privilegios"
        )
    if not url:
        raise ErrorUsuarios(
            f"falta {VARIABLE_URL}: expórtela en el entorno de la persona que opera"
        )
    if not url.lower().startswith("https://"):
        raise ErrorUsuarios(
            f"{VARIABLE_URL} debe ser el origen https del proyecto Supabase"
        )
    return TransporteAdmin(url, clave, secretos=secretos)


# ---------------------------------------------------------------------------
# Registro de operadores (public.operador, 014_operador_asignacion.sql)
# ---------------------------------------------------------------------------
def dsn_desde_entorno(entorno: Mapping[str, str]) -> str | None:
    """DSN del rol confiable, o ``None`` si no se configuró.

    Sin DSN la herramienta sigue aprovisionando identidades en Auth, pero no
    puede sincronizar ``public.operador``: el llamador decide si eso es un aviso
    (corrida normal) o nada (``--seco``).
    """
    return str(entorno.get(VARIABLE_DSN, "")).strip() or None


class RegistroSQL:
    """Registro real: una llamada a ``public.registrar_operador(...)`` por cuenta.

    No escribe SQL de tabla: la única vía del registro es esa función
    ``security definer``, que valida la identidad confiable, el catálogo de
    aeropuertos y que un rol que no es operador nunca quede registrado.
    """

    def __init__(self, dsn: str, *, conectar=None):
        self._dsn = dsn
        self._conectar = conectar
        self._conexion = None

    def __enter__(self) -> "RegistroSQL":
        return self

    def __exit__(self, tipo, valor, traza) -> bool:
        self.cerrar(error=tipo is not None)
        return False

    def _abrir(self):
        if self._conexion is not None:
            return self._conexion
        conectar = self._conectar
        if conectar is None:
            try:
                import psycopg
            except ImportError:
                raise ErrorUsuarios(
                    "falta psycopg 3 en este entorno: use el entorno local del "
                    "proyecto (api/datos/README.md)"
                ) from None
            conectar = lambda dsn: psycopg.connect(dsn, connect_timeout=10)  # noqa: E731
        try:
            self._conexion = conectar(self._dsn)
        except ErrorUsuarios:
            raise
        except Exception:  # noqa: BLE001 - nunca se repite el DSN
            raise ErrorUsuarios(
                "no se pudo conectar para el registro de operadores; revise "
                f"{VARIABLE_DSN} (no se imprime)"
            ) from None
        return self._conexion

    def sincronizar(self, sub: str, aeropuerto: str | None, activo: bool) -> str:
        conexion = self._abrir()
        try:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "select public.registrar_operador(%s::uuid, %s, %s)",
                    (sub, aeropuerto, bool(activo)),
                )
                fila = cursor.fetchone()
        except ErrorUsuarios:
            raise
        except Exception:  # noqa: BLE001 - mensaje saneado y sin el DSN
            raise ErrorUsuarios(
                "el registro de operadores rechazó la escritura; revise que las "
                f"migraciones estén aplicadas y que {VARIABLE_DSN} sea el rol "
                "confiable"
            ) from None
        return str(fila[0]) if fila else "sin_cambios"

    def cerrar(self, *, error: bool = False) -> None:
        if self._conexion is None:
            return
        try:
            if error:
                self._conexion.rollback()
            else:
                self._conexion.commit()
        finally:
            self._conexion.close()


@contextlib.contextmanager
def registro_abierto(registro: Registro | None, entorno: Mapping[str, str],
                     seco: bool):
    """Entrega el registro a usar: el inyectado, uno SQL o ``None``.

    ``--seco`` no abre conexión ni pide DSN; sin ``TITULAR_DSN`` tampoco hay
    registro (el llamador avisa y la corrida de Auth sigue).
    """
    if seco:
        yield None
        return
    if registro is not None:
        yield registro
        return
    dsn = dsn_desde_entorno(entorno)
    if dsn is None:
        yield None
        return
    with RegistroSQL(dsn) as registro_sql:
        yield registro_sql


# ---------------------------------------------------------------------------
# Reglas de metadatos
# ---------------------------------------------------------------------------
def metadatos(rol: str, aeropuerto: str | None) -> dict:
    """Metadatos canónicos: el aeropuerto existe solo para los roles que lo tienen."""
    if rol not in ROLES:
        raise ErrorArgumentos(
            f"rol inválido: use uno del catálogo {', '.join(ROLES)}"
        )
    if rol in ROLES_CON_AEROPUERTO:
        if aeropuerto not in AEROPUERTOS:
            raise ErrorArgumentos(
                f"el rol {rol} exige --aeropuerto con un valor del catálogo "
                f"{'/'.join(AEROPUERTOS)}"
            )
        return {"rol": rol, "aeropuerto": aeropuerto}
    if aeropuerto:
        raise ErrorArgumentos(f"el rol {rol} no lleva aeropuerto")
    return {"rol": rol}


def correo_normalizado(correo: str) -> str:
    valor = correo.strip().lower()
    if not CORREO.match(valor):
        raise ErrorArgumentos(f"correo inválido: {valor!r}")
    return valor


def cuerpo_alta(correo: str, contrasena: str, rol: str, aeropuerto: str | None) -> dict:
    """Cuerpo del alta. El rol viaja solo en ``app_metadata``; nunca en user_metadata."""
    if len(contrasena) < LARGO_MINIMO_CLAVE:
        raise ErrorArgumentos(
            f"la contraseña debe tener al menos {LARGO_MINIMO_CLAVE} caracteres"
        )
    return {
        "email": correo,
        "password": contrasena,
        "email_confirm": True,
        "app_metadata": metadatos(rol, aeropuerto),
    }


def metadatos_coinciden(actuales: object, esperados: dict) -> bool:
    if not isinstance(actuales, dict):
        return False
    if any(actuales.get(clave) != valor for clave, valor in esperados.items()):
        return False
    return "aeropuerto" in esperados or actuales.get("aeropuerto") in (None, "")


# ---------------------------------------------------------------------------
# Cliente del Auth Admin (reutilizado por los subcomandos y por --sembrar)
# ---------------------------------------------------------------------------
def _usuario(datos: object) -> dict:
    if isinstance(datos, dict) and isinstance(datos.get("user"), dict):
        return datos["user"]
    return datos if isinstance(datos, dict) else {}


class ClienteUsuarios:
    def __init__(self, transporte: Transporte):
        self.transporte = transporte

    def _ok(self, respuesta: Respuesta, contexto: str) -> object:
        if 200 <= respuesta.codigo < 300:
            return respuesta.datos
        motivo = ""
        if isinstance(respuesta.datos, dict):
            motivo = str(respuesta.datos.get("motivo", ""))
        if respuesta.codigo == 404:
            raise ErrorUsuarios(f"no existe en Auth {contexto}")
        raise ErrorUsuarios(
            f"Auth Admin respondió {respuesta.codigo} para {contexto}: "
            f"{motivo or 'sin detalle'}"
        )

    def usuarios(self) -> list[dict]:
        resultado: list[dict] = []
        for pagina in range(1, MAXIMO_PAGINAS + 1):
            respuesta = self.transporte.solicitar(
                "GET", "/auth/v1/admin/users",
                consulta={"page": pagina, "per_page": PAGINA_USUARIOS},
            )
            datos = self._ok(respuesta, "el listado de usuarios")
            pagina_usuarios = datos.get("users") if isinstance(datos, dict) else None
            if not isinstance(pagina_usuarios, list):
                raise ErrorUsuarios("Auth Admin devolvió un listado inesperado")
            resultado.extend(u for u in pagina_usuarios if isinstance(u, dict))
            if len(pagina_usuarios) < PAGINA_USUARIOS:
                break
        return resultado

    def buscar(self, correo: str) -> dict | None:
        objetivo = correo.strip().lower()
        for usuario in self.usuarios():
            if str(usuario.get("email", "")).strip().lower() == objetivo:
                return usuario
        return None

    def obtener(self, sub: str) -> dict:
        respuesta = self.transporte.solicitar("GET", f"/auth/v1/admin/users/{sub}")
        return _usuario(self._ok(respuesta, f"el usuario con sub={sub}"))

    def crear(self, correo: str, contrasena: str, rol: str,
              aeropuerto: str | None) -> dict:
        respuesta = self.transporte.solicitar(
            "POST", "/auth/v1/admin/users",
            cuerpo=cuerpo_alta(correo, contrasena, rol, aeropuerto),
        )
        return _usuario(self._ok(respuesta, f"el alta de {correo}"))

    def actualizar(self, sub: str, correo: str, rol: str,
                   aeropuerto: str | None) -> dict:
        respuesta = self.transporte.solicitar(
            "PUT", f"/auth/v1/admin/users/{sub}",
            cuerpo={"app_metadata": metadatos(rol, aeropuerto)},
        )
        return _usuario(self._ok(respuesta, f"la actualización de {correo}"))

    def eliminar(self, sub: str, correo: str) -> None:
        respuesta = self.transporte.solicitar("DELETE", f"/auth/v1/admin/users/{sub}")
        self._ok(respuesta, f"la eliminación de {correo}")


# ---------------------------------------------------------------------------
# Operaciones (las usan los subcomandos y --sembrar)
# ---------------------------------------------------------------------------
def _resultado(accion: str, correo: str, usuario: dict, rol: str,
               aeropuerto: str | None) -> Resultado:
    sub = str(usuario.get("id", ""))
    if not sub:
        raise ErrorUsuarios(f"Auth devolvió un usuario sin id para {correo}")
    return Resultado(accion, correo, sub, rol, aeropuerto)


def asegurar_cuenta(cliente: ClienteUsuarios, correo: str, rol: str,
                    aeropuerto: str | None, contrasena: str | None) -> Resultado:
    """Crea si falta, actualiza si los metadatos divergen, no toca si ya está."""
    esperados = metadatos(rol, aeropuerto)
    actual = cliente.buscar(correo)
    if actual is None:
        if contrasena is None:
            raise ErrorUsuarios(
                f"no existe {correo} en Auth: «actualizar» no crea usuarios; "
                "use «crear» o --sembrar"
            )
        return _resultado("creado", correo,
                          cliente.crear(correo, contrasena, rol, aeropuerto),
                          rol, aeropuerto)
    sub = str(actual.get("id", ""))
    if metadatos_coinciden(actual.get("app_metadata"), esperados):
        return _resultado("sin_cambios", correo, actual, rol, aeropuerto)
    return _resultado("actualizado", correo,
                      cliente.actualizar(sub, correo, rol, aeropuerto),
                      rol, aeropuerto)


def crear_cuenta(cliente: ClienteUsuarios, correo: str, rol: str,
                 aeropuerto: str | None, contrasena: str) -> Resultado:
    if cliente.buscar(correo) is not None:
        raise ErrorUsuarios(
            f"ya existe {correo} en Auth: use «actualizar» para cambiar su "
            "app_metadata o «eliminar» para recrearla"
        )
    return _resultado("creado", correo,
                      cliente.crear(correo, contrasena, rol, aeropuerto),
                      rol, aeropuerto)


def linea_resultado(resultado: Resultado) -> str:
    return SEPARADOR.join((
        resultado.accion,
        resultado.correo,
        f"sub={resultado.sub or '-'}",
        f"rol={resultado.rol}",
        f"aeropuerto={resultado.aeropuerto or '-'}",
    ))


def intencion_registro(rol: str) -> str:
    """Intención del registro para el plan de ``--seco`` (sin conexión)."""
    return "activo" if rol in ROLES_CON_AEROPUERTO else "retirado"


def linea_registro(accion: str, resultado: Resultado) -> str:
    activo = resultado.rol in ROLES_CON_AEROPUERTO
    return SEPARADOR.join((
        "registro",
        accion,
        f"sub={resultado.sub}",
        f"aeropuerto={resultado.aeropuerto or '-'}",
        f"activo={'true' if activo else 'false'}",
    ))


def sincronizar_registro(registro: Registro | None, resultado: Resultado) -> None:
    """Deja ``public.operador`` como la identidad lo exige; nunca para otro rol.

    Un ``operador`` queda registrado activo con su aeropuerto; cualquier otro rol
    solo puede retirar una fila previa (``activo = false``), nunca insertarla.
    """
    if registro is None:
        return
    activo = resultado.rol in ROLES_CON_AEROPUERTO
    accion = registro.sincronizar(
        resultado.sub,
        resultado.aeropuerto if activo else None,
        activo,
    )
    print(linea_registro(accion, resultado))


def linea_plan(accion: str, correo: str, rol: str, aeropuerto: str | None,
               registro: str | None = None) -> str:
    campos = ["plan", accion, correo, f"rol={rol}",
              f"aeropuerto={aeropuerto or '-'}"]
    if registro is not None:
        campos.append(f"registro={registro}")
    return SEPARADOR.join(campos)


def resumen(accion: str, resultados: Sequence[Resultado]) -> str:
    cuentas = {clave: sum(1 for r in resultados if r.accion == clave)
               for clave in ("creado", "actualizado", "sin_cambios")}
    return SEPARADOR.join((
        "resumen", accion, f"creados={cuentas['creado']}",
        f"actualizados={cuentas['actualizado']}",
        f"sin_cambios={cuentas['sin_cambios']}", "estado=ok",
    ))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parser_comun() -> argparse.ArgumentParser:
    """Banderas aceptadas antes o después del subcomando, sin pisar valores."""
    comun = argparse.ArgumentParser(add_help=False)
    comun.add_argument(
        "--seco", action="store_true", default=argparse.SUPPRESS,
        help="imprime el plan; no escribe, no conecta y no exige claves",
    )
    comun.add_argument(
        "--contrasena-env", metavar="VARIABLE", default=argparse.SUPPRESS,
        help="nombre de la variable de entorno con la contraseña (nunca por argv)",
    )
    return comun


def construir_parser() -> argparse.ArgumentParser:
    comun = _parser_comun()
    parser = argparse.ArgumentParser(
        prog="usuarios.py",
        parents=[comun],
        description=(
            "Crea, actualiza, lista y elimina las identidades de la demostración "
            "con el Auth Admin API de Supabase. Escribe rol y aeropuerto solo en "
            "app_metadata (AGENT.md §8)."
        ),
        epilog=(
            f"Variables: {VARIABLE_URL} y {VARIABLE_CLAVE}, solo del entorno; la "
            "contraseña, de la variable que nombre --contrasena-env; el registro "
            f"de operadores, de {VARIABLE_DSN} (rol confiable)."
        ),
    )
    parser.add_argument(
        "--sembrar", action="store_true",
        help=(
            "crea o actualiza, idempotente, las cinco cuentas de demostración "
            "documentadas en api/datos/USUARIOS.md"
        ),
    )
    subcomandos = parser.add_subparsers(dest="comando", metavar="comando")

    crear = subcomandos.add_parser(
        "crear", parents=[comun], help="crea una cuenta nueva")
    crear.add_argument("--correo", required=True, help="correo de la cuenta")
    crear.add_argument("--rol", required=True, metavar="ROL",
                       help=f"rol del catálogo de AGENT.md §2: {', '.join(ROLES)}")
    crear.add_argument("--aeropuerto", metavar="SCL|LIM",
                       help="SCL o LIM; solo el rol operador lo lleva")

    actualizar = subcomandos.add_parser(
        "actualizar", parents=[comun],
        help="reescribe app_metadata de una cuenta existente")
    actualizar.add_argument("--correo", required=True, help="correo de la cuenta")
    actualizar.add_argument("--rol", required=True, metavar="ROL",
                            help=f"rol del catálogo de AGENT.md §2: {', '.join(ROLES)}")
    actualizar.add_argument("--aeropuerto", metavar="SCL|LIM",
                            help="SCL o LIM; solo el rol operador lo lleva")

    subcomandos.add_parser(
        "listar", parents=[comun],
        help="muestra correo, rol y aeropuerto de app_metadata")

    eliminar = subcomandos.add_parser(
        "eliminar", parents=[comun],
        help="elimina cuentas antes de una demo pública (repetible)")
    eliminar.add_argument("--correo", action="append", required=True,
                          dest="correos", metavar="CORREO",
                          help="correo a eliminar; repita la bandera por cuenta")
    return parser


def leer_contrasena(entorno: Mapping[str, str], nombre: str, *,
                    exigir: bool) -> str:
    nombre = nombre.strip()
    if not NOMBRE_VARIABLE.match(nombre):
        raise ErrorArgumentos(
            "--contrasena-env debe ser el nombre de una variable de entorno "
            "válida (letras, dígitos y guion bajo)"
        )
    valor = entorno.get(nombre, "")
    if not valor:
        if exigir:
            raise ErrorUsuarios(
                f"falta la variable de entorno {nombre}: la contraseña se lee "
                "solo del entorno, nunca de los argumentos"
            )
        return ""
    if len(valor) < LARGO_MINIMO_CLAVE:
        raise ErrorArgumentos(
            f"la contraseña de {nombre} es demasiado corta: mínimo "
            f"{LARGO_MINIMO_CLAVE} caracteres"
        )
    return valor


def _cliente(transporte: Transporte | None, entorno: Mapping[str, str],
             contrasena: str, seco: bool) -> ClienteUsuarios | None:
    if seco:
        return None
    if transporte is None:
        transporte = construir_transporte(entorno, secretos=[contrasena])
    return ClienteUsuarios(transporte)


def _plegar(argumentos) -> tuple[bool, str | None]:
    return (
        bool(getattr(argumentos, "seco", False)),
        getattr(argumentos, "contrasena_env", None),
    )


def sembrar(cliente: ClienteUsuarios | None, contrasena: str, seco: bool,
            registro: Registro | None = None) -> int:
    if seco:
        print(SEPARADOR.join((
            "plan", "sembrar", f"cuentas={len(CUENTAS_DEMO)}", "estado=seco",
        )))
        for cuenta in CUENTAS_DEMO:
            print(linea_plan("crear_o_actualizar", cuenta.correo, cuenta.rol,
                             cuenta.aeropuerto, intencion_registro(cuenta.rol)))
        return 0
    if not contrasena:
        raise ErrorUsuarios(
            "--sembrar necesita --contrasena-env: la contraseña de las cuentas "
            "de demostración se lee solo del entorno"
        )
    assert cliente is not None
    resultados = [
        asegurar_cuenta(cliente, cuenta.correo, cuenta.rol, cuenta.aeropuerto,
                        contrasena)
        for cuenta in CUENTAS_DEMO
    ]
    for resultado in resultados:
        print(linea_resultado(resultado))
        sincronizar_registro(registro, resultado)
    print(resumen("sembrar", resultados))
    return 0


def listar(cliente: ClienteUsuarios | None, seco: bool) -> int:
    if seco:
        print(SEPARADOR.join(("plan", "listar", "estado=seco")))
        return 0
    assert cliente is not None
    usuarios_listados = cliente.usuarios()
    for usuario in sorted(usuarios_listados,
                          key=lambda u: str(u.get("email", "")).lower()):
        datos = usuario.get("app_metadata")
        datos = datos if isinstance(datos, dict) else {}
        print(SEPARADOR.join((
            "usuario",
            str(usuario.get("email", "")) or "-",
            f"rol={datos.get('rol', '-')}",
            f"aeropuerto={datos.get('aeropuerto') or '-'}",
        )))
    print(SEPARADOR.join((
        "resumen", "listar", f"usuarios={len(usuarios_listados)}", "estado=ok",
    )))
    return 0


def eliminar(cliente: ClienteUsuarios | None, correos: Sequence[str],
             seco: bool, registro: Registro | None = None) -> int:
    normalizados = [correo_normalizado(correo) for correo in correos]
    if seco:
        print(SEPARADOR.join((
            "plan", "eliminar", f"cuentas={len(normalizados)}", "estado=seco",
        )))
        for correo in normalizados:
            print(SEPARADOR.join(("plan", "eliminar", correo, "registro=retirado")))
        return 0
    assert cliente is not None
    eliminados = 0
    for correo in normalizados:
        actual = cliente.buscar(correo)
        if actual is None:
            print(SEPARADOR.join(("no_existe", correo)))
            continue
        sub = str(actual.get("id", ""))
        cliente.eliminar(sub, correo)
        eliminados += 1
        print(SEPARADOR.join(("eliminado", correo, f"sub={sub or '-'}")))
        # La cuenta ya no existe: el registro se retira (nunca se inserta).
        if registro is not None and sub:
            accion = registro.sincronizar(sub, None, False)
            print(SEPARADOR.join(("registro", accion, f"sub={sub}", "activo=false")))
    print(SEPARADOR.join((
        "resumen", "eliminar", f"eliminados={eliminados}",
        f"no_existe={len(normalizados) - eliminados}", "estado=ok",
    )))
    return 0


def _escribe(argumentos: argparse.Namespace) -> bool:
    """True si el comando puede escribir en Auth (y, por tanto, en el registro)."""
    return bool(argumentos.sembrar) or argumentos.comando in {
        "crear", "actualizar", "eliminar",
    }


def _despachar(argumentos: argparse.Namespace, ambiente: Mapping[str, str],
               contrasena: str, seco: bool, transporte: Transporte | None,
               registro: Registro | None) -> int:
    """Ejecuta el subcomando ya validado, con su cliente y su registro."""
    if argumentos.sembrar:
        if argumentos.comando is not None:
            raise ErrorArgumentos("--sembrar no se combina con un subcomando")
        cliente = _cliente(transporte, ambiente, contrasena, seco)
        return sembrar(cliente, contrasena, seco, registro)
    if argumentos.comando is None:
        raise ErrorArgumentos(
            "indique una acción: --sembrar, crear, actualizar, listar o eliminar"
        )
    cliente = _cliente(transporte, ambiente, contrasena, seco)
    if argumentos.comando == "listar":
        return listar(cliente, seco)
    if argumentos.comando == "eliminar":
        return eliminar(cliente, argumentos.correos, seco, registro)
    correo = correo_normalizado(argumentos.correo)
    rol, aeropuerto = argumentos.rol, argumentos.aeropuerto
    metadatos(rol, aeropuerto)  # valida antes de cualquier red
    if argumentos.comando == "crear":
        if seco:
            print(linea_plan("crear", correo, rol, aeropuerto,
                             intencion_registro(rol)))
            return 0
        if not contrasena:
            raise ErrorUsuarios(
                "«crear» necesita --contrasena-env: la contraseña se lee "
                "solo del entorno"
            )
        assert cliente is not None
        resultado = crear_cuenta(cliente, correo, rol, aeropuerto, contrasena)
        print(linea_resultado(resultado))
        sincronizar_registro(registro, resultado)
        return 0
    if seco:
        print(linea_plan("actualizar", correo, rol, aeropuerto,
                         intencion_registro(rol)))
        return 0
    assert cliente is not None
    resultado = asegurar_cuenta(cliente, correo, rol, aeropuerto, None)
    print(linea_resultado(resultado))
    sincronizar_registro(registro, resultado)
    return 0


def main(argv: list[str] | None = None, *, transporte: Transporte | None = None,
         entorno: Mapping[str, str] | None = None,
         registro: Registro | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    ambiente = dict(os.environ if entorno is None else entorno)
    seco, nombre_clave = _plegar(argumentos)
    contrasena = ""
    try:
        if nombre_clave is not None:
            contrasena = leer_contrasena(ambiente, nombre_clave, exigir=not seco)
        with registro_abierto(registro, ambiente, seco) as registro_activo:
            # Sin DSN la corrida de Auth sigue; el registro no se toca y se
            # avisa: un operador sin fila no recibiría alertas del despacho.
            if registro_activo is None and not seco and _escribe(argumentos):
                print(SEPARADOR.join((
                    "aviso", "registro", f"sin {VARIABLE_DSN}",
                    "el registro de public.operador no se actualizó",
                )), file=sys.stderr)
            return _despachar(argumentos, ambiente, contrasena, seco, transporte,
                              registro_activo)
    except ErrorArgumentos as exc:
        print(f"error{SEPARADOR}{sanear(str(exc))}", file=sys.stderr)
        return 2
    except ErrorUsuarios as exc:
        secreto = [ambiente.get(VARIABLE_CLAVE, ""), contrasena]
        print(f"error{SEPARADOR}{sanear(str(exc), secreto)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
