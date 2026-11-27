/**
 * Campo del token de Supabase Auth: **herramienta local de prueba**.
 *
 * El token solo vive en el `localStorage` de este navegador y en el estado de
 * React. No se registra en consola, no se escribe en ningún archivo, no viaja
 * en mensajes de error y no se incluye en la URL: la única salida es la
 * cabecera `Authorization` que arma `pedir` (§9).
 */
import { useState } from "react";

export const CLAVE_TOKEN = "latam-equipaje.token-prueba";

/** Lee el token persistido; una cuota o modo restringido no rompe la app. */
export function leerTokenGuardado(): string {
  try {
    return window.localStorage.getItem(CLAVE_TOKEN) ?? "";
  } catch {
    return "";
  }
}

export type PropsCampoToken = {
  token: string;
  onCambio: (token: string) => void;
};

/** Campo de token con nota explícita de herramienta local. */
export function CampoToken({ token, onCambio }: PropsCampoToken) {
  const [visible, setVisible] = useState(false);

  return (
    <div className="campo-token">
      <p className="insignia-aviso">Herramienta local de prueba</p>
      <label className="campo">
        Token de Supabase Auth (JWT)
        <input
          type={visible ? "text" : "password"}
          value={token}
          autoComplete="off"
          spellCheck={false}
          placeholder="Pega aquí el access_token del usuario de prueba"
          onChange={(evento) => onCambio(evento.target.value)}
        />
      </label>
      <div className="campo-token-acciones">
        <button type="button" className="boton-secundario" onClick={() => setVisible(!visible)}>
          {visible ? "Ocultar token" : "Mostrar token"}
        </button>
        <button type="button" className="boton-secundario" onClick={() => onCambio("")}>
          Borrar token
        </button>
      </div>
      <p className="nota">
        Solo se guarda en el <code>localStorage</code> de este navegador. No se registra en consola, no se
        escribe en archivos y no se incluye en mensajes de error.
      </p>
    </div>
  );
}
