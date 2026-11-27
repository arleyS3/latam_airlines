/**
 * Pruebas del gating de las pantallas de alertas (`web/src/pantallas/Alertas.tsx`):
 *
 * - `presentador` lee el detalle **sin `riesgo`** y **sin registrar decisiones**
 *   (`AGENT.md:839-840`: lectura sin datos personales, sin mutaciones);
 * - `operador` conserva lo que ya tenía: `riesgo` cuando el servicio lo publica
 *   y el formulario de decisión.
 *
 * `fetch` se sustituye por un doble con sobre de éxito; no hay red.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AlertaDetalle, AlertaResumen, Lista, Meta, SobreRespuesta } from "../api/esquema";
import { Alertas } from "../pantallas/Alertas";

const META: Meta = {
  api: "v1",
  corte_utc: null,
  generado_en: "2026-07-01T17:36:03Z",
  origen: "postgres",
  recurso: "rampa.alertas",
  traza_id: "3d9f1c44-8b27-4e6a-a1f5-6c0b2d7e9a58",
  version_datos: "semilla",
};

const ALERTA: AlertaResumen = {
  aeropuerto: "LIM",
  alerta_id: "ALT-000001",
  equipaje_id: "BAG-000040",
  estado_alerta: "PENDIENTE_REVISION",
  fecha_alerta_utc: "2026-07-01T17:00:00Z",
  nodo_objetivo: "NODO-9",
  prioridad: "ALTA",
  tipo_alerta: "CARGA_SIN_ESCANEO",
  ultimo_nodo_confirmado: "NODO-1",
  vuelo_id: "VUE-0152",
};

const DETALLE: AlertaDetalle = {
  ...ALERTA,
  antiguedad_min: 36,
  confirmacion_requerida: true,
  motivo: { minutos: 36, referencia_utc: "2026-07-01T16:24:00Z", texto: "Sin escaneo de carga." },
  riesgo: {
    disponible: true,
    puntaje: 0.8123,
    umbral: 0.5,
    supera_umbral: true,
    modelo: "svm-rbf",
    corte_utc: "2026-07-01T17:36:00Z",
  },
  ruta: {
    algoritmo: "A*",
    minutos: 7,
    pasos: [
      { nodo_id: "NODO-1", nombre_zona: "Bodega" },
      { nodo_id: "NODO-9", nombre_zona: "Rampa" },
    ],
  },
};

function respuesta(cuerpo: unknown): unknown {
  return {
    status: 200,
    headers: { get: (clave: string) => (clave.toLowerCase() === "etag" ? '"alertas-v1"' : null) },
    json: async () => cuerpo,
  };
}

function espiarFetch(detalle: AlertaDetalle = DETALLE) {
  const lista: SobreRespuesta<Lista<AlertaResumen>> = {
    ok: true,
    datos: { items: [ALERTA], siguiente_cursor: null },
    error: null,
    meta: META,
    avisos: [],
  };
  const unico: SobreRespuesta<AlertaDetalle> = {
    ok: true,
    datos: detalle,
    error: null,
    meta: META,
    avisos: [],
  };
  const fetchFalso = vi.fn(async (url: string) =>
    respuesta(String(url).includes("/rampa/alertas/") ? unico : lista),
  );
  vi.stubGlobal("fetch", fetchFalso);
  return fetchFalso;
}

async function abrirDetalle() {
  fireEvent.click(await screen.findByRole("button", { name: /ver detalle/i }));
  await screen.findByRole("heading", { name: /detalle ALT-000001/i });
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("gating de alertas", () => {
  it("el presentador lee el detalle sin riesgo y sin mutaciones", async () => {
    const fetchFalso = espiarFetch();

    render(<Alertas token="token-de-prueba" rol="presentador" aeropuerto={null} />);
    await abrirDetalle();

    expect(screen.getByText(/no se muestra/i)).toBeInTheDocument();
    expect(screen.queryByText(/0,8123|0\.8123/u)).not.toBeInTheDocument();
    expect(screen.queryByText(/umbral/iu)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /registrar decisión/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/registrar decisión/i)).not.toBeInTheDocument();

    const rutas = fetchFalso.mock.calls.map((llamada) => String(llamada[0]));
    expect(rutas.every((ruta) => !ruta.includes("/decision"))).toBe(true);
  });

  it("el operador conserva el riesgo publicado y el formulario de decisión", async () => {
    espiarFetch();

    render(<Alertas token="token-de-prueba" rol="operador" aeropuerto="LIM" />);
    await abrirDetalle();

    expect(await screen.findByText(/puntaje 0,8123/u)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /registrar decisión/i })).toBeInTheDocument();
  });

  it("el aeropuerto del operador viene de la sesión y no se elige en pantalla", async () => {
    const fetchFalso = espiarFetch();

    render(<Alertas token="token-de-prueba" rol="operador" aeropuerto="LIM" />);

    await waitFor(() => expect(fetchFalso).toHaveBeenCalled());
    const rutas = fetchFalso.mock.calls.map((llamada) => String(llamada[0]));
    expect(rutas[0]).toContain("airport=LIM");
    expect(screen.getByLabelText(/^airport$/iu)).toBeDisabled();
  });
});
