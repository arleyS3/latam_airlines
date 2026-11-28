/**
 * Sesión y autenticación del frontend mediante Supabase Auth (`AGENT.md` §8).
 *
 * Este módulo es el **único** punto de la aplicación que interactúa con
 * `@supabase/supabase-js` y el único que conoce la clave heredada del token
 * pegado a mano (solo para borrarla).
 *
 * Reglas de seguridad:
 * - Rol y aeropuerto se leen **exclusivamente** de `app_metadata`.
 *   `user_metadata` es editable por la propia persona y nunca se consulta para
 *   autorizar (`AGENT.md:818`).
 * - La URL pública y la clave anónima se leen siempre de `import.meta.env`,
 *   nunca de constantes escritas en el código.
 * - Nunca se expone la sesión cruda de Supabase ni se imprimen JWTs en consola,
 *   mensajes de error o almacenamiento propio.
 */
import { createClient } from "@supabase/supabase-js";
import type { SupabaseClient } from "@supabase/supabase-js";

import { pedir } from "./cliente";
import type { OpcionesPeticion, Resultado } from "./cliente";

/** Clave heredada de la pantalla de prueba anterior; solo existe para borrarla. */
export const CLAVE_TOKEN_PEGADO = "latam-equipaje.token-prueba";

/** Catálogo cerrado de roles de autorización (§8). */
export const ROLES = ["pasajero", "operador", "presentador"] as const;

export type Rol = (typeof ROLES)[number];

/** Identidad reducida derivada exclusivamente de `app_metadata`. */
export type Identidad =
  | { tipo: "rol"; rol: Rol; aeropuerto: string | null }
  | { tipo: "sin_rol" };

/** Vista mínima de sesión para la aplicación (sin exponer el objeto `user` crudo). */
export type VistaSesion = {
  token: string;
  identidad: Identidad;
};

/** Estado de la configuración pública del proveedor de acceso. */
export type ConfiguracionAcceso =
  | { configurado: true; url: string; claveAnon: string }
  | { configurado: false; faltantes: ("VITE_SUPABASE_URL" | "VITE_SUPABASE_ANON_KEY")[] };

/** Códigos propios para errores al solicitar un enlace mágico (sin texto crudo del proveedor). */
export type CodigoErrorEnlace = "LIMITE" | "SIN_RED" | "PROVEEDOR" | "SIN_CONFIGURACION";

export type ResultadoEnlace =
  | { tipo: "enviado" }
  | { tipo: "error"; codigo: CodigoErrorEnlace };

/** Códigos propios para errores al iniciar sesión con correo y contraseña. */
export type CodigoErrorClave =
  | "CREDENCIALES"
  | "LIMITE"
  | "SIN_RED"
  | "PROVEEDOR"
  | "SIN_CONFIGURACION";

export type ResultadoClave =
  | { tipo: "sesion" }
  | { tipo: "error"; codigo: CodigoErrorClave };

/** Señal explícita cuando no hay una sesión activa para firmar una petición. */
export class ErrorSesionVencida extends Error {
  constructor(mensaje = "Tu sesión venció. Pedí un enlace nuevo para continuar.") {
    super(mensaje);
    this.name = "ErrorSesionVencida";
  }
}

type SesionMinima = {
  access_token?: unknown;
  user?: {
    app_metadata?: Record<string, unknown> | null;
  } | null;
};

let clienteCache: SupabaseClient | null = null;
let claveCache = "";

function leerVariable(nombre: "VITE_SUPABASE_URL" | "VITE_SUPABASE_ANON_KEY"): string {
  const valor: unknown = import.meta.env[nombre];
  return typeof valor === "string" ? valor.trim() : "";
}

function crearObtenerCliente(url: string, claveAnon: string): SupabaseClient {
  const firma = `${url}\0${claveAnon}`;
  if (clienteCache === null || claveCache !== firma) {
    clienteCache = createClient(url, claveAnon, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
      },
    });
    claveCache = firma;
  }
  return clienteCache;
}

