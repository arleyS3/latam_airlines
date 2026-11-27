/**
 * Panel común de los dos paneles del piloto (§9): `aria-busy`, foco visible y
 * la regla de intervalo activo. Con foco dentro del panel (o mientras hay una
 * mutación en vuelo) el polling baja a 10 s; al salir vuelve a 15 s.
 */
import { useState } from "react";
import type { FocusEvent, ReactNode } from "react";

export type ManejadoresPanel = {
  onFocus: () => void;
  onBlur: (evento: FocusEvent<HTMLElement>) => void;
};

/** Estado de actividad del panel: foco dentro o mutación en vuelo. */
export function useActividadPanel(): { activo: boolean; manejadores: ManejadoresPanel } {
  const [activo, setActivo] = useState(false);

  return {
    activo,
    manejadores: {
      onFocus: () => setActivo(true),
      onBlur: (evento) => {
        const destino = evento.relatedTarget as Node | null;
        if (destino === null || !evento.currentTarget.contains(destino)) setActivo(false);
      },
    },
  };
}

export type PropsPanel = {
  titulo: string;
  ruta?: string;
  descripcion?: string;
  ariaBusy?: boolean;
  manejadores?: ManejadoresPanel;
  acciones?: ReactNode;
  children: ReactNode;
};

/** Sección con cabecera, ruta del contrato y estado `aria-busy`. */
export function Panel({
  titulo,
  ruta,
  descripcion,
  ariaBusy = false,
  manejadores,
  acciones,
  children,
}: PropsPanel) {
  return (
    <section className="panel" aria-busy={ariaBusy} {...manejadores}>
      <header className="panel-cabecera">
        <div>
          <h2>{titulo}</h2>
          {ruta !== undefined && <code className="ruta-api">{ruta}</code>}
          {descripcion !== undefined && <p className="panel-descripcion">{descripcion}</p>}
        </div>
        {acciones !== undefined && <div className="panel-acciones">{acciones}</div>}
      </header>
      <div className="panel-cuerpo">{children}</div>
    </section>
  );
}
