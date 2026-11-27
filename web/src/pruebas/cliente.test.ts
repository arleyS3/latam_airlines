/**
 * Pruebas del cliente único de §9 (`pedir<T>`): un solo punto de parseo para las
 * nueve rutas publicadas, `304` sin parseo y el error del sobre como excepción.
 *
 * `fetch` se sustituye por un doble; no hay red ni servidor.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ErrorApiRespuesta, pedir } from "../api/cliente";
import type { Aviso, Meta, SobreRespuesta } from "../api/esquema";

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

const AVISOS: Aviso[] = [
  { codigo: "RESPUESTA_MIXTA", nivel: "info", mensaje: "La respuesta combina estado y procedimiento." },
];

function respuestaFalsa(
  cuerpo: unknown,
  opciones: { status?: number; etag?: string | null } = {},
): { respuesta: Response; json: ReturnType<typeof vi.fn> } {
  const json = vi.fn(async () => cuerpo);
  const headers = {
    get: vi.fn((clave: string) => (clave.toLowerCase() === "etag" ? (opciones.etag ?? null) : null)),
  };
  const respuesta = { status: opciones.status ?? 200, headers, json } as unknown as Response;
  return { respuesta, json };
}

function sobreOk<T>(datos: T): SobreRespuesta<T> {
  return { ok: true, datos, error: null, meta: META, avisos: AVISOS };
}

function espiarFetch(respuesta: Response) {
  const fetchFalso = vi.fn(async (_url: string, _init: RequestInit) => respuesta);
  vi.stubGlobal("fetch", fetchFalso);
  return fetchFalso;
}

function peticionNumero(
  fetchFalso: ReturnType<typeof espiarFetch>,
  indice: number,
): { url: string; init: RequestInit } {
  const llamada = fetchFalso.mock.calls[indice];
  if (llamada === undefined) throw new Error(`Falta la petición número ${indice}`);
  return { url: llamada[0], init: llamada[1] };
}

beforeEach(() => {
  vi.stubEnv("VITE_API_BASE_URL", `${BASE}/`);
});

describe("pedir", () => {
  it("mapea 304 a sin_cambios sin parsear el cuerpo", async () => {
    const { respuesta, json } = respuestaFalsa({}, { status: 304, etag: '"estado-v1"' });
    espiarFetch(respuesta);

    const resultado = await pedir("/api/v1/equipajes/BAG-000040/estado", {
      token: "jwt-de-prueba",
      etag: '"estado-v1"',
    });

    expect(resultado).toEqual({ tipo: "sin_cambios", etag: '"estado-v1"' });
    expect(json).not.toHaveBeenCalled();
  });

  it("lanza ErrorApiRespuesta con codigo y traza_id cuando ok es false", async () => {
    const sobre: SobreRespuesta<never> = {
      ok: false,
      datos: null,
      error: {
        codigo: "CONFLICTO_IDEMPOTENCIA",
        detalle: { campo: "decision", motivo: "ya_decidida" },
        mensaje: "La alerta ya tiene una decisión registrada.",
        traza_id: "traza-409",
      },
      meta: META,
      avisos: [],
    };
    espiarFetch(respuestaFalsa(sobre, { status: 409 }).respuesta);

    const fallo: unknown = await pedir("/api/v1/rampa/alertas/ALT-00011/decision", {
      token: "jwt-de-prueba",
      metodo: "POST",
      cuerpo: { decision: "CONFIRMADA" },
      idempotencyKey: "0d1f6a3c-1b2a-4c3d-8e4f-5a6b7c8d9e0f",
    }).then(
      () => null,
      (error: unknown) => error,
    );

    expect(fallo).toBeInstanceOf(ErrorApiRespuesta);
    const error = fallo as ErrorApiRespuesta;
    expect(error.http).toBe(409);
    expect(error.message).toBe("La alerta ya tiene una decisión registrada.");
    expect(error.sobre.codigo).toBe("CONFLICTO_IDEMPOTENCIA");
    expect(error.sobre.traza_id).toBe("traza-409");
  });

  it("envía Idempotency-Key y If-None-Match solo cuando se aportan", async () => {
    const { respuesta } = respuestaFalsa(sobreOk({ estado: "ok", version: "0.1.0" }), {
      etag: '"salud-v1"',
    });
    const fetchFalso = espiarFetch(respuesta);

    const lectura = await pedir<{ estado: "ok"; version: string }>("/api/v1/salud", {
      token: "jwt-de-prueba",
    });

    expect(lectura).toEqual({
      tipo: "datos",
      sobre: sobreOk({ estado: "ok", version: "0.1.0" }),
      etag: '"salud-v1"',
    });
    const primera = peticionNumero(fetchFalso, 0);
    expect(fetchFalso).toHaveBeenCalledTimes(1);
    expect(primera.url).toBe(`${BASE}/api/v1/salud`);
    expect(primera.init.method).toBe("GET");
    expect(primera.init.body).toBeUndefined();
    expect(primera.init.headers).toEqual({
      Authorization: "Bearer jwt-de-prueba",
      Accept: "application/json",
    });

    const mutacion = await pedir("/api/v1/simulacion/avanzar", {
      token: "jwt-de-prueba",
      metodo: "POST",
      cuerpo: { pasos: 1, hasta_utc: null },
      etag: '"sim-v1"',
      idempotencyKey: "0d1f6a3c-1b2a-4c3d-8e4f-5a6b7c8d9e0f",
    });

    expect(mutacion.tipo).toBe("datos");
    const segunda = peticionNumero(fetchFalso, 1);
    expect(segunda.url).toBe(`${BASE}/api/v1/simulacion/avanzar`);
    expect(segunda.init.method).toBe("POST");
    expect(segunda.init.body).toBe(JSON.stringify({ pasos: 1, hasta_utc: null }));
    expect(segunda.init.headers).toEqual({
      Authorization: "Bearer jwt-de-prueba",
      Accept: "application/json",
      "Content-Type": "application/json",
      "If-None-Match": '"sim-v1"',
      "Idempotency-Key": "0d1f6a3c-1b2a-4c3d-8e4f-5a6b7c8d9e0f",
    });
  });
});
