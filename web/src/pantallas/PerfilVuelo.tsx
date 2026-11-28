/**
 * Perfil retrospectivo del vuelo (§5.8 · `T8`).
 *
 * Muestra el grupo K-Means materializado en `interno.perfil_vuelo` e incluye
 * chips rápidos de vuelos representativos para recorrer distintos clústeres
 * durante la demostración. Describe una operación ya concluida: no es riesgo.
 */
import { useState } from "react";

import type { PerfilVuelo } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaCortaUtc, numero, rutaPerfilVuelo } from "./formato";

const VUELO_VALIDO = /^VUE-\d{4}$/u;

const VUELOS_DEMO: readonly { codigo: string; pista: string }[] = [
  { codigo: "VUE-0001", pista: "Operación estándar" },
  { codigo: "VUE-0019", pista: "Retraso elevado" },
  { codigo: "VUE-0024", pista: "Alta tasa sin clasificación" },
  { codigo: "VUE-0152", pista: "Caso de referencia" },
];

export function PerfilDeVuelo({ token }: { token: string }) {
  const [vueloId, setVueloId] = useState("VUE-0152");
  const { activo, manejadores } = useActividadPanel();

  const vueloLimpio = vueloId.trim().toUpperCase();
  const formatoValido = VUELO_VALIDO.test(vueloLimpio);
  const { sobre, error, cargando } = usePolling<PerfilVuelo>(
    formatoValido ? rutaPerfilVuelo(vueloLimpio) : null,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  return (
    <Panel
      eyebrow="Análisis retrospectivo"
      titulo="Perfil de vuelo"
      ruta="GET /api/v1/vuelos/{vuelo_id}/perfil"
      descripcion="Agrupamiento K-Means de vuelos ya operados. Es descriptivo y no representa un puntaje de riesgo."
      ariaBusy={cargando}
      manejadores={manejadores}
    >
      <div>
        <p className="eyebrow">Vuelos de ejemplo para comparar clústeres</p>
        <div className="chips" role="group" aria-label="Vuelos rápidos de ejemplo">
          {VUELOS_DEMO.map(({ codigo, pista }) => {
            const seleccionado = vueloLimpio === codigo;
            return (
              <button
                type="button"
                key={codigo}
                className={seleccionado ? "chip activo" : "chip"}
                aria-pressed={seleccionado}
                onClick={() => setVueloId(codigo)}
              >
                <span className="mono">{codigo}</span> · {pista}
              </button>
            );
          })}
        </div>
      </div>

      <div className="formulario">
        <label className="campo">
          Código de vuelo
          <input
            value={vueloId}
            onChange={(evento) => setVueloId(evento.target.value)}
            placeholder="VUE-0152"
            spellCheck={false}
          />
        </label>
      </div>

      {!formatoValido ? (
        <p className="sin-datos">
          Escribe un vuelo con el formato <code className="mono">VUE-0000</code> (cuatro dígitos).
        </p>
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
              <div className="kpi-grid">
                <div className="kpi-card">
                  <span className="kpi-etiqueta">Grupo K-Means</span>
                  <span className="kpi-valor">Perfil {datos.perfil}</span>
                  <span className="kpi-sub">Vuelo {datos.vuelo_id}</span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-etiqueta">Coeficiente de silueta</span>
                  <span className="kpi-valor">{numero(datos.silueta, 4)}</span>
                  <span className="kpi-sub">Escala [-1, 1] · cohesión del clúster</span>
                </div>
              </div>

              <div className="banda-riesgo">
                <p className="eyebrow">Rasgo dominante del grupo</p>
                <p>
                  <strong>{datos.etiqueta}</strong>
                </p>
              </div>

              <dl className="datos-resumen">
                <div className="dato-par">
                  <dt>Versión del protocolo</dt>
                  <dd className="mono">{datos.version_modelo}</dd>
                </div>
                <div className="dato-par">
                  <dt>Lote</dt>
                  <dd className="mono">{datos.lote}</dd>
                </div>
                <div className="dato-par">
                  <dt>Calculado en</dt>
                  <dd>{fechaCortaUtc(datos.calculado_en)}</dd>
                </div>
              </dl>

              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      )}
    </Panel>
  );
}
