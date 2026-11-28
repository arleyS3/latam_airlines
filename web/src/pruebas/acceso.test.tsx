/**
 * Pruebas de la pantalla de acceso (`web/src/componentes/Acceso.tsx`):
 * login con correo y contraseña, logos claro/oscuro y estados de error/sesión,
 * sin red y sin secretos en pantalla.
 *
 * `@supabase/supabase-js` está mockeado (`web/src/pruebas/supabaseFalso.ts`).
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

function escribirClave(valor: string) {
  fireEvent.change(screen.getByLabelText(/contraseña/i), { target: { value: valor } });
}

function enviar() {
  fireEvent.click(screen.getByRole("button", { name: /^iniciar sesión$/i }));
}

beforeEach(() => {
  vi.stubEnv("VITE_SUPABASE_URL", URL_ACCESO);
  vi.stubEnv("VITE_SUPABASE_ANON_KEY", CLAVE_FALSA);
  falso().responderClave(null);
  falso().auth.signInWithPassword.mockClear();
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
    expect(screen.queryByRole("button", { name: /^iniciar sesión$/i })).not.toBeInTheDocument();
  });

  it("en reposo pide correo y contraseña (sin enlace mágico) y permite ver/ocultar la contraseña", () => {
    render(<Acceso />);

    expect(screen.getByRole("heading", { name: /^iniciar sesión$/i })).toBeInTheDocument();
    const campoCorreo = screen.getByLabelText(/correo electrónico/i);
    expect(campoCorreo).toHaveAttribute("type", "email");
    expect(campoCorreo).toHaveAttribute("autocomplete", "email");

    const campoClave = screen.getByLabelText(/contraseña/i);
    expect(campoClave).toHaveAttribute("type", "password");
    expect(campoClave).toHaveAttribute("autocomplete", "current-password");

    fireEvent.click(screen.getByRole("button", { name: /^mostrar$/i }));
    expect(campoClave).toHaveAttribute("type", "text");
    fireEvent.click(screen.getByRole("button", { name: /^ocultar$/i }));
    expect(campoClave).toHaveAttribute("type", "password");

    expect(screen.getByRole("button", { name: /^iniciar sesión$/i })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /enviarme el enlace/i })).not.toBeInTheDocument();
  });

  it("rechaza un correo sin dominio antes de llamar al proveedor", async () => {
    render(<Acceso />);

    escribirCorreo("ana.piloto@");
    escribirClave("clave-demo-123");
    enviar();

    const error = await screen.findByRole("alert");
    expect(error).toHaveTextContent(/falta el dominio/i);
    expect(screen.getByLabelText(/correo electrónico/i)).toHaveAttribute("aria-invalid", "true");
    expect(falso().auth.signInWithPassword).not.toHaveBeenCalled();
  });

  it("rechaza una contraseña vacía antes de llamar al proveedor", async () => {
    render(<Acceso />);

    escribirCorreo(CORREO);
    enviar();

    const error = await screen.findByRole("alert");
    expect(error).toHaveTextContent(/escribe tu contraseña/i);
    expect(screen.getByLabelText(/contraseña/i)).toHaveAttribute("aria-invalid", "true");
    expect(falso().auth.signInWithPassword).not.toHaveBeenCalled();
  });

  it("anuncia el ingreso en curso y deshabilita la acción", async () => {
    falso().auth.signInWithPassword.mockImplementationOnce(() => new Promise(() => undefined));
    render(<Acceso />);

    escribirCorreo(CORREO);
    escribirClave("clave-demo-123");
    enviar();

    const boton = await screen.findByRole("button", { name: /ingresando/i });
    expect(boton).toBeDisabled();
    expect(boton).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status")).toHaveTextContent(/verificando tus credenciales/i);
  });

  it("envía correo y contraseña a signInWithPassword sin usar signInWithOtp", async () => {
    render(<Acceso />);

    escribirCorreo(CORREO);
    escribirClave("clave-demo-123");
    enviar();

    await waitFor(() =>
      expect(falso().auth.signInWithPassword).toHaveBeenCalledWith({
        email: CORREO,
        password: "clave-demo-123",
      }),
    );
    expect(falso().auth.signInWithOtp).not.toHaveBeenCalled();
  });

  it("explica una sesión vencida como re-autenticación, no como error de permisos", () => {
    render(<Acceso motivo="sesion_vencida" />);

    expect(screen.getByRole("alert")).toHaveTextContent(/tu sesión venció/i);
    expect(screen.getByRole("button", { name: /iniciar sesión de nuevo/i })).toBeInTheDocument();
  });

  it("muestra credenciales inválidas y permite reintentar", async () => {
    falso().responderClave({ message: "Invalid login credentials", status: 400 });
    render(<Acceso />);

    escribirCorreo(CORREO);
    escribirClave("mala-clave");
    enviar();

    expect(await screen.findByRole("alert")).toHaveTextContent(/no pudimos iniciar sesión/i);
    expect(screen.getByText(/CREDENCIALES/u)).toBeInTheDocument();
    expect(screen.getByText(/no se creó ninguna sesión/i)).toBeInTheDocument();

    falso().responderClave(null);
    fireEvent.click(screen.getByRole("button", { name: /reintentar/i }));

    await waitFor(() => expect(falso().auth.signInWithPassword).toHaveBeenCalledTimes(2));
  });

  it("anuncia que ya hay una sesión abierta y deja entrar sin esperar", () => {
    const entrar = vi.fn();
    render(<Acceso modo="autenticado" onEntrar={entrar} />);

    expect(screen.getByRole("heading", { name: /ya tienes una sesión abierta/i })).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /entrar ahora/i }));
    expect(entrar).toHaveBeenCalledTimes(1);
  });

  it("con sesión válida y sin rol lo dice con claridad y ofrece cerrar sesión", async () => {
    const salir = vi.fn(async () => undefined);
    render(<Acceso modo="sin_rol" onSalir={salir} />);

    expect(screen.getByRole("alert")).toHaveTextContent(/tu cuenta todavía no tiene permisos/i);
    expect(screen.getByRole("button", { name: /cerrar sesión/i })).toBeInTheDocument();
    expect(screen.queryByText(/403|SIN_PERMISO|sin permiso del servicio/iu)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /cerrar sesión/i }));
    await waitFor(() => expect(salir).toHaveBeenCalledTimes(1));
  });

  it("el desplegable Ingreso rápido rellena correo y clave oculta sin enviar hasta pulsar Iniciar sesión", async () => {
    vi.stubEnv("VITE_DEMO_PASSWORD", "secreto-demo-oculto");
    render(<Acceso />);

    fireEvent.click(screen.getByText(/ingreso rápido/i));
    expect(document.body.textContent).not.toContain("secreto-demo-oculto");

    fireEvent.click(screen.getByRole("button", { name: /usar cuenta de operador/i }));

    expect(screen.getByLabelText(/correo electrónico/i)).toHaveValue(
      "jensluna89+operador@gmail.com",
    );
    const campoClave = screen.getByLabelText(/contraseña/i);
    expect(campoClave).toHaveValue("secreto-demo-oculto");
    expect(campoClave).toHaveAttribute("type", "password");
    expect(falso().auth.signInWithPassword).not.toHaveBeenCalled();

    enviar();
    await waitFor(() =>
      expect(falso().auth.signInWithPassword).toHaveBeenCalledWith({
        email: "jensluna89+operador@gmail.com",
        password: "secreto-demo-oculto",
      }),
    );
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
