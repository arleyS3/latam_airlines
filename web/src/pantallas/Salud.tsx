/**
 * Healthcheck del servicio (§5): `GET /api/v1/salud` no exige token, no lee la
 * base de datos y responde con `meta.origen = "servicio"`.
 */
import type { EstadoSalud } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, Sobre } from "../componentes/Sobre";
import { RUTA_SALUD } from "./formato";

export function Salud({ token }: { token: string }) {
  const { activo, manejadores } = useActividadPanel();
  const { sobre, error, cargando } = usePolling<EstadoSalud>(
    RUTA_SALUD,
    token,
    INTERVALO_REPOSO_MS,
    { activo, sinToken: true },
  );

  return (
    <Panel
      eyebrow="Disponibilidad"
      titulo="Estado del servicio"
      ruta="GET /api/v1/salud"
      descripcion="Verificación pública del proceso FastAPI."
      ariaBusy={cargando}
      manejadores={manejadores}
    >
      <Sobre<EstadoSalud> sobre={sobre} error={error} cargando={cargando}>
        {(datos, exitoso) => (
          <>
            <dl className="datos-resumen">
              <div className="dato-par">
                <dt>Estado</dt>
                <dd>{datos.estado}</dd>
              </div>
              <div className="dato-par">
                <dt>Versión publicada</dt>
                <dd className="mono">{datos.version}</dd>
              </div>
            </dl>
            <PieMeta meta={exitoso.meta} />
          </>
        )}
      </Sobre>
    </Panel>
  );
}
