/**
 * Panel del operador · perfil retrospectivo del vuelo (§5.8).
 *
 * `GET /api/v1/vuelos/{vuelo_id}/perfil` describe una operación ya terminada:
 * no es un puntaje de riesgo y no predice nada. Se refresca con el polling §9.
 */
import { useState } from "react";

import type { PerfilVuelo } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaUtc, numero, rutaPerfilVuelo } from "./formato";

const VUELO_VALIDO = /^VUE-\d{4}$/u;

export function PerfilDeVuelo({ token }: { token: string }) {
  const [vueloId, setVueloId] = useState("VUE-0152");
  const { activo, manejadores } = useActividadPanel();

  const vueloLimpio = vueloId.trim();
  const formatoValido = VUELO_VALIDO.test(vueloLimpio);
  const { sobre, error, cargando } = usePolling<PerfilVuelo>(
    formatoValido ? rutaPerfilVuelo(vueloLimpio) : null,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  return (
    <Panel
      titulo="Perfil retrospectivo de un vuelo"
      ruta="GET /api/v1/vuelos/{vuelo_id}/perfil"
      descripcion="Grupo K-Means y silueta del lote, no un riesgo: describe un vuelo ya operado."
      ariaBusy={cargando}
      manejadores={manejadores}
    >
      <div className="formulario">
        <label className="campo">
          vuelo_id
          <input
            value={vueloId}
            onChange={(evento) => setVueloId(evento.target.value)}
            placeholder="VUE-0152"
            spellCheck={false}
          />
        </label>
      </div>

      {!formatoValido ? (
        <p className="sin-datos">Escribe un vuelo con el formato VUE-0000 (cuatro dígitos).</p>
      ) : token === "" ? (
        <SinToken />
      ) : (
        <Sobre<PerfilVuelo>
          sobre={sobre}
          error={error}
          cargando={cargando}
          mensajeVacio="El vuelo no tiene perfil cargado en el último lote."
        >
          {(datos, exitoso) => (
            <>
              <dl className="datos">
                <dt>vuelo_id</dt>
                <dd>{datos.vuelo_id}</dd>
                <dt>perfil</dt>
                <dd>
                  <strong>{datos.perfil}</strong>
                </dd>
                <dt>etiqueta</dt>
                <dd>{datos.etiqueta}</dd>
                <dt>silueta</dt>
                <dd>{numero(datos.silueta, 4)}</dd>
                <dt>version_modelo</dt>
                <dd>{datos.version_modelo}</dd>
                <dt>lote</dt>
                <dd>
                  <code>{datos.lote}</code>
                </dd>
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
