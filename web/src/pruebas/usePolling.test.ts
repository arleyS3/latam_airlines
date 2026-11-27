/**
 * Pruebas del contrato de polling de §9: intervalo, jitter, backoff, pausa por
 * visibilidad, `If-None-Match`/`304` sin re-render y `AbortController`.
 *
 * Se usan timers falsos y un doble de `fetch`: no hay red ni espera real.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { usePolling } from "../api/usePolling";
import type { Aviso, EstadoSalud, Meta, SobreRespuesta } from "../api/esquema";

const META: Meta = {
  api: "v1",
  corte_utc: null,
  generado_en: "2026-07-01T17:36:03Z",
  origen: "servicio",
  recurso: "salud.estado",
  traza_id: "3d9f1c44-8b27-4e6a-a1f5-6c0b2d7e9a58",
  version_datos: "no_aplica",
};

const SALUD: EstadoSalud = { estado: "ok", version: "0.1.0" };

function sobreOk(datos: EstadoSalud, avisos: Aviso[] = []): SobreRespuesta<EstadoSalud> {
  return { ok: true, datos, error: null, meta: META, avisos };
}

function respuestaFalsa(
  cuerpo: unknown,
  opciones: { status?: number; etag?: string | null } = {},
): Response {
  const headers = {
    get: (clave: string) => (clave.toLowerCase() === "etag" ? (opciones.etag ?? null) : null),
  };
  return {
    status: opciones.status ?? 200,
    headers,
    json: async () => cuerpo,
  } as unknown as Response;
}

/** Registra cada retraso programado por el hook (los timers siguen siendo falsos). */
function registrarRetrasos(): number[] {
  const programados: number[] = [];
  const setTimeoutFalso = globalThis.setTimeout;
  vi.spyOn(globalThis, "setTimeout").mockImplementation(((
    fn: TimerHandler,
    ms?: number,
    ...args: unknown[]
  ) => {
    if (typeof ms === "number") programados.push(ms);
    return setTimeoutFalso(fn, ms, ...args);
  }) as typeof globalThis.setTimeout);
  return programados;
}

async function avanzar(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function conVisibilidad(estado: DocumentVisibilityState): void {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => estado });
}

beforeEach(() => {
  vi.useFakeTimers();
  conVisibilidad("visible");
  vi.stubEnv("VITE_API_BASE_URL", "https://api.prueba.test");
});

afterEach(() => {
  vi.useRealTimers();
});

