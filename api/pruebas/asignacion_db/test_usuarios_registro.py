#!/usr/bin/env python3
"""Pruebas del registro de operadores en el aprovisionamiento de identidades.

Cubren lo que esta unidad agrega a ``api/datos/usuarios.py`` (S8 · T30): el alta,
la corrección y el borrado de una cuenta **sincronizan** ``public.operador`` a
través de ``public.registrar_operador(...)`` con el DSN confiable
(``TITULAR_DSN``), de forma idempotente y consciente de ``--seco``:

- un ``operador`` con aeropuerto queda registrado activo;
- ``pasajero`` y ``presentador`` **nunca** se registran: si existía una fila del
  mismo ``sub``, se retira (``activo = false``), nunca se inserta;
- ``--seco`` no conecta ni escribe: imprime el plan con la intención del registro;
- sin ``TITULAR_DSN`` la corrida real sigue funcionando para Auth y **avisa** por
  la salida de error que el registro no se actualizó;
- la sentencia que ejecuta ``RegistroSQL`` es una llamada a la función SQL, nunca
  SQL de tabla escrito a mano.

Todo se prueba con un transporte del Auth Admin y un registro falsos: sin red,
sin base de datos y sin claves. Ejecución (sin dependencias externas)::

    python3 -m unittest discover -s api/pruebas/asignacion_db -v
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ / "api" / "datos"))

import usuarios  # noqa: E402  (ruta del proyecto insertada arriba)

CLAVE = "clave-de-prueba-local-123"
ENTORNO = {"CLAVE_DEMO": CLAVE}
DSN = "postgresql://rol-confiable:secreto@127.0.0.1:5432/piloto"

SUB_OPERADOR = "aaaaaaaa-1111-4111-8111-111111111111"
SUB_PASAJERO = "bbbbbbbb-1111-4111-8111-222222222222"

CORREO_OPERADOR = "c.ramos@latamairlines.test"
CORREO_PASAJERO = "ana.torres@gmail.com"
CORREO_PRESENTADOR = "presentacion@latamairlines.test"


def persona(sub: str, correo: str, metadatos: dict) -> dict:
    return {"id": sub, "email": correo, "app_metadata": dict(metadatos),
            "user_metadata": {}}


class TransporteFalso:
    """Auth Admin falso: solo las rutas que usa ``usuarios.py``."""

    def __init__(self, personas=None):
        self.personas = {p["id"]: p for p in (personas or [])}
        self.llamadas: list[tuple] = []
        self._siguiente = 0

    def _nuevo_id(self) -> str:
        self._siguiente += 1
        return f"dddddddd-1111-4111-8111-{self._siguiente:012d}"

    def solicitar(self, metodo: str, ruta: str, *, cuerpo=None, consulta=None):
        self.llamadas.append((metodo, ruta, cuerpo, consulta))
        if metodo == "GET" and ruta == "/auth/v1/admin/users":
            return usuarios.Respuesta(200, {"users": [dict(p) for p in self.personas.values()]})
        if metodo == "POST" and ruta == "/auth/v1/admin/users":
            creada = {
                "id": self._nuevo_id(),
                "email": cuerpo["email"],
                "app_metadata": dict(cuerpo.get("app_metadata") or {}),
                "user_metadata": {},
            }
            self.personas[creada["id"]] = creada
            return usuarios.Respuesta(200, {"user": dict(creada)})
        if ruta.startswith("/auth/v1/admin/users/"):
            sub = ruta.rsplit("/", 1)[1]
            if sub not in self.personas:
                return usuarios.Respuesta(404, {"motivo": "code=user_not_found"})
            if metodo == "GET":
                return usuarios.Respuesta(200, {"user": dict(self.personas[sub])})
            if metodo == "PUT":
                self.personas[sub]["app_metadata"] = dict(cuerpo.get("app_metadata") or {})
                return usuarios.Respuesta(200, {"user": dict(self.personas[sub])})
            if metodo == "DELETE":
                del self.personas[sub]
                return usuarios.Respuesta(200, {})
        raise AssertionError(f"llamada inesperada al transporte falso: {metodo} {ruta}")


class RegistroFalso:
    """Doble del registro: guarda (sub, aeropuerto, activo) y responde la acción."""

    def __init__(self):
        self.llamadas: list[tuple[str, str | None, bool]] = []

    def sincronizar(self, sub: str, aeropuerto: str | None, activo: bool) -> str:
        self.llamadas.append((sub, aeropuerto, activo))
        return "creado" if activo else "sin_cambios"


def ejecutar(funcion, argv, **kwargs):
    salida, error = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(error):
        codigo = funcion(argv, **kwargs)
    return codigo, salida.getvalue(), error.getvalue()


class PruebaRegistroAlCrear(unittest.TestCase):
    def test_un_operador_queda_registrado_activo(self):
        transporte = TransporteFalso()
        registro = RegistroFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo",
             CORREO_OPERADOR, "--rol", "operador", "--aeropuerto", "SCL"],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        sub = next(iter(transporte.personas))
        self.assertEqual(registro.llamadas, [(sub, "SCL", True)])
        self.assertIn("registro | creado |", salida)
        self.assertIn(f"sub={sub}", salida)

    def test_un_pasajero_nunca_se_registra_como_operador(self):
        transporte = TransporteFalso()
        registro = RegistroFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo",
             CORREO_PASAJERO, "--rol", "pasajero"],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        sub = next(iter(transporte.personas))
        self.assertEqual(registro.llamadas, [(sub, None, False)])

    def test_un_presentador_nunca_se_registra_como_operador(self):
        transporte = TransporteFalso()
        registro = RegistroFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo",
             CORREO_PRESENTADOR, "--rol", "presentador"],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual([llamada[2] for llamada in registro.llamadas], [False])


class PruebaRegistroAlActualizar(unittest.TestCase):
    def test_actualizar_sincroniza_el_registro(self):
        transporte = TransporteFalso(personas=[
            persona(SUB_PASAJERO, CORREO_PASAJERO, {"rol": "pasajero"}),
        ])
        registro = RegistroFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["actualizar", "--correo", CORREO_PASAJERO, "--rol", "operador",
             "--aeropuerto", "LIM"],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(registro.llamadas, [(SUB_PASAJERO, "LIM", True)])

    def test_degradar_a_pasajero_retira_el_registro(self):
        transporte = TransporteFalso(personas=[
            persona(SUB_OPERADOR, CORREO_OPERADOR,
                    {"rol": "operador", "aeropuerto": "SCL"}),
        ])
        registro = RegistroFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["actualizar", "--correo", CORREO_OPERADOR, "--rol", "pasajero"],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(registro.llamadas, [(SUB_OPERADOR, None, False)])


class PruebaRegistroAlSembrar(unittest.TestCase):
    def test_sembrar_sincroniza_las_cinco_cuentas(self):
        transporte = TransporteFalso()
        registro = RegistroFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["--sembrar", "--contrasena-env", "CLAVE_DEMO"],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        activos = [llamada for llamada in registro.llamadas if llamada[2]]
        retirados = [llamada for llamada in registro.llamadas if not llamada[2]]
        self.assertEqual(len(registro.llamadas), 5)
        self.assertEqual({llamada[1] for llamada in activos}, {"SCL", "LIM"})
        self.assertEqual(len(activos), 2)
        self.assertEqual(len(retirados), 3)

    def test_sembrar_es_idempotente_en_el_registro(self):
        transporte = TransporteFalso()
        registro = RegistroFalso()
        argumentos = ["--sembrar", "--contrasena-env", "CLAVE_DEMO"]
        ejecutar(usuarios.main, argumentos, transporte=transporte,
                 registro=registro, entorno=ENTORNO)
        primera = list(registro.llamadas)
        ejecutar(usuarios.main, argumentos, transporte=transporte,
                 registro=registro, entorno=ENTORNO)
        self.assertEqual(registro.llamadas, primera + primera)


class PruebaRegistroAlEliminar(unittest.TestCase):
    def test_eliminar_retira_el_registro_sin_borrar_filas(self):
        transporte = TransporteFalso(personas=[
            persona(SUB_OPERADOR, CORREO_OPERADOR,
                    {"rol": "operador", "aeropuerto": "SCL"}),
        ])
        registro = RegistroFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["eliminar", "--correo", CORREO_OPERADOR],
            transporte=transporte,
            registro=registro,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(registro.llamadas, [(SUB_OPERADOR, None, False)])


class PruebaSecoDelRegistro(unittest.TestCase):
    def test_seco_no_toca_el_registro_y_declara_la_intencion(self):
        transporte = TransporteFalso()
        registro = RegistroFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--sembrar", "--seco", "--contrasena-env", "CLAVE_DEMO"],
            transporte=transporte,
            registro=registro,
            entorno={},
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(transporte.llamadas, [])
        self.assertEqual(registro.llamadas, [])
        planes = [linea for linea in salida.splitlines() if linea.startswith("plan | ")]
        self.assertEqual(len(planes), 6)
        self.assertEqual(sum("registro=activo" in linea for linea in planes), 2)
        self.assertEqual(sum("registro=retirado" in linea for linea in planes), 3)

    def test_seco_de_un_alta_de_operador_declara_el_registro(self):
        registro = RegistroFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--seco", "crear", "--correo", CORREO_OPERADOR, "--rol", "operador",
             "--aeropuerto", "LIM"],
            transporte=TransporteFalso(),
            registro=registro,
            entorno={},
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(registro.llamadas, [])
        self.assertIn("registro=activo", salida)


class PruebaSinDsn(unittest.TestCase):
    def test_sin_dsn_avisa_y_no_rompe_el_alta(self):
        transporte = TransporteFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo",
             CORREO_OPERADOR, "--rol", "operador", "--aeropuerto", "SCL"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertIn("aviso", error)
        self.assertIn("TITULAR_DSN", error)
        self.assertEqual(len(transporte.personas), 1)
        # Nada de la contraseña ni del DSN en la salida.
        self.assertNotIn(CLAVE, salida + error)

    def test_sin_dsn_listar_no_avisa(self):
        transporte = TransporteFalso(personas=[
            persona(SUB_PASAJERO, CORREO_PASAJERO, {"rol": "pasajero"}),
        ])
        codigo, _, error = ejecutar(
            usuarios.main, ["listar"], transporte=transporte, entorno=ENTORNO
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(error, "")


class ConexionFalsa:
    """Conexión mínima: registra la sentencia y su transacción."""

    def __init__(self, accion: str = "creado"):
        self.accion = accion
        self.sentencias: list[tuple[str, tuple]] = []
        self.confirmado = False
        self.revertido = False
        self.cerrada = False

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, traza):
        return False

    def execute(self, sql, parametros=None):
        self.sentencias.append((sql, parametros))

    def fetchone(self):
        return (self.accion,)

    def commit(self):
        self.confirmado = True

    def rollback(self):
        self.revertido = True

    def close(self):
        self.cerrada = True


class PruebaRegistroSQL(unittest.TestCase):
    def test_ejecuta_la_funcion_del_registro_y_confirma(self):
        conexion = ConexionFalsa("actualizado")
        registro = usuarios.RegistroSQL(DSN, conectar=lambda dsn: conexion)
        accion = registro.sincronizar(SUB_OPERADOR, "SCL", True)
        registro.cerrar()

        self.assertEqual(accion, "actualizado")
        self.assertEqual(len(conexion.sentencias), 1)
        sentencia, parametros = conexion.sentencias[0]
        self.assertIn("public.registrar_operador", sentencia)
        self.assertNotIn("insert into", sentencia.lower())
        self.assertNotIn("update public.operador", sentencia.lower())
        self.assertEqual(parametros, (SUB_OPERADOR, "SCL", True))
        self.assertTrue(conexion.confirmado)
        self.assertTrue(conexion.cerrada)

    def test_retirar_llama_a_la_funcion_con_activo_falso(self):
        conexion = ConexionFalsa("desactivado")
        registro = usuarios.RegistroSQL(DSN, conectar=lambda dsn: conexion)
        self.assertEqual(registro.sincronizar(SUB_PASAJERO, None, False),
                         "desactivado")
        registro.cerrar()
        self.assertEqual(conexion.sentencias[0][1], (SUB_PASAJERO, None, False))

    def test_el_error_revierte_y_se_reporta_saneado(self):
        class ConexionRota(ConexionFalsa):
            def execute(self, sql, parametros=None):
                raise usuarios.ErrorUsuarios("fallo de prueba")

        conexion = ConexionRota()
        registro = usuarios.RegistroSQL(DSN, conectar=lambda dsn: conexion)
        with self.assertRaises(usuarios.ErrorUsuarios):
            registro.sincronizar(SUB_OPERADOR, "SCL", True)
        registro.cerrar(error=True)
        self.assertTrue(conexion.revertido)
        self.assertTrue(conexion.cerrada)

    def test_el_dsn_nunca_aparece_en_el_error(self):
        def conectar(dsn):
            raise OSError(f"no se pudo conectar con {dsn}")

        registro = usuarios.RegistroSQL(DSN, conectar=conectar)
        with self.assertRaises(usuarios.ErrorUsuarios) as capturado:
            registro.sincronizar(SUB_OPERADOR, "SCL", True)
        self.assertNotIn("secreto", str(capturado.exception))
        self.assertIn("TITULAR_DSN", str(capturado.exception))


if __name__ == "__main__":
    unittest.main()
