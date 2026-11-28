/**
 * Pruebas de la experiencia mejorada del pasajero (`Equipaje`, `ProgresoEquipaje`,
 * `Copiloto` y utilidades de `formato.ts`): conversión local→UTC ISO con `Z`,
 * aceptación de códigos largos del cron, barra de 6 etapas y badge de modo IA/TF-IDF.
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ConsultaCopiloto, Escaneo, Meta, SobreRespuesta } from "../api/esquema";
import { ProgresoEquipaje } from "../componentes/ProgresoEquipaje";
import { Copiloto } from "../pantallas/Copiloto";
import {
  PATRON_EQUIPAJE,
  etiquetaModoCopiloto,
  horaLocalCorta,
  localAUtcIso,
  utcIsoALocalInput,
} from "../pantallas/formato";

const META: Meta = {
  api: "v1",
  corte_utc: "2026-07-01T17:36:00Z",
  generado_en: "2026-07-01T17:36:03Z",
  origen: "postgres",
  recurso: "copiloto.consultas",
  traza_id: "7c1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b41",
  version_datos: "semilla",
};

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("formato.ts · fechas, códigos y modo del Copiloto", () => {
  it("convierte datetime-local a ISO UTC estricto con Z y realiza ida y vuelta exacta", () => {
    const utc = "2026-07-01T17:36:00Z";
    const localInput = utcIsoALocalInput(utc);

    expect(localInput).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/u);
    expect(localAUtcIso(localInput)).toBe(utc);
    expect(localAUtcIso("")).toBe("");
    expect(localAUtcIso("no-es-fecha")).toBe("");
  });

  it("formatea hora local corta y traduce los tres modos del Copiloto", () => {
    expect(horaLocalCorta("2026-07-01T23:48:00Z")).toMatch(/^\d{2}:\d{2} hora local$/u);
    expect(horaLocalCorta("")).toBeNull();
    expect(etiquetaModoCopiloto("CLASIFICADOR_EXTERNO")).toBe("Clasificador IA");
    expect(etiquetaModoCopiloto("RESPALDO_ESTRUCTURADO")).toBe("Respaldo local TF-IDF");
    expect(etiquetaModoCopiloto("ESTRUCTURADO")).toBe("Motor local TF-IDF");
  });

  it("acepta códigos semilla de 6 dígitos y códigos largos del cron", () => {
    expect(PATRON_EQUIPAJE.test("BAG-000040")).toBe(true);
    expect(PATRON_EQUIPAJE.test("BAG-9261127183031")).toBe(true);
    expect(PATRON_EQUIPAJE.test("BAG-123")).toBe(false);
    expect(PATRON_EQUIPAJE.test("BAG-8261127183031")).toBe(false);
  });
});

describe("ProgresoEquipaje · barra de 6 etapas", () => {
  it("marca etapas confirmadas, destaca la última lectura y deja pendientes en neutro", () => {
    const historial: Escaneo[] = [
      {
        evento_id: "EVT-0000001",
        tipo_evento: "CHECKIN",
        nodo_id: "SCL01",
        aeropuerto: "SCL",
        fecha_hora_utc: "2026-07-01T17:16:00Z",
        tecnologia: "QR",
      },
      {
        evento_id: "EVT-0000002",
        tipo_evento: "CLASIFICACION_ORIGEN",
        nodo_id: "SCL02",
        aeropuerto: "SCL",
        fecha_hora_utc: "2026-07-01T18:00:00Z",
        tecnologia: "QR",
      },
      {
        evento_id: "EVT-0000003",
        tipo_evento: "CARGA_CONFIRMADA",
        nodo_id: "SCL06",
        aeropuerto: "SCL",
        fecha_hora_utc: "2026-07-01T19:12:00Z",
        tecnologia: "BLE",
      },
    ];

    render(<ProgresoEquipaje historial={historial} ultimoEscaneo={historial[2] ?? null} />);

    expect(screen.getByText("3 de 6 confirmadas al corte")).toBeInTheDocument();
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(6);
    expect(items[0]).toHaveAttribute("data-estado", "confirmada");
    expect(items[1]).toHaveAttribute("data-estado", "confirmada");
    expect(items[2]).toHaveAttribute("data-estado", "actual");
    expect(items[2]).toHaveAttribute("aria-current", "step");
    expect(items[3]).toHaveAttribute("data-estado", "pendiente");
    expect(items[4]).toHaveAttribute("data-estado", "pendiente");
    expect(items[5]).toHaveAttribute("data-estado", "pendiente");
  });
});

describe("Copiloto · chips de maletas y badge de modo", () => {
  it("sincroniza el código BAG- en la pregunta al pulsar un chip y muestra el badge de Clasificador IA", async () => {
    const respuesta: SobreRespuesta<ConsultaCopiloto> = {
      ok: true,
      datos: {
        consulta_id: "CON-90001",
        intencion: "MIXTA",
        corte_utc: "2026-07-04T22:10:00Z",
        requiere_humano: false,
        idempotente: false,
        modo: "CLASIFICADOR_EXTERNO",
        segmentos: [
          {
            tipo: "ESTADO",
            titulo: "Equipaje recibido",
            mensaje: "Última lectura confirmada: check-in en Santiago.",
            fuente: {
              tipo: "ESCANEO",
              id: "EVT-0000500",
              referencia: "Check-in · Recepción",
              url: null,
            },
          },
        ],
      },
      error: null,
      meta: META,
      avisos: [],
    };
    const fetchFalso = vi.fn(async (_url: string, _init?: RequestInit) => ({
      status: 200,
      headers: { get: () => null },
      json: async () => respuesta,
    }));
    vi.stubGlobal("fetch", fetchFalso);

    render(<Copiloto token="token-de-prueba" />);

    fireEvent.click(screen.getByRole("button", { name: "BAG-000317" }));
    expect(screen.getByLabelText(/código de equipaje/i)).toHaveValue("BAG-000317");
    expect(screen.getByLabelText(/tu consulta/i)).toHaveValue("¿Dónde está mi maleta BAG-000317?");

    fireEvent.click(screen.getByRole("button", { name: /consultar al copiloto/i }));

    expect(await screen.findByText("Clasificador IA")).toBeInTheDocument();
    expect(screen.getByText("Mixta (estado + procedimiento)")).toBeInTheDocument();
  });
});
