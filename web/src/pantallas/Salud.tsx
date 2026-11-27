/**
 * Healthcheck (§5): `GET /api/v1/salud` no exige token, no lee el almacén y
 * responde con `meta.origen = "servicio"`. Se refresca con el polling de §9.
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
      titulo="Servicio"
      ruta="GET /api/v1/salud"
      descripcion="Healthcheck público: informa que el proceso responde y la versión publicada."
      ariaBusy={cargando}
      manejadores={manejadores}
    >
      <Sobre<EstadoSalud> sobre={sobre} error={error} cargando={cargando}>
        {(datos, exitoso) => (
          <>
            <dl className="datos">
              <dt>estado</dt>
              <dd>
                <strong>{datos.estado}</strong>
              </dd>
              <dt>version</dt>
              <dd>{datos.version}</dd>
            </dl>
            <PieMeta meta={exitoso.meta} />
          </>
        )}
      </Sobre>
    </Panel>
  );
}
