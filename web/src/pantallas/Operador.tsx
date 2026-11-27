/**
 * Panel del operador: alertas de rampa (listado, detalle y decisión),
 * simulación, métricas del modelo, perfil retrospectivo y healthcheck.
 */
import { useState } from "react";

import { Alertas } from "./Alertas";
import { Metricas } from "./Metricas";
import { PerfilDeVuelo } from "./PerfilVuelo";
import { Salud } from "./Salud";
import { Simulacion } from "./Simulacion";

type Seccion = "alertas" | "simulacion" | "metricas" | "perfil" | "salud";

const SECCIONES: { clave: Seccion; etiqueta: string }[] = [
  { clave: "alertas", etiqueta: "Alertas de rampa" },
  { clave: "simulacion", etiqueta: "Simulación" },
  { clave: "metricas", etiqueta: "Métricas del modelo" },
  { clave: "perfil", etiqueta: "Perfil de vuelo" },
  { clave: "salud", etiqueta: "Servicio" },
];

export function Operador({ token }: { token: string }) {
  const [seccion, setSeccion] = useState<Seccion>("alertas");

  return (
    <div className="pantalla">
      <nav className="subsecciones" aria-label="Secciones del panel del operador">
        {SECCIONES.map(({ clave, etiqueta }) => (
          <button
            type="button"
            key={clave}
            aria-pressed={seccion === clave}
            onClick={() => setSeccion(clave)}
          >
            {etiqueta}
          </button>
        ))}
      </nav>
      {seccion === "alertas" && <Alertas token={token} />}
      {seccion === "simulacion" && <Simulacion token={token} />}
      {seccion === "metricas" && <Metricas token={token} />}
      {seccion === "perfil" && <PerfilDeVuelo token={token} />}
      {seccion === "salud" && <Salud token={token} />}
    </div>
  );
}
