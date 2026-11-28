/**
 * Pruebas del resumen agregado de decisiones humanas (`GET /api/v1/panel/decisiones`)
 * en `web/src/pantallas/ResumenDecisiones.tsx`. Sin red (`fetch` mockeado).
 */
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Meta, PanelDecisiones, SobreRespuesta } from "../api/esquema";
import { ResumenDecisiones } from "../pantallas/ResumenDecisiones";

const META: Meta = {
  api: "v1",
  corte_utc: null,
  generado_en: "2026-09-10T04:10:00Z",
  origen: "postgres",
  recurso: "panel.decisiones",
  traza_id: "5c1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b41",
  version_datos: "semilla",
};

const RESUMEN: PanelDecisiones = {
  aeropuerto: "LIM",
  desde_utc: null,
  total: 12,
  pendientes: 4,
  tasa_confirmacion: 0.75,
  minutos_promedio: 18,
  minutos_p90: 42,
  por_decision: { CONFIRMADA: 6, RECHAZADA: 2, ESCALADA: 4 },
  por_regla: { CARGA_SIN_ESCANEO: 7, ENTREGA_NO_CONFIRMADA: 5 },
};

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("ResumenDecisiones", () => {
  it("consulta /api/v1/panel/decisiones y renderiza KPIs y desgloses sin filas individuales", async () => {
    const sobre: SobreRespuesta<PanelDecisiones> = {
      ok: true,
      datos: RESUMEN,
      error: null,
      meta: META,
      avisos: [],
    };
    const fetchFalso = vi.fn(async (_url: string, _init?: RequestInit) => ({
      status: 200,
      headers: { get: () => '"panel-v1"' },
      json: async () => sobre,
    }));
    vi.stubGlobal("fetch", fetchFalso);

    render(<ResumenDecisiones token="token-de-prueba" />);

    expect(await screen.findByText("12")).toBeInTheDocument();
    expect(screen.getByText("Alertas pendientes").parentElement).toHaveTextContent("4");
    expect(screen.getByText("75,0 %")).toBeInTheDocument();
    expect(screen.getByText("Lima (LIM)")).toBeInTheDocument();
    expect(screen.getByText("Confirmada")).toBeInTheDocument();
    expect(screen.getByText("Falta una lectura de carga")).toBeInTheDocument();

    const url = String(fetchFalso.mock.calls[0]?.[0]);
    expect(url).toContain("/api/v1/panel/decisiones");
  });
});
