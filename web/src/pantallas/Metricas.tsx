/**
 * Auditoría del último lote publicado del modelo predictivo (§5.7 · `T8`).
 *
 * Muestra exclusivamente agregados del lote (SVM RBF C=0.1, partición temporal,
 * umbral fijado por F2 en validación) junto a una guía breve de interpretación
 * para la sustentación. Nunca expone filas ni puntajes por equipaje (`S13`).
 */
import type { MetricasModelo } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaCortaUtc, numero, RUTA_METRICAS } from "./formato";

export function Metricas({ token }: { token: string }) {
  const { activo, manejadores } = useActividadPanel();
  const { sobre, error, cargando } = usePolling<MetricasModelo>(
    token === "" ? null : RUTA_METRICAS,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  return (
    <Panel
      eyebrow="Auditoría offline"
      titulo="Métricas del modelo"
      ruta="GET /api/v1/modelo/metricas"
      descripcion="Resumen del último lote publicado del clasificador SVM RBF. Solo agregados del lote, sin datos por equipaje."
      ariaBusy={cargando}
      manejadores={manejadores}
    >
      {token === "" ? (
        <SinToken />
      ) : (
        <Sobre<MetricasModelo>
          sobre={sobre}
          error={error}
          cargando={cargando}
          mensajeVacio="Todavía no hay un lote de métricas publicado en este despliegue."
        >
          {(datos, exitoso) => (
            <>
              <div className="kpi-grid">
                <div className="kpi-card">
                  <span className="kpi-etiqueta">F2 en validación</span>
                  <span className="kpi-valor">{numero(datos.f2_validacion, 4)}</span>
                  <span className="kpi-sub">Prioriza detectar incidencias (recall)</span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-etiqueta">Precisión promedio (AP)</span>
                  <span className="kpi-valor">{numero(datos.ap_validacion, 4)}</span>
                  <span className="kpi-sub">Área precisión-recall temporal</span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-etiqueta">Umbral fijado</span>
                  <span className="kpi-valor">{numero(datos.umbral, 4)}</span>
                  <span className="kpi-sub">Margen SVM (no probabilidad)</span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-etiqueta">Puntajes publicados</span>
                  <span className="kpi-valor">{numero(datos.puntajes_publicados)}</span>
                  <span className="kpi-sub">
                    Legibles hoy: {datos.puntajes_legibles ? "Sí" : "No"}
                  </span>
                </div>
              </div>

              <dl className="datos-resumen">
                <div className="dato-par">
                  <dt>Modelo y versión</dt>
                  <dd className="mono">
                    {datos.modelo} · {datos.version_modelo}
                  </dd>
                </div>
                <div className="dato-par">
                  <dt>Partición publicada</dt>
                  <dd>{datos.particion}</dd>
                </div>
                <div className="dato-par">
                  <dt>Filas (entren. / valid. / prueba)</dt>
                  <dd className="tabular">
                    {numero(datos.filas_entrenamiento)} / {numero(datos.filas_validacion)} /{" "}
                    {numero(datos.filas_prueba)}
                  </dd>
                </div>
                <div className="dato-par">
                  <dt>Evidencias registradas</dt>
                  <dd className="tabular">{numero(datos.evidencias_registradas)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Calculado en</dt>
                  <dd>{fechaCortaUtc(datos.calculado_en)}</dd>
                </div>
              </dl>

              <details className="bloque-plegable">
                <summary>Cómo interpretar estas métricas</summary>
                <div className="bloque-plegable-cuerpo">
                  <dl className="guia-metricas">
                    <div>
                      <dt>¿Por qué F2 en validación?</dt>
                      <dd>
                        F2 pondera más el <em>recall</em> que la precisión pura: en equipaje importa
                        más detectar incidencias reales a tiempo que evitar una revisión adicional.
                        El umbral se fija en validación para no filtrar información de prueba.
                      </dd>
                    </div>
                    <div>
                      <dt>¿Qué es el umbral fijado?</dt>
                      <dd>
                        Es un margen de la función de decisión del SVM RBF (no una probabilidad
                        entre 0 y 1). Superar el umbral es una señal orientativa para el operador,
                        nunca una decisión automática.
                      </dd>
                    </div>
                    <div>
                      <dt>¿Qué significa «Legibles hoy: Sí / No»?</dt>
                      <dd>
                        Indica si en la base actual existe algún puntaje con evidencia publicada
                        antes de la marca temporal de una alerta (<code>observado_en &lt;= fecha_alerta_utc</code>).
                        Si las alertas son anteriores a la publicación, el sistema mantiene{" "}
                        <code>No</code> para evitar fuga temporal.
                      </dd>
                    </div>
                  </dl>
                </div>
              </details>

              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      )}
    </Panel>
  );
}
