/**
 * Pruebas de la aplicación ya autenticada (`web/src/App.tsx`): la sesión la
 * resuelve Supabase Auth y la navegación se deriva del rol de `app_metadata`
 * (`AGENT.md` §8).
 *
 * `@supabase/supabase-js` está mockeado y `fetch` se sustituye por un doble que
 * responde `304`: ninguna prueba cruza a la red. Los tokens son cadenas cortas
 * falsas.
 */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const caja = vi.hoisted(() => ({ cliente: null as unknown }));

vi.mock("@supabase/supabase-js", async () => {
  const { crearClienteFalso } = await import("./supabaseFalso");
  const cliente = crearClienteFalso();
  caja.cliente = cliente;
  return { createClient: () => cliente };
});

import { App } from "../App";
import type { ClienteFalso } from "./supabaseFalso";
import { sesionCon } from "./supabaseFalso";

const URL_ACCESO = "https://acceso.prueba.test";
const CLAVE_FALSA = "clave-anon-falsa-de-prueba";

function falso(): ClienteFalso {
  return caja.cliente as ClienteFalso;
}

/** Doble de `fetch`: todo responde `304` sin cuerpo, así que no hay red ni datos. */
function espiarFetch() {
  const fetchFalso = vi.fn(async (_url: string, _init?: RequestInit) => ({
    status: 304,
    headers: { get: () => null },
    json: async () => ({}),
  }));
  vi.stubGlobal("fetch", fetchFalso);
  return fetchFalso;
}

function rutasPedidas(fetchFalso: ReturnType<typeof espiarFetch>): string[] {
  return fetchFalso.mock.calls.map((llamada) => String(llamada[0]));
}

beforeEach(() => {
  vi.stubEnv("VITE_SUPABASE_URL", URL_ACCESO);
  vi.stubEnv("VITE_SUPABASE_ANON_KEY", CLAVE_FALSA);
  falso().fijarSesion(null);
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
});

describe("App sin sesión", () => {
  it("muestra la pantalla de acceso y no consulta la API", async () => {
    const fetchFalso = espiarFetch();

    render(<App />);

    expect(await screen.findByRole("heading", { name: /^iniciar sesión$/i })).toBeInTheDocument();
    expect(fetchFalso).not.toHaveBeenCalled();
  });

  it("explica la sesión vencida cuando el proveedor la cierra", async () => {
    falso().fijarSesion(sesionCon({ rol: "pasajero" }));
    espiarFetch();

    render(<App />);
    await screen.findByRole("button", { name: /estado de mi equipaje/i });

    act(() => {
      falso().emitir("SIGNED_OUT", null);
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(/tu sesión venció/i);
  });
});

describe("App por rol", () => {
  it("el pasajero solo llega a su equipaje y al copiloto, y el bearer sale de la sesión", async () => {
    const fetchFalso = espiarFetch();
    falso().fijarSesion(sesionCon({ rol: "pasajero" }, { token: "token-uno" }));

    render(<App />);

    expect(await screen.findByRole("button", { name: /estado de mi equipaje/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /copiloto de equipaje/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /alertas de rampa/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /simulación/i })).not.toBeInTheDocument();

    await waitFor(() => expect(fetchFalso).toHaveBeenCalled());
    expect(rutasPedidas(fetchFalso).every((ruta) => ruta.includes("/equipajes/"))).toBe(true);
    const cabeceras = (fetchFalso.mock.calls[0]?.[1] as unknown as { headers: Record<string, string> })
      .headers;
    expect(cabeceras.Authorization).toBe("Bearer token-uno");
  });

  it("el operador ve alertas, simulación, métricas y perfil, y no las pantallas del pasajero", async () => {
    espiarFetch();
    falso().fijarSesion(sesionCon({ rol: "operador", aeropuerto: "SCL" }));

    render(<App />);

    expect(await screen.findByRole("button", { name: /alertas de rampa/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /simulación/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /métricas del modelo/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /perfil de vuelo/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /copiloto de equipaje/i })).not.toBeInTheDocument();
  });

  it("el presentador solo lee alertas y estado, nunca el copiloto ni la simulación", async () => {
    espiarFetch();
    falso().fijarSesion(sesionCon({ rol: "presentador" }));

    render(<App />);

    expect(await screen.findByRole("button", { name: /alertas de rampa/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /estado de mi equipaje/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /copiloto de equipaje/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /simulación/i })).not.toBeInTheDocument();
  });

  it("una pantalla fuera del rol se explica por qué no está disponible y no se consulta", async () => {
    const fetchFalso = espiarFetch();
    falso().fijarSesion(sesionCon({ rol: "pasajero" }));
    window.history.replaceState(null, "", "/#/simulacion");

    render(<App />);

    const aviso = await screen.findByRole("alert");
    expect(aviso).toHaveTextContent(/no está disponible para tu rol/i);
    expect(aviso).toHaveTextContent(/pasajero/u);
    expect(aviso).not.toHaveTextContent(/traza_id|HTTP 40\d/u);
    expect(fetchFalso).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /volver a mi panel/i }));
    expect(await screen.findByRole("button", { name: /estado de mi equipaje/i })).toBeInTheDocument();
  });

  it("entra al panel cuando el inicio de sesión abre la sesión, avisando antes de redirigir", async () => {
    espiarFetch();
    render(<App />);
    await screen.findByRole("heading", { name: /^iniciar sesión$/i });

    act(() => {
      falso().emitir("SIGNED_IN", sesionCon({ rol: "pasajero" }));
    });

    expect(screen.getByRole("heading", { name: /ya tienes una sesión abierta/i })).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: /estado de mi equipaje/i }, { timeout: 3000 }),
    ).toBeInTheDocument();
  });

  it("cerrar sesión vuelve al acceso sin decir que la sesión venció", async () => {
    espiarFetch();
    falso().fijarSesion(sesionCon({ rol: "pasajero" }));

    render(<App />);
    await screen.findByRole("button", { name: /estado de mi equipaje/i });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /cerrar sesión/i }));
    });

    expect(await screen.findByRole("heading", { name: /^iniciar sesión$/i })).toBeInTheDocument();
    expect(screen.queryByText(/tu sesión venció/i)).not.toBeInTheDocument();
  });
});
