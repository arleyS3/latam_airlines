/**
 * Pruebas del simulador what-if de cierre de tramos (`GET /api/v1/rampa/ruta`)
 * en `web/src/pantallas/SimuladorCierre.tsx`. Sin red (`fetch` mockeado).
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { EvaluacionRuta, Meta, SobreRespuesta } from "../api/esquema";
import { SimuladorCierre } from "../pantallas/SimuladorCierre";

const META: Meta = {
  api: "v1",
  corte_utc: null,
  generado_en: "2026-09-10T04:12:00Z",
  origen: "postgres",
  recurso: "rampa.ruta",
  traza_id: "9a1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b99",
  version_datos: "semilla",
};

const EVALUACION: EvaluacionRuta = {
  origen: "LIM03",
  destino: "LIM06",
  aristas_cerradas: [{ nodo_origen: "LIM03", nodo_destino: "LIM04" }],
  nodos_cerrados: [],
  ruta_antes: {
    algoritmo: "A*",
    minutos: 4.286,
    pasos: [
      { nodo_id: "LIM03", nombre_zona: "Clasificación llegada" },
      { nodo_id: "LIM04", nombre_zona: "Inspección secundaria" },
      { nodo_id: "LIM06", nombre_zona: "Faja de entrega" },
    ],
  },
  ruta_despues: {
    algoritmo: "A*",
    minutos: 6.1,
    pasos: [
      { nodo_id: "LIM03", nombre_zona: "Clasificación llegada" },
      { nodo_id: "LIM05", nombre_zona: "Almacén temporal" },
      { nodo_id: "LIM06", nombre_zona: "Faja de entrega" },
    ],
  },
  delta_minutos: 1.814,
  aviso: null,
  explicacion: "Con el cierre simulado queda una ruta alternativa de 6,100 min (+1,814 min).",
};

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("SimuladorCierre", () => {
  it("envía origen, destino y cerrar a /api/v1/rampa/ruta y compara antes vs después", async () => {
    const sobre: SobreRespuesta<EvaluacionRuta> = {
      ok: true,
      datos: EVALUACION,
      error: null,
      meta: META,
      avisos: [],
    };
    const fetchFalso = vi.fn(async (_url: string, _init?: RequestInit) => ({
      status: 200,
      headers: { get: () => null },
      json: async () => sobre,
    }));
    vi.stubGlobal("fetch", fetchFalso);

    render(
      <SimuladorCierre
        token="token-de-prueba"
        origenInicial="LIM03"
        destinoInicial="LIM06"
        pasosRutaActual={[
          { nodo_id: "LIM03", nombre_zona: "Clasificación llegada" },
          { nodo_id: "LIM04", nombre_zona: "Inspección secundaria" },
          { nodo_id: "LIM06", nombre_zona: "Faja de entrega" },
        ]}
      />,
    );

    fireEvent.click(screen.getByText(/simular cierre de tramo/i));
    fireEvent.click(screen.getByRole("button", { name: /^simular cierre$/i }));

    expect(
      await screen.findByText(/Con el cierre simulado queda una ruta alternativa/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Almacén temporal/i)).toBeInTheDocument();
    expect(screen.getByText(/Impacto estimado: \+1,814 min/u)).toBeInTheDocument();

    const url = String(fetchFalso.mock.calls[0]?.[0]);
    expect(url).toContain("/api/v1/rampa/ruta?");
    expect(url).toContain("origen=LIM03");
    expect(url).toContain("destino=LIM06");
    expect(url).toContain("cerrar=LIM03%3ELIM04");
  });
});
