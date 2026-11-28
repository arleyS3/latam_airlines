/**
 * Pruebas de `web/src/api/sesion.ts`: el único módulo que toca Supabase.
 *
 * El paquete `@supabase/supabase-js` está mockeado (`web/src/pruebas/supabaseFalso.ts`),
 * así que no hay red. Los tokens son cadenas cortas y falsas: ninguna prueba
 * escribe, imprime ni compara un JWT.
 *
 * La regresión que más importa es la de `user_metadata`: ese claim lo edita la
 * propia persona, así que **nunca** autoriza (`AGENT.md:818`). La prueba lo deja
 * fijado: una sesión sin rol en `app_metadata` y con `rol: "operador"` en
 * `user_metadata` no obtiene rol.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const caja = vi.hoisted(() => ({
  cliente: null as unknown,
  crearCliente: null as unknown,
}));

vi.mock("@supabase/supabase-js", async () => {
  const { crearClienteFalso } = await import("./supabaseFalso");
  const cliente = crearClienteFalso();
  const crear = vi.fn((..._argumentos: unknown[]) => cliente);
  caja.cliente = cliente;
  caja.crearCliente = crear;
  return { createClient: crear };
});

import {
  CLAVE_TOKEN_PEGADO,
  ErrorSesionVencida,
  ROLES,
  cerrarSesion,
  configuracion,
  entrarConClave,
  leerSesion,
  limpiarTokenPegado,
  observarSesion,
  pedirConSesion,
  pedirEnlace,
  rolDe,
  tokenActual,
} from "../api/sesion";
import type { ClienteFalso } from "./supabaseFalso";
import { sesionCon } from "./supabaseFalso";

const URL_ACCESO = "https://acceso.prueba.test";
const CLAVE_FALSA = "clave-anon-falsa-de-prueba";

function falso(): ClienteFalso {
  return caja.cliente as ClienteFalso;
}

function crearClienteMock(): ReturnType<typeof vi.fn> {
  return caja.crearCliente as ReturnType<typeof vi.fn>;
}

beforeEach(() => {
  vi.stubEnv("VITE_SUPABASE_URL", URL_ACCESO);
  vi.stubEnv("VITE_SUPABASE_ANON_KEY", CLAVE_FALSA);
  falso().fijarSesion(null);
  falso().responderEnlace(null);
  falso().auth.getSession.mockClear();
  falso().auth.signInWithOtp.mockClear();
  falso().auth.signOut.mockClear();
  window.localStorage.clear();
});

describe("rolDe", () => {
  it("lee pasajero de app_metadata.rol", () => {
    expect(rolDe(sesionCon({ rol: "pasajero" }))).toEqual({
      tipo: "rol",
      rol: "pasajero",
      aeropuerto: null,
    });
  });

  it("lee operador y devuelve su aeropuerto normalizado", () => {
    expect(rolDe(sesionCon({ rol: "operador", aeropuerto: " lim " }))).toEqual({
      tipo: "rol",
      rol: "operador",
      aeropuerto: "LIM",
    });
  });

  it("lee presentador de app_metadata.rol", () => {
    expect(rolDe(sesionCon({ rol: "presentador" }))).toEqual({
      tipo: "rol",
      rol: "presentador",
      aeropuerto: null,
    });
  });

  it("declara los tres roles de §8 y ningún otro", () => {
    expect([...ROLES]).toEqual(["pasajero", "operador", "presentador"]);
  });

  it("devuelve el resultado sin rol cuando el claim falta", () => {
    expect(rolDe(sesionCon({}))).toEqual({ tipo: "sin_rol" });
  });

  it("devuelve el resultado sin rol cuando el claim está vacío", () => {
    expect(rolDe(sesionCon({ rol: "" }))).toEqual({ tipo: "sin_rol" });
    expect(rolDe(sesionCon({ rol: "   " }))).toEqual({ tipo: "sin_rol" });
  });

  it("devuelve el resultado sin rol cuando el claim es desconocido", () => {
    expect(rolDe(sesionCon({ rol: "admin" }))).toEqual({ tipo: "sin_rol" });
    expect(rolDe(sesionCon({ rol: 7 }))).toEqual({ tipo: "sin_rol" });
  });

  it("devuelve el resultado sin rol sin sesión", () => {
    expect(rolDe(null)).toEqual({ tipo: "sin_rol" });
    expect(rolDe(undefined)).toEqual({ tipo: "sin_rol" });
  });

  it("no concede operador sin aeropuerto: el alcance no se puede aplicar", () => {
    expect(rolDe(sesionCon({ rol: "operador" }))).toEqual({ tipo: "sin_rol" });
    expect(rolDe(sesionCon({ rol: "operador", aeropuerto: "" }))).toEqual({ tipo: "sin_rol" });
  });

  it("ignora el rol colocado en user_metadata (claim editable por el usuario)", () => {
    const sesion = sesionCon({}, { user_metadata: { rol: "operador", aeropuerto: "LIM" } });

    expect(rolDe(sesion)).toEqual({ tipo: "sin_rol" });
  });

  it("no deja que user_metadata complete ni cambie el rol de app_metadata", () => {
    const sesion = sesionCon(
      { rol: "pasajero" },
      { user_metadata: { rol: "operador", aeropuerto: "LIM" } },
    );

    expect(rolDe(sesion)).toEqual({ tipo: "rol", rol: "pasajero", aeropuerto: null });
  });
});

describe("configuracion", () => {
  it("toma URL y anon key del entorno, nunca de una constante del código", () => {
    expect(configuracion()).toEqual({ configurado: true, url: URL_ACCESO, claveAnon: CLAVE_FALSA });
    expect(crearClienteMock()).toHaveBeenCalledWith(URL_ACCESO, CLAVE_FALSA, expect.anything());
  });

  it("nombra la variable que falta sin publicar su valor", () => {
    vi.stubEnv("VITE_SUPABASE_URL", "");

    const resultado = configuracion();

    expect(resultado).toEqual({ configurado: false, faltantes: ["VITE_SUPABASE_URL"] });
    expect(JSON.stringify(resultado)).not.toContain(CLAVE_FALSA);
  });

  it("informa las dos variables cuando falta la configuración completa", () => {
    vi.stubEnv("VITE_SUPABASE_URL", "");
    vi.stubEnv("VITE_SUPABASE_ANON_KEY", "");

    expect(configuracion()).toEqual({
      configurado: false,
      faltantes: ["VITE_SUPABASE_URL", "VITE_SUPABASE_ANON_KEY"],
    });
  });
});

describe("sesión", () => {
  it("devuelve la vista reducida con token y rol, nunca la sesión cruda", async () => {
    falso().fijarSesion(sesionCon({ rol: "operador", aeropuerto: "SCL" }, { token: "token-uno" }));

    const sesion = await leerSesion();

    expect(sesion).toEqual({
      token: "token-uno",
      identidad: { tipo: "rol", rol: "operador", aeropuerto: "SCL" },
    });
    expect(sesion).not.toHaveProperty("user");
  });

  it("no hay sesión sin SDK configurado ni sin sesión guardada", async () => {
    falso().fijarSesion(null);
    expect(await leerSesion()).toBeNull();
    expect(await tokenActual()).toBeNull();

    vi.stubEnv("VITE_SUPABASE_URL", "");
    falso().fijarSesion(sesionCon({ rol: "pasajero" }));
    expect(await leerSesion()).toBeNull();
  });

  it("observa los cambios de sesión y permite darse de baja", () => {
    const oyente = vi.fn();
    const baja = observarSesion(oyente);

    falso().emitir("SIGNED_IN", sesionCon({ rol: "pasajero" }, { token: "token-dos" }));

    expect(oyente).toHaveBeenCalledWith({
      token: "token-dos",
      identidad: { tipo: "rol", rol: "pasajero", aeropuerto: null },
    });

    baja();
    expect(falso().oyentes()).toBe(0);
  });

  it("cierra la sesión en el proveedor", async () => {
    falso().fijarSesion(sesionCon({ rol: "pasajero" }));

    await cerrarSesion();

    expect(falso().auth.signOut).toHaveBeenCalledTimes(1);
    expect(await leerSesion()).toBeNull();
  });

  it("olvida el token pegado a mano que guardaba la pantalla anterior", () => {
    window.localStorage.setItem(CLAVE_TOKEN_PEGADO, "token-pegado-a-mano");

    limpiarTokenPegado();

    expect(window.localStorage.getItem(CLAVE_TOKEN_PEGADO)).toBeNull();
  });
});

describe("pedirEnlace", () => {
  it("pide el enlace por correo sin permitir crear cuentas nuevas", async () => {
    expect(await pedirEnlace("pasajero@ejemplo.test")).toEqual({ tipo: "enviado" });
    expect(falso().auth.signInWithOtp).toHaveBeenCalledWith({
      email: "pasajero@ejemplo.test",
      options: { shouldCreateUser: false },
    });
  });

  it("traduce el rechazo del proveedor a un código propio, sin copiar su mensaje", async () => {
    falso().responderEnlace({ message: "Email rate limit exceeded", status: 429 });

    const resultado = await pedirEnlace("pasajero@ejemplo.test");

    expect(resultado).toEqual({ tipo: "error", codigo: "LIMITE" });
    expect(JSON.stringify(resultado)).not.toContain("rate limit");
  });

  it("distingue el fallo de red del error del proveedor", async () => {
    falso().responderEnlace({ message: "Failed to fetch" });
    expect(await pedirEnlace("pasajero@ejemplo.test")).toEqual({ tipo: "error", codigo: "SIN_RED" });

    falso().responderEnlace({ message: "invalid email", status: 400 });
    expect(await pedirEnlace("pasajero@ejemplo.test")).toEqual({
      tipo: "error",
      codigo: "PROVEEDOR",
    });
  });

  it("no intenta enviar nada sin configuración de acceso", async () => {
    vi.stubEnv("VITE_SUPABASE_ANON_KEY", "");

    expect(await pedirEnlace("pasajero@ejemplo.test")).toEqual({
      tipo: "error",
      codigo: "SIN_CONFIGURACION",
    });
    expect(falso().auth.signInWithOtp).not.toHaveBeenCalled();
  });
});

describe("pedirConSesion", () => {
  function espiarFetch() {
    const fetchFalso = vi.fn(async (_url: string, _init?: RequestInit) => ({
      status: 304,
      headers: { get: () => null },
      json: async () => ({}),
    }));
    vi.stubGlobal("fetch", fetchFalso);
    return fetchFalso;
  }

  it("usa el token vigente de la sesión, no una copia vieja", async () => {
    const fetchFalso = espiarFetch();

    falso().fijarSesion(sesionCon({ rol: "pasajero" }, { token: "token-uno" }));
    await pedirConSesion("/api/v1/equipajes/BAG-000040/estado", {});

    falso().fijarSesion(sesionCon({ rol: "pasajero" }, { token: "token-dos" }));
    await pedirConSesion("/api/v1/equipajes/BAG-000040/estado", {});

    const cabeceras = fetchFalso.mock.calls.map(
      (llamada) => (llamada[1] as RequestInit & { headers: Record<string, string> }).headers,
    );
    expect(cabeceras[0]?.Authorization).toBe("Bearer token-uno");
    expect(cabeceras[1]?.Authorization).toBe("Bearer token-dos");
  });

  it("no envía la petición cuando la sesión ya no existe", async () => {
    const fetchFalso = espiarFetch();
    falso().fijarSesion(null);

    await expect(pedirConSesion("/api/v1/simulacion/avanzar", { metodo: "POST" })).rejects.toThrow(
      ErrorSesionVencida,
    );
    expect(fetchFalso).not.toHaveBeenCalled();
  });
});

describe("entrarConClave", () => {
  it("inicia sesión con correo y contraseña sin enviar correo", async () => {
    falso().responderClave(null);

    const resultado = await entrarConClave("  pasajero@ejemplo.test  ", "clave-prueba-123");

    expect(resultado).toEqual({ tipo: "sesion" });
    expect(falso().auth.signInWithPassword).toHaveBeenCalledWith({
      email: "pasajero@ejemplo.test",
      password: "clave-prueba-123",
    });
  });

  it("clasifica credenciales inválidas sin exponer el mensaje crudo", async () => {
    falso().responderClave({ message: "Invalid login credentials", status: 400 });

    const resultado = await entrarConClave("pasajero@ejemplo.test", "mala");

    expect(resultado).toEqual({ tipo: "error", codigo: "CREDENCIALES" });
  });
});
