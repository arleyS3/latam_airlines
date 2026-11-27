#!/usr/bin/env python3
"""Pruebas de comportamiento del aprovisionamiento de identidades (T28 · S8).

Cubren ``api/datos/usuarios.py`` y ``api/datos/titulares.py`` con un transporte
del Auth Admin **falso** inyectado: no hay red, no hay claves reales y no se
toca ninguna base. Reglas verificadas:

- el alta escribe ``rol`` y ``aeropuerto`` **solo** en ``app_metadata``
  (``AGENT.md`` §8) y nunca en ``user_metadata``; ``operador`` exige aeropuerto
  del catálogo ``SCL``/``LIM`` y los demás roles no lo llevan;
- ``--sembrar`` crea las cinco cuentas documentadas, es idempotente (repetirlo
  no duplica ni reescribe) y corrige metadatos divergentes sin crear usuarios;
- ``--seco`` imprime el plan, no escribe y no necesita claves;
- la clave pública (``sb_publishable_…`` o JWT con ``role=anon``) se rechaza y
  los errores no repiten la clave, la contraseña ni el cuerpo completo;
- ``titulares.py`` asigna solo ``equipaje.pasajero_id`` para una lista corta
  (por omisión ``BAG-000040`` y dos más), es idempotente, se niega a tocar más
  de diez maletas, valida que la maleta exista y que el ``sub`` sea un usuario
  real, y nunca crea un usuario.

Ejecución (sin dependencias externas)::

    python3 -m unittest discover -s api/pruebas/usuarios -v
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ / "api" / "datos"))

import titulares  # noqa: E402  (ruta del proyecto insertada arriba)
import usuarios  # noqa: E402

CLAVE = "clave-de-prueba-local-123"
CLAVE_SERVICIO = "sb_secret_prueba_local_000000000000"
ENTORNO = {"CLAVE_DEMO": CLAVE}

SUB = "11111111-1111-4111-8111-111111111111"
OTRO_SUB = "22222222-2222-4222-8222-222222222222"

CORREOS_DEMO = (
    "ana.torres@gmail.com",
    "luis.mendoza@gmail.com",
    "c.ramos@latamairlines.test",
    "j.quispe@latamairlines.test",
    "presentacion@latamairlines.test",
)


def jwt_falso(carga: dict) -> str:
    """JWT sin firma válida: solo sirve para clasificar el rol de una clave."""
    def codificar(datos: dict) -> str:
        crudo = json.dumps(datos).encode("utf-8")
        return base64.urlsafe_b64encode(crudo).decode("ascii").rstrip("=")

    return f"{codificar({'alg': 'HS256', 'typ': 'JWT'})}.{codificar(carga)}.firma"


def persona(sub: str = SUB, correo: str = "ana.torres@gmail.com", metadatos=None,
            user_metadata=None) -> dict:
    return {
        "id": sub,
        "email": correo,
        "app_metadata": dict(metadatos or {"rol": "pasajero"}),
        "user_metadata": dict(user_metadata or {}),
    }


class TransporteFalso:
    """Doble del Auth Admin API: registra cada llamada y guarda el estado."""

    def __init__(self, personas=(), fallo: Exception | None = None):
        self.llamadas: list[tuple] = []
        self.personas = {
            persona_["id"]: {**persona_, "app_metadata": dict(persona_.get("app_metadata") or {})}
            for persona_ in personas
        }
        self.fallo = fallo
        self._secuencia = 0

    def _nuevo_id(self) -> str:
        self._secuencia += 1
        return f"00000000-0000-4000-8000-{self._secuencia:012d}"

    def solicitar(self, metodo, ruta, *, cuerpo=None, consulta=None):
        self.llamadas.append((metodo, ruta, dict(cuerpo) if cuerpo else None, consulta))
        if self.fallo is not None:
            raise self.fallo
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

    def escrituras(self) -> list[tuple]:
        return [llamada for llamada in self.llamadas if llamada[0] in {"POST", "PUT", "DELETE"}]


class RepositorioFalso:
    """Doble del repositorio de equipajes: solo expone pasajero_id."""

    def __init__(self, pasajeros: dict):
        self.pasajeros = dict(pasajeros)
        self.escrituras: list[tuple[str, str]] = []
        self.consultas = 0

    def existe(self, equipaje_id: str) -> bool:
        self.consultas += 1
        return equipaje_id in self.pasajeros

    def pasajero(self, equipaje_id: str):
        self.consultas += 1
        return self.pasajeros[equipaje_id]

    def asignar(self, equipaje_id: str, sub: str) -> None:
        self.escrituras.append((equipaje_id, sub))
        self.pasajeros[equipaje_id] = sub


def ejecutar(funcion, argv, **kwargs):
    salida, error = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(error):
        codigo = funcion(argv, **kwargs)
    return codigo, salida.getvalue(), error.getvalue()


class PruebaAltaDeUsuarios(unittest.TestCase):
    def test_el_rol_solo_vive_en_app_metadata(self):
        transporte = TransporteFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            # Ejemplo de alta nueva, no una de las cinco cuentas sembradas.
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo",
             "Nueva.Persona@correo.test", "--rol", "operador", "--aeropuerto", "LIM"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        altas = [llamada for llamada in transporte.llamadas if llamada[0] == "POST"]
        self.assertEqual(len(altas), 1)
        cuerpo = altas[0][2]
        self.assertEqual(cuerpo["app_metadata"], {"rol": "operador", "aeropuerto": "LIM"})
        self.assertNotIn("user_metadata", cuerpo)
        self.assertEqual(cuerpo["email"], "nueva.persona@correo.test")
        self.assertEqual(cuerpo["password"], CLAVE)
        self.assertNotIn(CLAVE, salida + error)
        self.assertIn("creado | nueva.persona@correo.test", salida)

    def test_el_catalogo_de_roles_manda(self):
        transporte = TransporteFalso()
        codigo, _, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo", "a@b.test",
             "--rol", "operador"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 2)
        self.assertIn("aeropuerto", error)
        self.assertEqual(transporte.llamadas, [])

        codigo, _, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo", "a@b.test",
             "--rol", "pasajero", "--aeropuerto", "SCL"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 2)
        self.assertIn("no lleva aeropuerto", error)

        codigo, _, _ = ejecutar(
            usuarios.main,
            ["crear", "--correo", "a@b.test", "--rol", "administrador"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 2)
        self.assertEqual(transporte.llamadas, [])

    def test_crear_no_duplica_ni_reescribe(self):
        transporte = TransporteFalso(personas=[persona()])
        codigo, _, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo",
             "ana.torres@gmail.com", "--rol", "pasajero"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 1)
        self.assertIn("ya existe", error)
        self.assertEqual(transporte.escrituras(), [])
        self.assertEqual(len(transporte.personas), 1)


class PruebaSembrar(unittest.TestCase):
    def test_crea_las_cinco_cuentas_documentadas(self):
        transporte = TransporteFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--sembrar", "--contrasena-env", "CLAVE_DEMO"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(len(transporte.personas), 5)
        self.assertEqual({p["email"] for p in transporte.personas.values()}, set(CORREOS_DEMO))
        metadatos = {p["email"]: p["app_metadata"] for p in transporte.personas.values()}
        self.assertEqual(metadatos["ana.torres@gmail.com"], {"rol": "pasajero"})
        self.assertEqual(metadatos["luis.mendoza@gmail.com"], {"rol": "pasajero"})
        self.assertEqual(metadatos["c.ramos@latamairlines.test"],
                         {"rol": "operador", "aeropuerto": "SCL"})
        self.assertEqual(metadatos["j.quispe@latamairlines.test"],
                         {"rol": "operador", "aeropuerto": "LIM"})
        self.assertEqual(metadatos["presentacion@latamairlines.test"], {"rol": "presentador"})
        self.assertEqual(salida.count("creado |"), 5)
        self.assertNotIn(CLAVE, salida + error)

    def test_sembrar_es_idempotente(self):
        transporte = TransporteFalso()
        argumentos = ["--sembrar", "--contrasena-env", "CLAVE_DEMO"]
        ejecutar(usuarios.main, argumentos, transporte=transporte, entorno=ENTORNO)
        escrituras_previas = len(transporte.escrituras())

        codigo, salida, error = ejecutar(
            usuarios.main, argumentos, transporte=transporte, entorno=ENTORNO
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(len(transporte.personas), 5)
        self.assertEqual(len(transporte.escrituras()), escrituras_previas)
        self.assertEqual(salida.count("sin_cambios |"), 5)

    def test_sembrar_corrige_metadatos_divergentes_sin_tocar_user_metadata(self):
        transporte = TransporteFalso(personas=[
            persona(sub=SUB, correo="c.ramos@latamairlines.test",
                    metadatos={"rol": "pasajero"}, user_metadata={"rol": "operador"}),
        ])
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--sembrar", "--contrasena-env", "CLAVE_DEMO"],
            transporte=transporte,
            entorno=ENTORNO,
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(len(transporte.personas), 5)
        self.assertEqual(transporte.personas[SUB]["app_metadata"],
                         {"rol": "operador", "aeropuerto": "SCL"})
        self.assertEqual(transporte.personas[SUB]["user_metadata"], {"rol": "operador"})
        puts = [llamada for llamada in transporte.llamadas if llamada[0] == "PUT"]
        self.assertEqual(len(puts), 1)
        self.assertNotIn("user_metadata", puts[0][2])
        self.assertIn("actualizado | c.ramos@latamairlines.test", salida)


class PruebaSecoDeUsuarios(unittest.TestCase):
    def test_imprime_el_plan_sin_escribir_ni_pedir_claves(self):
        transporte = TransporteFalso()
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--sembrar", "--seco", "--contrasena-env", "CLAVE_DEMO"],
            transporte=transporte,
            entorno={},
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(transporte.llamadas, [])
        for correo in CORREOS_DEMO:
            self.assertIn(correo, salida)
        self.assertEqual(salida.count("plan | "), 6)
        self.assertIn("aeropuerto=SCL", salida)
        self.assertIn("aeropuerto=LIM", salida)


class PruebaGuardiaDeClavePublica(unittest.TestCase):
    def test_reconoce_publishable_y_anon(self):
        self.assertTrue(usuarios.es_clave_publica_anonima("sb_publishable_abc"))
        self.assertTrue(usuarios.es_clave_publica_anonima(jwt_falso({"role": "anon"})))
        self.assertFalse(usuarios.es_clave_publica_anonima(jwt_falso({"role": "service_role"})))
        self.assertFalse(usuarios.es_clave_publica_anonima(CLAVE_SERVICIO))

    def test_se_niega_a_correr_con_la_clave_publica(self):
        publica = jwt_falso({"role": "anon"})
        codigo, salida, error = ejecutar(
            usuarios.main,
            ["--sembrar", "--contrasena-env", "CLAVE_DEMO"],
            entorno={
                "SUPABASE_URL": "https://demo.supabase.co",
                "SUPABASE_SERVICE_KEY": publica,
                "CLAVE_DEMO": CLAVE,
            },
        )
        self.assertEqual(codigo, 1)
        self.assertEqual(salida, "")
        self.assertIn("pública", error)
        self.assertNotIn(publica, error)

    def test_exige_las_variables_de_entorno(self):
        codigo, _, error = ejecutar(
            usuarios.main,
            ["listar"],
            entorno={"SUPABASE_URL": "https://demo.supabase.co"},
        )
        self.assertEqual(codigo, 1)
        self.assertIn("SUPABASE_SERVICE_KEY", error)

        codigo, _, error = ejecutar(
            usuarios.main,
            ["listar"],
            entorno={"SUPABASE_SERVICE_KEY": CLAVE_SERVICIO},
        )
        self.assertEqual(codigo, 1)
        self.assertIn("SUPABASE_URL", error)


class PruebaErroresSaneados(unittest.TestCase):
    def test_el_transporte_oculta_la_clave_y_no_repite_el_cuerpo(self):
        cuerpo = json.dumps({
            "code": "bad_key",
            "msg": f"la clave {CLAVE_SERVICIO} es inválida",
            "detalle_interno": "cuerpo completo con datos que no deben salir",
        }).encode("utf-8")

        def abrir(peticion, timeout=None):
            raise urllib.error.HTTPError(peticion.full_url, 401, "Unauthorized", {},
                                         io.BytesIO(cuerpo))

        transporte = usuarios.TransporteAdmin("https://demo.supabase.co", CLAVE_SERVICIO,
                                              abrir=abrir)
        codigo, salida, error = ejecutar(
            usuarios.main, ["listar"], transporte=transporte, entorno={}
        )
        self.assertEqual(codigo, 1)
        self.assertEqual(salida, "")
        self.assertIn("401", error)
        self.assertNotIn(CLAVE_SERVICIO, error)
        self.assertNotIn("detalle_interno", error)
        self.assertNotIn("cuerpo completo", error)

    def test_main_sanea_la_contrasena_en_el_error(self):
        secreto = "clave-que-no-debe-salir-123"

        def abrir(peticion, timeout=None):
            raise urllib.error.URLError(f"fallo de red con {secreto}")

        transporte = usuarios.TransporteAdmin("https://demo.supabase.co", CLAVE_SERVICIO,
                                              abrir=abrir)
        codigo, _, error = ejecutar(
            usuarios.main,
            ["--contrasena-env", "CLAVE_DEMO", "crear", "--correo", "a@b.test",
             "--rol", "pasajero"],
            transporte=transporte,
            entorno={"CLAVE_DEMO": secreto},
        )
        self.assertEqual(codigo, 1)
        self.assertNotIn(secreto, error)
        self.assertIn("Auth Admin", error)


class PruebaTitulares(unittest.TestCase):
    def test_maletas_por_omision_documentadas(self):
        self.assertEqual(titulares.EQUIPAJES_POR_OMISION,
                         ("BAG-000040", "BAG-000317", "BAG-000742"))
        self.assertEqual(titulares.MAXIMO_EQUIPAJES, 10)

    def test_asigna_por_sub_y_reporta_lo_que_cambio(self):
        transporte = TransporteFalso(personas=[persona()])
        repositorio = RepositorioFalso(
            {"BAG-000040": None, "BAG-000317": SUB, "BAG-000742": None}
        )
        codigo, salida, error = ejecutar(
            titulares.main,
            ["--sub", SUB],
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(repositorio.escrituras,
                         [("BAG-000040", SUB), ("BAG-000742", SUB)])
        self.assertIn(f"asignado | BAG-000040 | pasajero_id={SUB}", salida)
        self.assertIn(f"sin_cambios | BAG-000317 | pasajero_id={SUB}", salida)
        self.assertIn("resumen | equipajes=3 | asignados=2 | sin_cambios=1", salida)
        # Verifica que el sub existe en Auth antes de escribir.
        self.assertIn(("GET", f"/auth/v1/admin/users/{SUB}", None, None),
                      transporte.llamadas)

    def test_resuelve_por_correo_sin_crear_usuarios(self):
        transporte = TransporteFalso(personas=[persona()])
        repositorio = RepositorioFalso(
            {"BAG-000040": None, "BAG-000317": None, "BAG-000742": None}
        )
        codigo, salida, error = ejecutar(
            titulares.main,
            ["--correo", "Ana.Torres@gmail.com"],
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual([llamada[0] for llamada in transporte.llamadas], ["GET"])
        self.assertEqual({sub for _, sub in repositorio.escrituras}, {SUB})
        self.assertIn(f"sub={SUB}", salida)
        self.assertIn("resumen | equipajes=3 | asignados=3", salida)

    def test_correo_desconocido_no_toca_la_base(self):
        transporte = TransporteFalso()
        repositorio = RepositorioFalso({"BAG-000040": None})
        codigo, _, error = ejecutar(
            titulares.main,
            # Ejemplo de correo inexistente, no una de las cinco cuentas sembradas.
            ["--correo", "nadie@correo.test"],
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 1)
        self.assertIn("no existe", error)
        self.assertEqual(repositorio.escrituras, [])
        self.assertEqual(repositorio.consultas, 0)

    def test_sub_desconocido_no_toca_la_base(self):
        transporte = TransporteFalso()
        repositorio = RepositorioFalso({"BAG-000040": None})
        codigo, _, error = ejecutar(
            titulares.main,
            ["--sub", OTRO_SUB],
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 1)
        self.assertIn("no existe", error)
        self.assertEqual(repositorio.escrituras, [])
        self.assertEqual(repositorio.consultas, 0)

    def test_rechaza_mas_de_diez_maletas(self):
        transporte = TransporteFalso(personas=[persona()])
        repositorio = RepositorioFalso({f"BAG-{indice:06d}": None for indice in range(1, 12)})
        argumentos = ["--sub", SUB]
        for indice in range(1, 12):
            argumentos += ["--equipaje", f"BAG-{indice:06d}"]
        codigo, _, error = ejecutar(
            titulares.main,
            argumentos,
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 2)
        self.assertIn("diez", error)
        self.assertEqual(repositorio.escrituras, [])
        self.assertEqual(repositorio.consultas, 0)
        self.assertEqual(transporte.llamadas, [])

    def test_maleta_inexistente_aborta_sin_escribir(self):
        transporte = TransporteFalso(personas=[persona()])
        repositorio = RepositorioFalso({"BAG-000040": None, "BAG-000317": None})
        codigo, _, error = ejecutar(
            titulares.main,
            ["--sub", SUB],
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 1)
        self.assertIn("BAG-000742", error)
        self.assertEqual(repositorio.escrituras, [])

    def test_seco_imprime_el_plan_sin_red_ni_base(self):
        transporte = TransporteFalso()
        repositorio = RepositorioFalso({})
        codigo, salida, error = ejecutar(
            titulares.main,
            ["--sub", SUB, "--seco"],
            transporte=transporte,
            repositorio=repositorio,
            entorno={},
        )
        self.assertEqual(codigo, 0, error)
        self.assertEqual(transporte.llamadas, [])
        self.assertEqual(repositorio.consultas, 0)
        self.assertEqual(repositorio.escrituras, [])
        self.assertIn(f"plan | titular | sub={SUB} | equipajes=3", salida)
        self.assertIn("plan | equipaje | BAG-000040", salida)

    def test_exige_un_titular_inequivoco(self):
        transporte = TransporteFalso(personas=[persona()])
        repositorio = RepositorioFalso({})
        for argumentos in (
            [],
            ["--sub", SUB, "--correo", "ana.torres@gmail.com"],
            ["--sub", "no-es-un-uuid"],
        ):
            codigo, _, _ = ejecutar(
                titulares.main,
                argumentos,
                transporte=transporte,
                repositorio=repositorio,
                entorno={},
            )
            self.assertEqual(codigo, 2, argumentos)
        self.assertEqual(transporte.llamadas, [])
        self.assertEqual(repositorio.escrituras, [])


if __name__ == "__main__":
    unittest.main()
