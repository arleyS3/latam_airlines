/**
 * Pruebas de la pantalla de acceso (`web/src/componentes/Acceso.tsx`):
 * nueve estados alcanzables y renderizados, sin red y sin secretos en pantalla.
 *
 * `@supabase/supabase-js` está mockeado (`web/src/pruebas/supabaseFalso.ts`).
 * Los correos son marcadores (`@ejemplo.test`) y los tokens, cadenas cortas
 * falsas. Ninguna prueba imprime ni compara un JWT.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const caja = vi.hoisted(() => ({ cliente: null as unknown }));

vi.mock("@supabase/supabase-js", async () => {
  const { crearClienteFalso } = await import("./supabaseFalso");
  const cliente = crearClienteFalso();
  caja.cliente = cliente;
  return { createClient: () => cliente };
});

import { Acceso, motivoDeEnlace } from "../componentes/Acceso";
import type { ClienteFalso } from "./supabaseFalso";

const URL_ACCESO = "https://acceso.prueba.test";
const CLAVE_FALSA = "clave-anon-falsa-de-prueba";
const CORREO = "pasajero@ejemplo.test";

function falso(): ClienteFalso {
  return caja.cliente as ClienteFalso;
}

function escribirCorreo(valor: string) {
  fireEvent.change(screen.getByLabelText(/correo electrónico/i), { target: { value: valor } });
}

function enviar() {
  fireEvent.click(screen.getByRole("button", { name: /enviarme el enlace/i }));
}

beforeEach(() => {
  vi.stubEnv("VITE_SUPABASE_URL", URL_ACCESO);
  vi.stubEnv("VITE_SUPABASE_ANON_KEY", CLAVE_FALSA);
  falso().responderEnlace(null);
  falso().auth.signInWithOtp.mockClear();
  window.history.replaceState(null, "", "/");
});

describe("Acceso · estados", () => {
  it("sin configuración dice qué variable falta y nunca su valor", () => {
    vi.stubEnv("VITE_SUPABASE_URL", "");

    render(<Acceso />);

    expect(screen.getByRole("heading", { name: /falta configurar el acceso/i })).toBeInTheDocument();
    expect(screen.getByText(/VITE_SUPABASE_URL/u)).toBeInTheDocument();
    expect(screen.queryByText(/VITE_SUPABASE_ANON_KEY/u)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain(CLAVE_FALSA);
    expect(screen.queryByRole("button", { name: /enviarme el enlace/i })).not.toBeInTheDocument();
  });

  it("en reposo pide solo el correo con un enlace de un solo uso", () => {
    render(<Acceso />);

    expect(screen.getByRole("heading", { name: /entrá con tu correo/i })).toBeInTheDocument();
    const campo = screen.getByLabelText(/correo electrónico/i);
    expect(campo).toHaveAttribute("type", "email");
    expect(campo).toHaveAttribute("autocomplete", "email");
    expect(screen.getByRole("button", { name: /enviarme el enlace/i })).toBeEnabled();
    expect(screen.getByText(/no hay contraseña que recordar/i)).toBeInTheDocument();
  });

  it("rechaza un correo sin dominio antes de pedir el enlace", async () => {
    render(<Acceso />);

    escribirCorreo("ana.piloto@");
    enviar();

    const error = await screen.findByRole("alert");
    expect(error).toHaveTextContent(/falta el dominio/i);
    expect(screen.getByLabelText(/correo electrónico/i)).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByLabelText(/correo electrónico/i)).toHaveAttribute(
      "aria-describedby",
      expect.stringContaining("acceso-error"),
    );
    expect(falso().auth.signInWithOtp).not.toHaveBeenCalled();
  });

  it("anuncia el envío en curso y deshabilita la acción", async () => {
    falso().auth.signInWithOtp.mockImplementationOnce(() => new Promise(() => undefined));
    render(<Acceso />);

    escribirCorreo(CORREO);
    enviar();

    const boton = await screen.findByRole("button", { name: /enviando el enlace/i });
    expect(boton).toBeDisabled();
    expect(boton).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status")).toHaveTextContent(/estamos pidiendo el enlace/i);
  });

  it("tras enviar dice que se revise el correo y cómo pedir otro, sin prometer una vigencia", async () => {
    render(<Acceso />);

    escribirCorreo(CORREO);
    enviar();

    expect(await screen.findByRole("heading", { name: /revisá tu correo/i })).toBeInTheDocument();
    expect(screen.getByText(CORREO)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /pedir otro enlace/i })).toBeEnabled();
    expect(screen.getByText(/vence y sirve una sola vez/i)).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(/\b\d+\s*(minutos?|horas?)/iu);
  });

  it("explica un enlace vencido o inválido y ofrece uno nuevo", () => {
    render(<Acceso motivo="enlace_vencido" />);

    expect(screen.getByRole("alert")).toHaveTextContent(/ya no sirve/i);
    expect(screen.getByRole("button", { name: /pedir un enlace nuevo/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /volver a escribir el correo/i })).toBeInTheDocument();
    expect(screen.queryByText(/403|SIN_PERMISO/u)).not.toBeInTheDocument();
  });

  it("explica una sesión vencida como re-autenticación, no como error de permisos", () => {
    render(<Acceso motivo="sesion_vencida" />);

    expect(screen.getByRole("alert")).toHaveTextContent(/tu sesión venció/i);
    expect(screen.getByRole("button", { name: /pedir un enlace nuevo/i })).toBeInTheDocument();
  });

  it("muestra el fallo del proveedor con un reintento seguro", async () => {
    falso().responderEnlace({ message: "Failed to fetch" });
    render(<Acceso />);

    escribirCorreo(CORREO);
    enviar();

    expect(await screen.findByRole("alert")).toHaveTextContent(/no pudimos pedir el enlace/i);
    expect(screen.getByText(/SIN_RED/u)).toBeInTheDocument();
    expect(screen.getByText(/no se creó ninguna sesión/i)).toBeInTheDocument();

    falso().responderEnlace(null);
    fireEvent.click(screen.getByRole("button", { name: /reintentar/i }));

    expect(await screen.findByRole("heading", { name: /revisá tu correo/i })).toBeInTheDocument();
    expect(falso().auth.signInWithOtp).toHaveBeenCalledTimes(2);
  });

  it("anuncia que ya hay una sesión abierta y deja entrar sin esperar", () => {
    const entrar = vi.fn();
    render(<Acceso modo="autenticado" onEntrar={entrar} />);

    expect(screen.getByRole("heading", { name: /ya tenés una sesión abierta/i })).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /entrar ahora/i }));
    expect(entrar).toHaveBeenCalledTimes(1);
  });

  it("con sesión válida y sin rol lo dice con claridad y ofrece cerrar sesión", async () => {
    const salir = vi.fn(async () => undefined);
    render(<Acceso modo="sin_rol" onSalir={salir} />);

    expect(screen.getByRole("alert")).toHaveTextContent(/tu cuenta todavía no tiene permisos/i);
    expect(screen.getByText(/pasajero/i)).toBeInTheDocument();
    expect(screen.getByText(/operador/i)).toBeInTheDocument();
    expect(screen.getByText(/presentador/i)).toBeInTheDocument();
    expect(screen.queryByText(/403|SIN_PERMISO|sin permiso del servicio/iu)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /cerrar sesión/i }));
    await waitFor(() => expect(salir).toHaveBeenCalledTimes(1));
  });
});

describe("motivoDeEnlace", () => {
  it("reconoce el error que devuelve el proveedor al abrir un enlace caducado", () => {
    expect(
      motivoDeEnlace("", "#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid"),
    ).toBe("enlace_vencido");
    expect(motivoDeEnlace("?error=access_denied&error_code=otp_expired", "")).toBe("enlace_vencido");
  });

  it("no confunde una sesión recién emitida con un enlace inválido", () => {
    expect(motivoDeEnlace("", "#access_token=token-de-prueba&refresh_token=otro&type=magiclink")).toBeNull();
    expect(motivoDeEnlace("", "")).toBeNull();
  });
});
