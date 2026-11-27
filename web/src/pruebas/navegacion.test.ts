/**
 * Pruebas de la navegación por rol (`web/src/pantallas/navegacion.ts`).
 *
 * La matriz de §8 (`AGENT.md:833-840`) se aplica fila por fila: cada rol recibe
 * exactamente el conjunto de pantallas que puede usar, y una pantalla fuera de
 * ese conjunto se rechaza con un motivo legible —nunca con un error de la API—.
 */
import { describe, expect, it } from "vitest";

import {
  PANTALLAS_POR_ROL,
  TITULO_PANTALLA,
  hashDePantalla,
  pantallaDeHash,
  pantallasDe,
  puedeVer,
} from "../pantallas/navegacion";
import type { Pantalla } from "../pantallas/navegacion";

const TODAS: Pantalla[] = ["equipaje", "copiloto", "alertas", "simulacion", "metricas", "perfil"];

describe("pantallas por rol", () => {
  it("el pasajero ve solo su equipaje y el copiloto", () => {
    expect([...pantallasDe("pasajero")]).toEqual(["equipaje", "copiloto"]);
    expect(puedeVer("pasajero", "alertas")).toEqual({
      permitida: false,
      motivo: expect.stringContaining("alertas de rampa"),
    });
    expect(puedeVer("pasajero", "simulacion").permitida).toBe(false);
    expect(puedeVer("pasajero", "metricas").permitida).toBe(false);
    expect(puedeVer("pasajero", "perfil").permitida).toBe(false);
  });

  it("el operador ve alertas y simulación de su aeropuerto, más métricas y perfil", () => {
    expect([...pantallasDe("operador")]).toEqual(["alertas", "simulacion", "metricas", "perfil"]);
    expect(puedeVer("operador", "equipaje").permitida).toBe(false);
    expect(puedeVer("operador", "copiloto").permitida).toBe(false);
  });

  it("el presentador es de lectura: alertas y estado, nunca copiloto ni simulación", () => {
    expect([...pantallasDe("presentador")]).toEqual(["alertas", "equipaje"]);
    expect(puedeVer("presentador", "copiloto").permitida).toBe(false);
    expect(puedeVer("presentador", "simulacion").permitida).toBe(false);
    expect(puedeVer("presentador", "metricas").permitida).toBe(false);
  });

  it("cada pantalla está concedida a algún rol y tiene título", () => {
    for (const pantalla of TODAS) {
      const roles = Object.keys(PANTALLAS_POR_ROL).filter((rol) =>
        puedeVer(rol as keyof typeof PANTALLAS_POR_ROL, pantalla).permitida,
      );
      expect(roles.length).toBeGreaterThan(0);
      expect(TITULO_PANTALLA[pantalla].length).toBeGreaterThan(0);
    }
  });

  it("explica por qué la pantalla no está disponible, sin hablar de la API", () => {
    const decision = puedeVer("pasajero", "simulacion");

    expect(decision.permitida).toBe(false);
    if (decision.permitida) throw new Error("La simulación no está concedida al pasajero");
    expect(decision.motivo).toContain("pasajero");
    expect(decision.motivo).toContain("§8");
    expect(decision.motivo).not.toMatch(/traza_id|HTTP|403/u);
  });
});

describe("rutas solicitadas por URL", () => {
  it("lee la pantalla del hash sin aceptar roles ni tokens", () => {
    expect(pantallaDeHash("#/alertas")).toBe("alertas");
    expect(pantallaDeHash("#alertas")).toBe("alertas");
    expect(pantallaDeHash("#/ALERTAS")).toBe("alertas");
    expect(pantallaDeHash("#/rol=operador")).toBeNull();
    expect(pantallaDeHash("#/inventada")).toBeNull();
    expect(pantallaDeHash("")).toBeNull();
  });

  it("escribe y vuelve a leer el mismo hash", () => {
    for (const pantalla of TODAS) {
      expect(pantallaDeHash(hashDePantalla(pantalla))).toBe(pantalla);
    }
    expect(hashDePantalla("alertas")).toBe("#/alertas");
  });
});
