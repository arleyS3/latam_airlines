/**
 * Barra de progreso de las 6 etapas canónicas del equipaje (`AGENT.md` §2).
 *
 * Marca como confirmadas únicamente las etapas presentes en `historial`,
 * destaca la correspondiente a `ultimo_escaneo` y presenta el resto de forma
 * neutra («Sin lectura al corte»), respetando que ausencia de escaneo no
 * significa pérdida.
 */
import type { Escaneo } from "../api/esquema";

export const ETAPAS_EQUIPAJE = [
  { clave: "CHECKIN", etiqueta: "Check-in" },
  { clave: "CLASIFICACION_ORIGEN", etiqueta: "Clasificación origen" },
  { clave: "CARGA_CONFIRMADA", etiqueta: "Carga en avión" },
  { clave: "DESCARGA_CONFIRMADA", etiqueta: "Descarga" },
  { clave: "CLASIFICACION_DESTINO", etiqueta: "Clasificación destino" },
  { clave: "INGRESO_FAJA", etiqueta: "Faja de entrega" },
] as const;

export function ProgresoEquipaje({
  historial,
  ultimoEscaneo,
}: {
  historial: readonly Escaneo[];
  ultimoEscaneo: Escaneo | null;
}) {
  const confirmadas = new Set(historial.map((item) => item.tipo_evento));
  const tipoActual = ultimoEscaneo?.tipo_evento ?? null;
  const totalConfirmadas = ETAPAS_EQUIPAJE.filter((etapa) => confirmadas.has(etapa.clave)).length;

  return (
    <section className="progreso-etapas-bloque" aria-label="Progreso del recorrido del equipaje">
      <div className="progreso-etapas-cabecera">
        <p className="eyebrow">Ciclo de 6 etapas confirmadas</p>
        <span className="micro tabular">
          {totalConfirmadas} de {ETAPAS_EQUIPAJE.length} confirmadas al corte
        </span>
      </div>

      <ol className="progreso-etapas">
        {ETAPAS_EQUIPAJE.map((etapa, indice) => {
          const esActual = tipoActual === etapa.clave;
          const esConfirmada = confirmadas.has(etapa.clave);
          const estado = esActual ? "actual" : esConfirmada ? "confirmada" : "pendiente";

          return (
            <li
              key={etapa.clave}
              className={`etapa-item etapa-${estado}`}
              data-estado={estado}
              aria-current={esActual ? "step" : undefined}
            >
              <span className="etapa-marca" aria-hidden="true">
                {esConfirmada ? "✓" : indice + 1}
              </span>
              <div className="etapa-texto">
                <strong className="etapa-etiqueta">{etapa.etiqueta}</strong>
                <span className="etapa-estado">
                  {esActual ? "Última lectura" : esConfirmada ? "Confirmada" : "Sin lectura"}
                </span>
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
