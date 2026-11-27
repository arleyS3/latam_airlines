/**
 * Panel del pasajero · estado de un equipaje (§5.1).
 *
 * `GET /api/v1/equipajes/{codigo}/estado` se consulta con el polling de §9 y se
 * presenta con los cinco estados de UI compartidos. El formulario solo
 * construye la ruta: los parámetros (`codigo`, `corte`) se validan en el
 * servicio y sus errores se muestran con `traza_id`.
 */
import { useState } from "react";

import type { EstadoEquipaje } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaUtc, rutaEquipaje } from "./formato";

const CODIGO_VALIDO = /^BAG-\d{6}$/u;

export function Equipaje({ token }: { token: string }) {
  const [codigo, setCodigo] = useState("BAG-000040");
  const [corte, setCorte] = useState("");
  const { activo, manejadores } = useActividadPanel();

  const codigoLimpio = codigo.trim();
  const formatoValido = CODIGO_VALIDO.test(codigoLimpio);
  const ruta = formatoValido ? rutaEquipaje(codigoLimpio, corte.trim()) : null;
  const { sobre, error, cargando } = usePolling<EstadoEquipaje>(
    ruta,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  return (
    <Panel
      titulo="Estado de un equipaje"
      ruta="GET /api/v1/equipajes/{codigo}/estado"
      descripcion="Lecturas confirmadas al corte, historial acotado a 20 eventos e incidencia visible."
      ariaBusy={cargando}
      manejadores={manejadores}
    >
      <div className="formulario">
        <label className="campo">
          Código de equipaje
          <input
            value={codigo}
            onChange={(evento) => setCodigo(evento.target.value)}
            placeholder="BAG-000040"
            spellCheck={false}
          />
        </label>
        <label className="campo">
          Corte UTC (opcional)
          <input
            value={corte}
            onChange={(evento) => setCorte(evento.target.value)}
            placeholder="2026-07-01T17:36:00Z"
            spellCheck={false}
          />
        </label>
      </div>

      {!formatoValido ? (
        <p className="sin-datos">Escribe un código con el formato BAG-000000 (seis dígitos).</p>
      ) : token === "" ? (
        <SinToken />
      ) : (
        <Sobre<EstadoEquipaje>
          sobre={sobre}
          error={error}
          cargando={cargando}
          estaVacio={(datos) => datos.ultimo_escaneo === null && datos.historial.length === 0}
          mensajeVacio="El equipaje no tiene lecturas confirmadas al corte."
        >
          {(datos, exitoso) => (
            <>
              <dl className="datos">
                <dt>equipaje_id</dt>
                <dd>{datos.equipaje_id}</dd>
                <dt>vuelo_id</dt>
                <dd>{datos.vuelo_id}</dd>
                <dt>corte_utc</dt>
                <dd>{fechaUtc(datos.corte_utc)}</dd>
                <dt>incidencia</dt>
                <dd>
                  {datos.incidencia === null ? (
                    <span className="sin-datos-en-linea">Sin incidencia visible al corte.</span>
                  ) : (
                    <>
                      {datos.incidencia.tipo_incidencia} · {datos.incidencia.estado_incidencia} ·
                      reportada {fechaUtc(datos.incidencia.fecha_reporte_utc)} ·{" "}
                      {datos.incidencia.incidencia_id}
                    </>
                  )}
                </dd>
              </dl>

              <h3>Último escaneo</h3>
              {datos.ultimo_escaneo === null ? (
                <p className="sin-datos">Sin escaneo confirmado al corte.</p>
              ) : (
                <p className="destacado">
                  {datos.ultimo_escaneo.tipo_evento} · {datos.ultimo_escaneo.nodo_id} (
                  {datos.ultimo_escaneo.aeropuerto}) ·{" "}
                  {fechaUtc(datos.ultimo_escaneo.fecha_hora_utc)} ·{" "}
                  {datos.ultimo_escaneo.tecnologia}
                </p>
              )}

              <h3>Historial ({datos.historial.length})</h3>
              {datos.historial.length === 0 ? (
                <p className="sin-datos">Sin eventos confirmados en el historial.</p>
              ) : (
                <ol className="historial">
                  {datos.historial.map((escaneo) => (
                    <li key={escaneo.evento_id}>
                      <span className="historial-fecha">{fechaUtc(escaneo.fecha_hora_utc)}</span>{" "}
                      <strong>{escaneo.tipo_evento}</strong> · {escaneo.nodo_id} (
                      {escaneo.aeropuerto}) · {escaneo.tecnologia} ·{" "}
                      <code>{escaneo.evento_id}</code>
                    </li>
                  ))}
                </ol>
              )}

              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      )}
    </Panel>
  );
}
