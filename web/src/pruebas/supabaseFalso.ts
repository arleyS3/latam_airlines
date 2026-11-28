/**
 * Cliente de Supabase Auth sustituido para las pruebas: **sin red**.
 *
 * Las pruebas de `web/src/pruebas/` mockean el paquete `@supabase/supabase-js`
 * y le devuelven este doble, así que ninguna prueba cruza a la red ni necesita
 * un proyecto real. Los tokens de las sesiones de prueba son cadenas cortas y
 * evidentemente falsas (`token-de-prueba`): aquí nunca se escribe un JWT.
 */
import { vi } from "vitest";

export type UsuarioFalso = {
  id: string;
  app_metadata: Record<string, unknown>;
  user_metadata: Record<string, unknown>;
};

export type SesionFalsa = { access_token: string; user: UsuarioFalso };

/** Error de Auth con la forma que publica GoTrue (`message`, `status`, `code`). */
export type ErrorAccesoFalso = { message: string; status?: number; code?: string };

/** Sesión de prueba con los claims de autorización que se quieran declarar. */
export function sesionCon(
  app_metadata: Record<string, unknown>,
  opciones: { token?: string; user_metadata?: Record<string, unknown> } = {},
): SesionFalsa {
  return {
    access_token: opciones.token ?? "token-de-prueba",
    user: {
      id: "usuario-de-prueba",
      app_metadata,
      user_metadata: opciones.user_metadata ?? {},
    },
  };
}

/**
 * Doble del cliente: `auth` expone lo que usa `web/src/api/sesion.ts`
 * (`getSession`, `onAuthStateChange`, `signInWithOtp`, `signOut`) y el resto son
 * ayudas de prueba (`fijarSesion`, `emitir`, `responderEnlace`).
 */
export function crearClienteFalso(inicial: SesionFalsa | null = null) {
  let sesion = inicial;
  let errorDeEnlace: ErrorAccesoFalso | null = null;
  let errorDeClave: ErrorAccesoFalso | null = null;
  let oyentes: ((evento: string, actual: SesionFalsa | null) => void)[] = [];

  const auth = {
    getSession: vi.fn(async () => ({ data: { session: sesion }, error: null })),
    onAuthStateChange: vi.fn((oyente: (evento: string, actual: SesionFalsa | null) => void) => {
      oyentes.push(oyente);
      return {
        data: {
          subscription: {
            unsubscribe: () => {
              oyentes = oyentes.filter((registrado) => registrado !== oyente);
            },
          },
        },
      };
    }),
    signInWithOtp: vi.fn(
      async (_opciones: { email: string; options?: Record<string, unknown> }) => ({
        error: errorDeEnlace,
      }),
    ),
    signInWithPassword: vi.fn(
      async (_opciones: { email: string; password: string }) => ({
        data: { session: errorDeClave === null ? sesion : null },
        error: errorDeClave,
      }),
    ),
    signOut: vi.fn(async () => {
      sesion = null;
      return { error: null };
    }),
  };

  return {
    auth,
    /** Cambia la sesión que devuelve `getSession` sin emitir evento. */
    fijarSesion(nueva: SesionFalsa | null) {
      sesion = nueva;
    },
    /** Emite un evento de Auth a los oyentes registrados. */
    emitir(evento: string, nueva?: SesionFalsa | null) {
      if (nueva !== undefined) sesion = nueva;
      for (const oyente of [...oyentes]) oyente(evento, sesion);
    },
    /** Fija el error que devolverá el próximo `signInWithOtp`. */
    responderEnlace(error: ErrorAccesoFalso | null) {
      errorDeEnlace = error;
    },
    /** Fija el error que devolverá el próximo `signInWithPassword`. */
    responderClave(error: ErrorAccesoFalso | null) {
      errorDeClave = error;
    },
    /** Cuántos oyentes quedan suscritos (para comprobar la baja). */
    oyentes() {
      return oyentes.length;
    },
  };
}

export type ClienteFalso = ReturnType<typeof crearClienteFalso>;
