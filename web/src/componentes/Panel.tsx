/**
 * Panel común de la aplicación (§9): mantiene `aria-busy`, foco visible y
 * la regla de intervalo activo (10 s con foco o mutación en vuelo; 15 s en
 * reposo), con una cabecera limpia y serena alineada a `04-minimalista.html`.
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
  eyebrow?: string;
  ruta?: string;
  descripcion?: string;
  ariaBusy?: boolean;
  manejadores?: ManejadoresPanel;
  acciones?: ReactNode;
  children: ReactNode;
};

/** Sección minimalista con jerarquía clara y estado `aria-busy`. */
export function Panel({
  titulo,
  eyebrow,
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
        <div className="panel-cabecera-texto">
          {eyebrow !== undefined && <p className="eyebrow">{eyebrow}</p>}
          <h2 className="panel-titulo">{titulo}</h2>
          {descripcion !== undefined && <p className="panel-descripcion">{descripcion}</p>}
        </div>
        {acciones !== undefined && <div className="panel-acciones">{acciones}</div>}
      </header>
      <div className="panel-cuerpo">{children}</div>
      {ruta !== undefined && (
        <details className="detalles-tecnicos panel-ruta-tecnica">
          <summary>Contrato de consulta</summary>
          <p className="micro">
            Recurso del servicio: <code className="mono">{ruta}</code>
          </p>
        </details>
      )}
    </section>
  );
}
