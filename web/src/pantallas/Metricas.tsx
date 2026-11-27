/**
 * Panel del operador · métricas del modelo predictivo (§5.7).
 *
 * `GET /api/v1/modelo/metricas` publica la auditoría del último lote publicado
 * (agregados, sin datos por fila) y se refresca con el polling de §9.
 */
import type { MetricasModelo } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaUtc, numero, RUTA_METRICAS, siNo } from "./formato";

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
      titulo="Métricas del modelo"
      ruta="GET /api/v1/modelo/metricas"
      descripcion="Último lote publicado del SVM RBF: agregados de entrenamiento, validación y prueba. No hay datos por fila."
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
          mensajeVacio="Todavía no hay un lote de métricas publicado."
        >
          {(datos, exitoso) => (
            <>
              <dl className="datos">
                <dt>modelo</dt>
                <dd>{datos.modelo}</dd>
                <dt>version_modelo</dt>
                <dd>{datos.version_modelo}</dd>
                <dt>particion</dt>
                <dd>{datos.particion}</dd>
                <dt>umbral</dt>
                <dd>{numero(datos.umbral, 4)}</dd>
                <dt>filas_entrenamiento</dt>
                <dd>{numero(datos.filas_entrenamiento)}</dd>
                <dt>filas_validacion</dt>
                <dd>{numero(datos.filas_validacion)}</dd>
                <dt>filas_prueba</dt>
                <dd>{numero(datos.filas_prueba)}</dd>
                <dt>f2_validacion</dt>
                <dd>{numero(datos.f2_validacion, 4)}</dd>
                <dt>ap_validacion</dt>
                <dd>{numero(datos.ap_validacion, 4)}</dd>
                <dt>puntajes_publicados</dt>
                <dd>{numero(datos.puntajes_publicados)}</dd>
                <dt>evidencias_registradas</dt>
                <dd>{numero(datos.evidencias_registradas)}</dd>
                <dt>puntajes_legibles</dt>
                <dd>{siNo(datos.puntajes_legibles)}</dd>
                <dt>calculado_en</dt>
                <dd>{fechaUtc(datos.calculado_en)}</dd>
              </dl>
              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      )}
    </Panel>
  );
}