describe("usePolling", () => {
  it("escala 1, 2, 4, 8 y 15 s, mantiene el tope y reinicia al primer éxito", async () => {
    // El intervalo de reposo se configura en 60 s para distinguir el tope de
    // recuperación (15 s) del intervalo normal al volver a tener éxito.
    vi.spyOn(Math, "random").mockReturnValue(0.5); // jitter ×1: (0.8 + 0.5·0.4)
    const fetchFalso = vi.fn<() => Promise<Response>>(async () => {
      throw new TypeError("Falla de red simulada");
    });
    vi.stubGlobal("fetch", fetchFalso);

    const programados = registrarRetrasos();
    const { result } = renderHook(() => usePolling<EstadoSalud>("/api/v1/salud", "jwt", 60_000));

    // Primer ciclo (falla) y su espera de 1 s.
    await avanzar(0);
    expect(fetchFalso).toHaveBeenCalledTimes(1);
    expect(programados).toEqual([1_000]);
    expect(result.current.error).toBeInstanceOf(Error);

    for (const esperado of [2_000, 4_000, 8_000, 15_000, 15_000]) {
      const pendiente = programados.at(-1) ?? 0;
      await avanzar(pendiente);
      expect(programados.at(-1)).toBe(esperado);
    }
    expect(fetchFalso).toHaveBeenCalledTimes(6);

    // El séptimo ciclo sí responde: el backoff se reinicia al intervalo de reposo.
    fetchFalso.mockImplementation(async () => respuestaFalsa(sobreOk(SALUD), { etag: '"salud-v1"' }));
    await avanzar(15_000);
    expect(fetchFalso).toHaveBeenCalledTimes(7);
    expect(programados.at(-1)).toBe(60_000);
    expect(result.current.error).toBeNull();
    expect(result.current.sobre?.ok).toBe(true);
  });

  it("pausa el ciclo cuando la pestaña no es visible y refresca al volver", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    conVisibilidad("hidden");
    const fetchFalso = vi.fn(async () => respuestaFalsa(sobreOk(SALUD)));
    vi.stubGlobal("fetch", fetchFalso);

    const { result } = renderHook(() => usePolling<EstadoSalud>("/api/v1/salud", "jwt", 15_000));
    await avanzar(15_000);

    expect(fetchFalso).not.toHaveBeenCalled();
    expect(result.current.cargando).toBe(false);
    expect(result.current.sobre).toBeNull();

    conVisibilidad("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await avanzar(0);

    expect(fetchFalso).toHaveBeenCalledTimes(1);
    expect(result.current.sobre?.ok).toBe(true);

    // Ocultar y volver antes de que venza el temporizador: el refresco es
    // inmediato y el temporizador pendiente no deja un ciclo duplicado.
    conVisibilidad("hidden");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    conVisibilidad("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await avanzar(0);
    expect(fetchFalso).toHaveBeenCalledTimes(2);

    await avanzar(15_000);
    expect(fetchFalso).toHaveBeenCalledTimes(3);
  });

  it("no pierde el refresco al volver durante una petición en vuelo", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const programados = registrarRetrasos();
    let resolverPrimera: ((respuesta: Response) => void) | null = null;
    let llamadas = 0;
    const fetchFalso = vi.fn((_url: string, _init: RequestInit) => {
      llamadas += 1;
      if (llamadas === 1) {
        return new Promise<Response>((resolver) => {
          resolverPrimera = resolver;
        });
      }
      return Promise.resolve(respuestaFalsa(sobreOk(SALUD)));
    });
    vi.stubGlobal("fetch", fetchFalso);

    renderHook(() => usePolling<EstadoSalud>("/api/v1/salud", "jwt", 60_000));
    await avanzar(0);
    expect(fetchFalso).toHaveBeenCalledTimes(1);
    expect(resolverPrimera).toBeTypeOf("function");

    // La pestaña se oculta y vuelve mientras la petición sigue en vuelo: el
    // refresco no se pierde y tampoco se lanza una segunda petición en paralelo.
    conVisibilidad("hidden");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    conVisibilidad("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(fetchFalso).toHaveBeenCalledTimes(1);

    // Al resolverse la petición en vuelo, el refresco pendiente arranca ya
    // (espera 0), sin avanzar el intervalo de reposo de 60 s.
    await act(async () => {
      resolverPrimera?.(respuestaFalsa(sobreOk(SALUD)));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(fetchFalso).toHaveBeenCalledTimes(2);
    // Una sola espera por ciclo: 0 ms para el refresco pendiente y 60 s después.
    expect(programados).toEqual([0, 60_000]);
  });

  it("reenvía el ETag, no re-renderiza con 304 y aborta el ciclo al desmontar", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const respuestas = [
      respuestaFalsa(sobreOk(SALUD), { etag: '"salud-v1"' }),
      respuestaFalsa({}, { status: 304, etag: '"salud-v1"' }),
    ];
    const senales: (AbortSignal | null | undefined)[] = [];
    const fetchFalso = vi.fn(async (_url: string, init: RequestInit) => {
      senales.push(init.signal);
      const siguiente = respuestas.shift();
      if (siguiente === undefined) throw new Error("respuesta no prevista");
      return siguiente;
    });
    vi.stubGlobal("fetch", fetchFalso);

    let renders = 0;
    const { result, unmount } = renderHook(() => {
      renders += 1;
      return usePolling<EstadoSalud>("/api/v1/salud", "jwt", 15_000);
    });

    await avanzar(0);
    await avanzar(0); // deja asentar el `setCargando(false)` del primer ciclo
    const primera = result.current.sobre;
    expect(primera).not.toBeNull();
    expect(result.current.cargando).toBe(false);
    const rendersConDatos = renders;

    // Segundo ciclo: la petición lleva If-None-Match y responde 304.
    await avanzar(15_000);
    expect(fetchFalso).toHaveBeenCalledTimes(2);
    const segundaCabecera = (fetchFalso.mock.calls[1]?.[1] as RequestInit)
      .headers as Record<string, string>;
    expect(segundaCabecera["If-None-Match"]).toBe('"salud-v1"');

    // El 304 no reemplaza el estado ni provoca un render nuevo.
    expect(result.current.sobre).toBe(primera);
    expect(renders).toBe(rendersConDatos);

    unmount();
    expect(senales[1]?.aborted).toBe(true);
  });

  it("usa 10 s mientras el panel está activo (aria-busy o foco) y 15 s en reposo", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const fetchFalso = vi.fn(async () => respuestaFalsa(sobreOk(SALUD)));
    vi.stubGlobal("fetch", fetchFalso);
    const programados = registrarRetrasos();

    const { rerender } = renderHook(
      ({ activo }: { activo: boolean }) =>
        usePolling<EstadoSalud>("/api/v1/salud", "jwt", 15_000, { activo }),
      { initialProps: { activo: true } },
    );
    await avanzar(0);
    expect(programados.at(-1)).toBe(10_000);

    // Al perder el foco / dejar de estar ocupado, el siguiente ciclo espera 15 s.
    rerender({ activo: false });
    await avanzar(10_000);
    expect(fetchFalso).toHaveBeenCalledTimes(2);
    expect(programados.at(-1)).toBe(15_000);
  });

  it("no consulta sin token y deja el estado en «sin datos» explícito", async () => {
    const fetchFalso = vi.fn(async () => respuestaFalsa(sobreOk(SALUD)));
    vi.stubGlobal("fetch", fetchFalso);

    const { result } = renderHook(() => usePolling<EstadoSalud>("/api/v1/salud", ""));

    await avanzar(0);
    expect(fetchFalso).not.toHaveBeenCalled();
    expect(result.current.cargando).toBe(false);
    expect(result.current.sobre).toBeNull();
    expect(result.current.error).toBeNull();
  });
});
