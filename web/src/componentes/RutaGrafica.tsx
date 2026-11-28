/**
 * Visualización gráfica limpia de una ruta A* del Centinela (`AGENT.md` §6.1).
 *
 * Muestra los nodos conectados con flechas, tiempo estimado destacado y marca
 * explícita del nodo de inicio (último confirmado) y del nodo final (destino de
 * verificación, nunca afirmado como ubicación confirmada).
 */
import type { RutaAlerta } from "../api/esquema";
import { numero } from "../pantallas/formato";

export function RutaGrafica({
  ruta,
  compacta = false,
}: {
  ruta: RutaAlerta;
  compacta?: boolean;
}) {
  return (
    <div className={compacta ? "ruta-grafica compacta" : "ruta-grafica"}>
      <div className="ruta-grafica-cabecera">
        <span className="badge">Algoritmo {ruta.algoritmo}</span>
        <span className="ruta-tiempo tabular">{numero(ruta.minutos, 3)} min estimados</span>
        <span className="micro tabular">{ruta.pasos.length} nodos</span>
      </div>

      <ol className="ruta-nodos" aria-label="Recorrido de nodos de la ruta A*">
        {ruta.pasos.map((paso, indice) => {
          const esInicio = indice === 0;
          const esDestino = indice === ruta.pasos.length - 1;
          return (
            <li key={`${paso.nodo_id}-${indice}`} className="ruta-nodo-item">
              <div
                className={[
                  "ruta-nodo-card",
                  esInicio ? "es-inicio" : "",
                  esDestino ? "es-destino" : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
              >
                <div className="ruta-nodo-top">
                  <span className="ruta-nodo-indice">{indice + 1}</span>
                  <code className="mono ruta-nodo-codigo">{paso.nodo_id}</code>
                </div>
                <strong className="ruta-nodo-zona">{paso.nombre_zona}</strong>
                {esInicio && <span className="ruta-nodo-rol">Último confirmado</span>}
                {esDestino && <span className="ruta-nodo-rol es-destino">Destino de verificación</span>}
              </div>

              {!esDestino && (
                <span className="ruta-conector" aria-hidden="true">
                  <svg width="20" height="14" viewBox="0 0 20 14" fill="none">
                    <path
                      d="M1 7H17M17 7L12 2M17 7L12 12"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
