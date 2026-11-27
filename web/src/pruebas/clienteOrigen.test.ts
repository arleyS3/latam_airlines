/**
 * Pruebas del **modo mismo-origen** del cliente único (§9 · CORS de §8).
 *
 * `AGENT.md:825` solo concede CORS a orígenes `https` y descarta cualquier otro
 * valor, `*` incluido; por eso `http://localhost:5173` no puede hablar con la
 * API. El desarrollo usa el proxy de Vite (`web/vite.config.ts`) y el navegador
 * pide rutas **relativas** a su propio origen. Estas pruebas fijan los dos
 * modos de `VITE_API_BASE_URL` sin tocar la red: `fetch` se sustituye por un
 * doble.
 */
import { describe, expect, it, vi } from "vitest";

import { PREFIJO_API, pedir } from "../api/cliente";
import type { Meta, SobreRespuesta } from "../api/esquema";

const BASE = "https://api.prueba.test";

const META: Meta = {
  api: "v1",
  corte_utc: "2026-07-01T17:36:00Z",
  generado_en: "2026-07-01T17:36:03Z",
  origen: "postgres",
  recurso: "salud.estado",
  traza_id: "3d9f1c44-8b27-4e6a-a1f5-6c0b2d7e9a58",
  version_datos: "semilla-2026-11-18",
};

const RUTA = "/api/v1/salud";

function sobreOk<T>(datos: T): SobreRespuesta<T> {
  return { ok: true, datos, error: null, meta: META, avisos: [] };
}

function respuestaFalsa(cuerpo: unknown): Response {
  return {
    status: 200,
    headers: { get: () => null },
    json: vi.fn(async () => cuerpo),
  } as unknown as Response;
}

function espiarFetch(): ReturnType<typeof vi.fn> {
  const fetchFalso = vi.fn(async (_url: string, _init: RequestInit) =>
    respuestaFalsa(sobreOk({ estado: "ok", version: "0.1.0" })),
  );
  vi.stubGlobal("fetch", fetchFalso);
  return fetchFalso;
}

function urlDe(fetchFalso: ReturnType<typeof vi.fn>): string {
  const llamada = fetchFalso.mock.calls[0];
  if (llamada === undefined) throw new Error("El cliente no llamó a fetch");
  return llamada[0] as string;
}

describe("pedir · origen de la petición", () => {
  it("con VITE_API_BASE_URL vacía pide una ruta relativa al origen de la página", async () => {
    vi.stubEnv("VITE_API_BASE_URL", "");
    const fetchFalso = espiarFetch();

    const resultado = await pedir<{ estado: "ok"; version: string }>(RUTA, {
      token: "jwt-de-prueba",
    });

    expect(resultado.tipo).toBe("datos");
    const url = urlDe(fetchFalso);
    expect(url).toBe(`${PREFIJO_API}/salud`);
    expect(url.startsWith("/")).toBe(true);
    expect(url).not.toMatch(/^[a-z]+:\/\//u);
  });

  it("con VITE_API_BASE_URL sin definir pide una ruta relativa al origen de la página", async () => {
    vi.stubEnv("VITE_API_BASE_URL", undefined);
    const fetchFalso = espiarFetch();

    await pedir(RUTA, { token: "jwt-de-prueba" });

    expect(urlDe(fetchFalso)).toBe(`${PREFIJO_API}/salud`);
  });

  it("con una base absoluta sigue armando la URL absoluta unida", async () => {
    vi.stubEnv("VITE_API_BASE_URL", `${BASE}/`);
    const fetchFalso = espiarFetch();

    await pedir(RUTA, { token: "jwt-de-prueba" });

    expect(urlDe(fetchFalso)).toBe(`${BASE}${RUTA}`);
  });
});
