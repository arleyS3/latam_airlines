/**
 * Pruebas puras del cálculo de espera de §9 (`retrasoBase`, `conJitter`).
 *
 * Sin timers falsos y **sin mockear `Math.random`**: el jitter se comprueba con
 * muestras reales, así que el sobre nunca puede incumplir la envolvente ±20 % y
 * una implementación sin jitter (constante) sí falla. La cadencia de éxito y la
 * escalera de recuperación son dos reglas distintas de §9:
 *
 * - intervalo: 15 s en reposo y 10 s con el panel activo (`aria-busy` o foco);
 * - backoff ante `5xx`/red: 1, 2, 4, 8 y 15 s máximo, independiente de `activo`.
 */
import { describe, expect, it } from "vitest";

import {
  INTERVALO_ACTIVO_MS,
  INTERVALO_REPOSO_MS,
  conJitter,
  retrasoBase,
} from "../api/usePolling";

const ESCALERA = [1_000, 2_000, 4_000, 8_000, 15_000, 15_000];
const FALLOS = [1, 2, 3, 4, 5, 6];

describe("retrasoBase", () => {
  it("escala 1, 2, 4, 8 y 15 s con tope de 15 s, igual en reposo y con el panel activo", () => {
    expect(FALLOS.map((fallos) => retrasoBase(fallos, INTERVALO_REPOSO_MS, false))).toEqual(ESCALERA);
    // `activo` cambia la cadencia de éxito, nunca el tope del backoff.
    expect(FALLOS.map((fallos) => retrasoBase(fallos, INTERVALO_REPOSO_MS, true))).toEqual(ESCALERA);
  });

  it("la cadencia de éxito sí distingue 15 s de reposo y 10 s activo", () => {
    expect(INTERVALO_REPOSO_MS).toBe(15_000);
    expect(INTERVALO_ACTIVO_MS).toBe(10_000);
    expect(retrasoBase(0, INTERVALO_REPOSO_MS, false)).toBe(15_000);
    expect(retrasoBase(0, INTERVALO_REPOSO_MS, true)).toBe(10_000);
  });
});

describe("conJitter", () => {
  it("respeta la envolvente ±20 % y no devuelve siempre el mismo valor", () => {
    const base = 10_000;
    const muestras = Array.from({ length: 2_000 }, () => conJitter(base));

    expect(Math.min(...muestras)).toBeGreaterThanOrEqual(base * 0.8);
    expect(Math.max(...muestras)).toBeLessThanOrEqual(base * 1.2);
    // Una implementación sin jitter (`return retraso`) produce 2000 valores
    // idénticos y falla aquí; la correcta dispersa la muestra.
    expect(new Set(muestras).size).toBeGreaterThan(1);
  });
});
