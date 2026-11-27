/**
 * Pruebas de los cinco estados de UI de §9, idénticos en ambos paneles:
 * `cargando` (esqueleto), `datos`, `datos + avisos[]`, `error` con `traza_id`
 * copiable y `sin datos` explícito (nunca un panel vacío en silencio).
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ErrorApiRespuesta } from "../api/cliente";
import type { Aviso, EstadoSalud, Meta, SobreRespuesta } from "../api/esquema";
import { Sobre } from "../componentes/Sobre";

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

function sobreCon(datos: EstadoSalud, avisos: Aviso[] = []): SobreRespuesta<EstadoSalud> {
  return { ok: true, datos, error: null, meta: META, avisos };
}

function pintar(props: {
  sobre: SobreRespuesta<EstadoSalud> | null;
  error?: Error | null;
  cargando?: boolean;
  estaVacio?: (datos: EstadoSalud) => boolean;
}) {
  return render(
    <Sobre<EstadoSalud>
      sobre={props.sobre}
      error={props.error ?? null}
      cargando={props.cargando ?? false}
      estaVacio={props.estaVacio}
      mensajeVacio="El equipaje no tiene lecturas registradas al corte."
    >
      {(datos) => <p>{`estado: ${datos.estado} · versión: ${datos.version}`}</p>}
    </Sobre>,
  );
}

beforeEach(() => {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: vi.fn(async () => undefined) },
  });
});

describe("Sobre", () => {
  it("muestra el esqueleto mientras carga sin datos", () => {
    pintar({ sobre: null, cargando: true });

    expect(screen.getByRole("status")).toHaveTextContent("Cargando");
    expect(screen.queryByText(/estado:/)).not.toBeInTheDocument();
  });

  it("renderiza los datos y la banda informativa de avisos", () => {
    pintar({
      sobre: sobreCon(SALUD, [
        { codigo: "PERFIL_RETROSPECTIVO", nivel: "info", mensaje: "El perfil describe un vuelo ya operado." },
      ]),
    });

    expect(screen.getByText("estado: ok · versión: 0.1.0")).toBeInTheDocument();
    expect(screen.getByText("PERFIL_RETROSPECTIVO")).toBeInTheDocument();
    expect(screen.getByText("El perfil describe un vuelo ya operado.")).toBeInTheDocument();
  });

  it("muestra error.mensaje con un traza_id copiable", () => {
    const error = new ErrorApiRespuesta(
      {
        codigo: "CONFLICTO_IDEMPOTENCIA",
        detalle: { campo: "decision" },
        mensaje: "La alerta ya tiene una decisión registrada.",
        traza_id: "traza-409",
      },
      409,
    );

    pintar({ sobre: null, error, cargando: false });

    expect(screen.getByRole("alert")).toHaveTextContent("La alerta ya tiene una decisión registrada.");
    expect(screen.getByText("traza-409")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Copiar traza" }));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("traza-409");
  });

  it("nunca deja un panel vacío en silencio: mensaje explícito de sin datos", () => {
    pintar({ sobre: sobreCon(SALUD), estaVacio: () => true });

    expect(screen.getByText("El equipaje no tiene lecturas registradas al corte.")).toBeInTheDocument();
    expect(screen.queryByText(/estado:/)).not.toBeInTheDocument();
  });

  it("explica que aún no hay datos cuando no hubo respuesta ni error", () => {
    pintar({ sobre: null });

    expect(screen.getByText("Sin datos todavía. Inicia sesión y vuelve a intentarlo.")).toBeInTheDocument();
  });
});