/**
 * Comprueba la configuración pública de Supabase Auth desde variables de entorno.
 *
 * Cuando está completa, inicializa el cliente con esas variables. Cuando falta
 * alguna, nombra únicamente las claves faltantes y nunca valores secretos.
 */
export function configuracion(): ConfiguracionAcceso {
  const url = leerVariable("VITE_SUPABASE_URL");
  const claveAnon = leerVariable("VITE_SUPABASE_ANON_KEY");
  const faltantes: ("VITE_SUPABASE_URL" | "VITE_SUPABASE_ANON_KEY")[] = [];

  if (url === "") faltantes.push("VITE_SUPABASE_URL");
  if (claveAnon === "") faltantes.push("VITE_SUPABASE_ANON_KEY");

  if (faltantes.length > 0) {
    return { configurado: false, faltantes };
  }

  crearObtenerCliente(url, claveAnon);
  return { configurado: true, url, claveAnon };
}

function obtenerCliente(): SupabaseClient | null {
  const estado = configuracion();
  if (!estado.configurado) return null;
  return crearObtenerCliente(estado.url, estado.claveAnon);
}

function esRolValido(valor: string): valor is Rol {
  return (ROLES as readonly string[]).includes(valor);
}

/**
 * Extrae el rol y el aeropuerto desde `app_metadata`.
 *
 * Nunca consulta campos editables por el usuario. Para `operador` exige un
 * aeropuerto no vacío porque el alcance de §8 se acota por aeropuerto.
 */
export function rolDe(sesion: unknown): Identidad {
  if (sesion === null || sesion === undefined || typeof sesion !== "object") {
    return { tipo: "sin_rol" };
  }
  const usuario = (sesion as SesionMinima).user;
  const metadatos = usuario?.app_metadata;
  if (metadatos === null || metadatos === undefined || typeof metadatos !== "object") {
    return { tipo: "sin_rol" };
  }

  const rolCrudo = metadatos.rol;
  if (typeof rolCrudo !== "string") return { tipo: "sin_rol" };
  const rol = rolCrudo.trim();
  if (!esRolValido(rol)) return { tipo: "sin_rol" };

  if (rol === "operador") {
    const aeropuertoCrudo = metadatos.aeropuerto;
    if (typeof aeropuertoCrudo !== "string") return { tipo: "sin_rol" };
    const aeropuerto = aeropuertoCrudo.trim().toUpperCase();
    if (aeropuerto === "") return { tipo: "sin_rol" };
    return { tipo: "rol", rol, aeropuerto };
  }

  return { tipo: "rol", rol, aeropuerto: null };
}

function aVistaSesion(sesion: unknown): VistaSesion | null {
  if (sesion === null || sesion === undefined || typeof sesion !== "object") return null;
  const token = (sesion as SesionMinima).access_token;
  if (typeof token !== "string" || token === "") return null;
  return {
    token,
    identidad: rolDe(sesion),
  };
}

/** Lee la sesión vigente y devuelve su vista reducida, o `null` si no existe. */
export async function leerSesion(): Promise<VistaSesion | null> {
  const cliente = obtenerCliente();
  if (cliente === null) return null;
  try {
    const { data, error } = await cliente.auth.getSession();
    if (error !== null || data?.session === null || data?.session === undefined) return null;
    return aVistaSesion(data.session);
  } catch {
    return null;
  }
}

/** Devuelve el token vigente de la sesión actual, o `null` si no hay sesión. */
export async function tokenActual(): Promise<string | null> {
  const vista = await leerSesion();
  return vista?.token ?? null;
}

/** Suscribe un oyente a los cambios de sesión y devuelve la función de baja. */
export function observarSesion(oyente: (vista: VistaSesion | null) => void): () => void {
  const cliente = obtenerCliente();
  if (cliente === null) return () => undefined;

  const { data } = cliente.auth.onAuthStateChange((_evento, sesion) => {
    oyente(aVistaSesion(sesion));
  });

  return () => {
    data.subscription.unsubscribe();
  };
}

