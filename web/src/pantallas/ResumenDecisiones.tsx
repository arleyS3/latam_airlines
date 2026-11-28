/**
 * Resumen agregado de decisiones humanas (`GET /api/v1/panel/decisiones`).
 *
 * Muestra únicamente agregados de las alertas visibles para la identidad
 * (`operador` en su aeropuerto, `presentador` en ambos): nunca publica filas,
 * identificadores individuales ni motivos libres. Usa barras proporcionales
 * con los tokens `--chart-1..4` de `design/system.md`.
 */
import type { PanelDecisiones } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import {
  duracionMinutos,
  etiquetaAeropuerto,
  etiquetaDecision,
  etiquetaTipoAlerta,
  numero,
  porcentaje,
  RUTA_PANEL_DECISIONES,
} from "./formato";

function BarrasProporcionales({
  titulo,
  entradas,
  formatearClave,
}: {
  titulo: string;
  entradas: Record<string, number>;
  formatearClave: (clave: string) => string;
}) {
  const pares = Object.entries(entradas);
  const total = pares.reduce((acumulado, [, cantidad]) => acumulado + cantidad, 0);

  return (
    <div className="barras-bloque">
      <p className="eyebrow">{titulo}</p>
      {pares.length === 0 ? (
        <p className="micro">Sin registros en este corte.</p>
      ) : (
        <ul className="barras-lista">
          {pares.map(([clave, cantidad], indice) => {
            const proporcion = total > 0 ? Math.round((cantidad / total) * 100) : 0;
            return (
              <li className="barra-fila" key={clave}>
                <div className="barra-cabecera">
                  <span>{formatearClave(clave)}</span>
                  <span className="tabular">
                    <strong>{numero(cantidad)}</strong> ({proporcion} %)
                  </span>
                </div>
                <div className="barra-pista" aria-hidden="true">
                  <div
                    className="barra-relleno"
                    data-indice={String(indice % 4)}
                    style={{ width: `${proporcion}%` }}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function ResumenDecisiones({ token }: { token: string }) {
  const { activo, manejadores } = useActividadPanel();
  const { sobre, error, cargando } = usePolling<PanelDecisiones>(
    token === "" ? null : RUTA_PANEL_DECISIONES,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  if (token === "") {
    return <SinToken />;
  }

  return (
    <div className="panel-cuerpo" aria-busy={cargando} {...manejadores}>
      <Sobre<PanelDecisiones> sobre={sobre} error={error} cargando={cargando}>
        {(datos, exitoso) => (
          <>
            <p className="micro">
              Alcance aplicado: <strong>{etiquetaAeropuerto(datos.aeropuerto)}</strong>
              {datos.desde_utc !== null && datos.desde_utc !== undefined
                ? ` · desde ${datos.desde_utc}`
                : " · todo el historial disponible"}
            </p>

            <div className="kpi-grid">
              <div className="kpi-card">
                <span className="kpi-etiqueta">Decisiones registradas</span>
                <span className="kpi-valor">{numero(datos.total)}</span>
                <span className="kpi-sub">Total en tu alcance</span>
              </div>
              <div className="kpi-card">
                <span className="kpi-etiqueta">Alertas pendientes</span>
                <span className="kpi-valor">{numero(datos.pendientes)}</span>
                <span className="kpi-sub">Esperando confirmación humana</span>
              </div>
              <div className="kpi-card">
                <span className="kpi-etiqueta">Tasa de confirmación</span>
                <span className="kpi-valor">{porcentaje(datos.tasa_confirmacion)}</span>
                <span className="kpi-sub">Sobre cerradas (excluye escaladas)</span>
              </div>
              <div className="kpi-card">
                <span className="kpi-etiqueta">Tiempo medio / P90</span>
                <span className="kpi-valor">{duracionMinutos(datos.minutos_promedio)}</span>
                <span className="kpi-sub">P90: {duracionMinutos(datos.minutos_p90)}</span>
              </div>
            </div>

            <div className="barras-grid">
              <BarrasProporcionales
                titulo="Por tipo de decisión"
                entradas={datos.por_decision}
                formatearClave={etiquetaDecision}
              />
              <BarrasProporcionales
                titulo="Por regla operativa"
                entradas={datos.por_regla}
                formatearClave={etiquetaTipoAlerta}
              />
            </div>

            <PieMeta meta={exitoso.meta} />
          </>
        )}
      </Sobre>
    </div>
  );
}
