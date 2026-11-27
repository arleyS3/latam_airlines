/**
 * Aplicación de prueba del piloto LATAM Equipaje (§9).
 *
 * Dos paneles, no una lista plana: **pasajero** (estado del equipaje y Copiloto)
 * y **operador** (alertas, simulación, métricas, perfil y salud). El token de
 * Supabase Auth es una herramienta local: solo se guarda en `localStorage` y
 * jamás se registra ni se escribe en un archivo.
 */
import { useEffect, useState } from "react";

import { CampoToken, CLAVE_TOKEN, leerTokenGuardado } from "./componentes/CampoToken";
import { Operador } from "./pantallas/Operador";
import { Pasajero } from "./pantallas/Pasajero";

type Panel = "pasajero" | "operador";

export function App() {
  const [token, setToken] = useState(leerTokenGuardado);
  const [panel, setPanel] = useState<Panel>("pasajero");

  useEffect(() => {
    try {
      if (token === "") window.localStorage.removeItem(CLAVE_TOKEN);
      else window.localStorage.setItem(CLAVE_TOKEN, token);
    } catch {
      // Modo privado o almacenamiento bloqueado: la app sigue funcionando en memoria.
    }
  }, [token]);

  return (
    <div className="aplicacion">
      <header className="cabecera">
        <p className="marca">
          LATAM <span>Equipaje</span>
        </p>
        <h1>Panel de prueba · contrato v1</h1>
        <p className="subtitulo">
          Polling cada 15 s (10 s con el panel activo), sin WebSockets; los datos se reemplazan
          íntegros con el sobre y un <code>304</code> no re-renderiza.
        </p>
        <CampoToken token={token} onCambio={setToken} />
      </header>

      <nav className="paneles" aria-label="Paneles del piloto">
        <button
          type="button"
          className="boton-panel"
          aria-pressed={panel === "pasajero"}
          onClick={() => setPanel("pasajero")}
        >
          <span>Panel del pasajero</span>
          <small>Estado del equipaje · Copiloto</small>
        </button>
        <button
          type="button"
          className="boton-panel"
          aria-pressed={panel === "operador"}
          onClick={() => setPanel("operador")}
        >
          <span>Panel del operador</span>
          <small>Alertas · decisión · simulación · métricas · perfil</small>
        </button>
      </nav>

      <main>{panel === "pasajero" ? <Pasajero token={token} /> : <Operador token={token} />}</main>

      <footer className="pie">
        <p>
          Frontend de prueba. Los tipos se generan desde el OpenAPI del servicio
          (<code>web/src/api/tipos.gen.ts</code>) y nunca se editan a mano: usa el comando de
          §4.4 para regenerarlos.
        </p>
      </footer>
    </div>
  );
}