/** Cierra la sesión activa en el proveedor de identidad. */
export async function cerrarSesion(): Promise<void> {
  const cliente = obtenerCliente();
  if (cliente === null) return;
  await cliente.auth.signOut();
}

/** Elimina cualquier token residual guardado por la pantalla de prueba anterior. */
export function limpiarTokenPegado(): void {
  try {
    window.localStorage.removeItem(CLAVE_TOKEN_PEGADO);
  } catch {
    // Almacenamiento no disponible o bloqueado en modo privado.
  }
}

function clasificarErrorEnlace(error: { message?: unknown; status?: unknown }): CodigoErrorEnlace {
  const mensaje = typeof error.message === "string" ? error.message.toLowerCase() : "";
  const status = typeof error.status === "number" ? error.status : undefined;

  if (status === 429 || mensaje.includes("rate limit") || mensaje.includes("too many")) {
    return "LIMITE";
  }
  if (
    mensaje.includes("failed to fetch") ||
    mensaje.includes("network") ||
    mensaje.includes("fetch failed") ||
    mensaje.includes("load failed")
  ) {
    return "SIN_RED";
  }
  return "PROVEEDOR";
}

/** Solicita un enlace mágico de un solo uso sin crear cuentas nuevas. */
export async function pedirEnlace(correo: string): Promise<ResultadoEnlace> {
  const cliente = obtenerCliente();
  if (cliente === null) {
    return { tipo: "error", codigo: "SIN_CONFIGURACION" };
  }

  try {
    const { error } = await cliente.auth.signInWithOtp({
      email: correo.trim(),
      options: { shouldCreateUser: false },
    });
    if (error === null || error === undefined) {
      return { tipo: "enviado" };
    }
    return { tipo: "error", codigo: clasificarErrorEnlace(error) };
  } catch (causa: unknown) {
    const mensaje = causa instanceof Error ? causa.message : "";
    return { tipo: "error", codigo: clasificarErrorEnlace({ message: mensaje }) };
  }
}

function clasificarErrorClave(error: { message?: unknown; status?: unknown }): CodigoErrorClave {
  const mensaje = typeof error.message === "string" ? error.message.toLowerCase() : "";
  const status = typeof error.status === "number" ? error.status : undefined;

  if (
    mensaje.includes("invalid login") ||
    mensaje.includes("invalid credentials") ||
    mensaje.includes("email not confirmed") ||
    status === 400
  ) {
    return "CREDENCIALES";
  }
  return clasificarErrorEnlace(error);
}

/** Inicia sesión con correo y contraseña sin enviar correo ni consumir cuota SMTP. */
export async function entrarConClave(correo: string, clave: string): Promise<ResultadoClave> {
  const cliente = obtenerCliente();
  if (cliente === null) {
    return { tipo: "error", codigo: "SIN_CONFIGURACION" };
  }

  try {
    const { error } = await cliente.auth.signInWithPassword({
      email: correo.trim(),
      password: clave,
    });
    if (error === null || error === undefined) {
      return { tipo: "sesion" };
    }
    return { tipo: "error", codigo: clasificarErrorClave(error) };
  } catch (causa: unknown) {
    const mensaje = causa instanceof Error ? causa.message : "";
    return { tipo: "error", codigo: clasificarErrorClave({ message: mensaje }) };
  }
}

/**
 * Ejecuta una petición contra el cliente único usando siempre el token vigente
 * de la sesión activa (nunca una copia vieja).
 */
export async function pedirConSesion<T>(
  ruta: string,
  opciones: Omit<OpcionesPeticion, "token"> = {},
): Promise<Resultado<T>> {
  const token = await tokenActual();
  if (token === null) {
    throw new ErrorSesionVencida();
  }
  return pedir<T>(ruta, { ...opciones, token });
}
