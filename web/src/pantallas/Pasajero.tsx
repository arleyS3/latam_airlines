/**
 * Panel del pasajero: estado de su equipaje y Copiloto de Equipaje.
 * Navegación por panel (§9), no una lista plana de pestañas.
 */
import { useState } from "react";

import { Copiloto } from "./Copiloto";
import { Equipaje } from "./Equipaje";

type Seccion = "equipaje" | "copiloto";

export function Pasajero({ token }: { token: string }) {
  const [seccion, setSeccion] = useState<Seccion>("equipaje");

  return (
    <div className="pantalla">
      <nav className="subsecciones" aria-label="Secciones del panel del pasajero">
        <button
          type="button"
          aria-pressed={seccion === "equipaje"}
          onClick={() => setSeccion("equipaje")}
        >
          Estado de mi equipaje
        </button>
        <button
          type="button"
          aria-pressed={seccion === "copiloto"}
          onClick={() => setSeccion("copiloto")}
        >
          Copiloto de Equipaje
        </button>
      </nav>
      {seccion === "equipaje" ? <Equipaje token={token} /> : <Copiloto token={token} />}
    </div>
  );
}
