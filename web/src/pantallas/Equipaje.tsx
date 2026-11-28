/**
 * Pantalla de estado del equipaje (§5.1 · `T8`).
 *
 * Muestra únicamente lecturas `CONFIRMADO` hasta el corte efectivo en lenguaje
 * claro, con tarjeta resumen destacada, barra visual de las 6 etapas canónicas,
 * chips rápidos de maletas demo y selector amigable de corte temporal.
 * La ausencia de lectura nunca afirma pérdida (`AGENT.md` §2).
 */
import { useState } from "react";

import type { EstadoEquipaje } from "../api/esquema";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { ProgresoEquipaje } from "../componentes/ProgresoEquipaje";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import {
  ATAJOS_CORTE_DEMO,
  MALETAS_DEMO,
  PATRON_EQUIPAJE,
  etiquetaAeropuerto,
  etiquetaTipoEvento,
  fechaCortaUtc,
  horaLocalCorta,
  localAUtcIso,
  rutaEquipaje,
  utcIsoALocalInput,
} from "./formato";

function fechaConLocal(iso: string): string {
  const utc = fechaCortaUtc(iso);
  const local = horaLocalCorta(iso);
  return local !== null ? `${utc} (${local})` : utc;
}

export function Equipaje({ token }: { token: string }) {
  const [codigo, setCodigo] = useState("BAG-000040");
  const [corteLocal, setCorteLocal] = useState("");
  const { activo, manejadores } = useActividadPanel();

  const codigoLimpio = codigo.trim().toUpperCase();
  const formatoValido = PATRON_EQUIPAJE.test(codigoLimpio);
  const corteUtc = localAUtcIso(corteLocal);
  const ruta = formatoValido ? rutaEquipaje(codigoLimpio, corteUtc) : null;
  const { sobre, error, cargando } = usePolling<EstadoEquipaje>(
    ruta,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  const atajosCorte = ATAJOS_CORTE_DEMO[codigoLimpio] ?? [];

  function elegirMaleta(nueva: string): void {
    setCodigo(nueva);
    setCorteLocal("");
  }

  function aplicarAtajoUtc(utc: string): void {
    setCorteLocal(utcIsoALocalInput(utc));
  }

  return (
    <Panel
      eyebrow="Seguimiento confirmado"
      titulo="Estado de mi equipaje"
      ruta="GET /api/v1/equipajes/{codigo}/estado"
      descripcion="Consulta el último escaneo confirmado y el recorrido registrado de tu equipaje."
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
      </div>

      <div className="chips-maletas" role="group" aria-label="Maletas rápidas de demostración">
        <span className="micro">Maletas asignadas:</span>
        {MALETAS_DEMO.map((maleta) => {
          const activa = codigoLimpio === maleta;
          return (
            <button
              type="button"
              key={maleta}
              className={activa ? "chip activo" : "chip"}
              aria-pressed={activa}
              onClick={() => elegirMaleta(maleta)}
            >
              <span className="mono">{maleta}</span>
            </button>
          );
        })}
      </div>

      <details className="detalles-tecnicos">
        <summary>
          Consultar un corte temporal específico (UTC)
          {corteUtc !== "" && <span className="badge">Activo</span>}
        </summary>
        <div className="corte-controles">
          {atajosCorte.length > 0 && (
            <div>
              <p className="eyebrow">Atajos rápidos de demostración ({codigoLimpio})</p>
              <div className="chips">
                {atajosCorte.map((atajo) => {
                  const seleccionado = corteUtc === atajo.utc;
                  return (
                    <button
                      type="button"
                      key={atajo.etiqueta}
                      className={seleccionado ? "chip activo" : "chip"}
                      aria-pressed={seleccionado}
                      onClick={() => aplicarAtajoUtc(atajo.utc)}
                    >
                      {atajo.etiqueta}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="corte-fila">
            <label className="campo">
              Fecha y hora de corte (hora local)
              <input
                type="datetime-local"
                value={corteLocal}
                onChange={(evento) => setCorteLocal(evento.target.value)}
              />
            </label>
            <button
              type="button"
              className="boton-quiet"
              disabled={corteLocal === ""}
              onClick={() => setCorteLocal("")}
            >
              Limpiar corte
            </button>
          </div>

          <p className="micro">
            {corteUtc !== "" ? (
              <>
                Corte enviado al servicio (UTC): <code className="mono">{corteUtc}</code>
              </>
            ) : (
              "Sin corte manual: se consulta el estado más reciente confirmado hasta ahora."
            )}
          </p>
        </div>
      </details>

      {!formatoValido ? (
        <p className="sin-datos">
          Escribe un código válido como <code className="mono">BAG-000040</code> (6 dígitos) o un
          código del simulador (<code className="mono">BAG-9…</code>).
        </p>
      ) : token === "" ? (
        <SinToken />
      ) : (
        <Sobre<EstadoEquipaje>
          sobre={sobre}
          error={error}
          cargando={cargando}
          estaVacio={(datos) => datos.ultimo_escaneo === null && datos.historial.length === 0}
          mensajeVacio="No hay lecturas confirmadas al corte para este equipaje. La ausencia de escaneo no significa pérdida."
        >
          {(datos, exitoso) => (
            <>
              <div className="hero-pasajero">
                <span className="hero-antetitulo">
                  {datos.equipaje_id} · Vuelo {datos.vuelo_id}
                </span>
                <h3>
                  {datos.ultimo_escaneo === null
                    ? "Actualización pendiente al corte"
                    : etiquetaTipoEvento(datos.ultimo_escaneo.tipo_evento)}
                </h3>
                <p>
                  {datos.ultimo_escaneo === null
                    ? "Todavía no hay una lectura confirmada hasta este corte."
                    : `${etiquetaAeropuerto(datos.ultimo_escaneo.aeropuerto)} · ${fechaConLocal(datos.ultimo_escaneo.fecha_hora_utc)} · tecnología ${datos.ultimo_escaneo.tecnologia}`}
                </p>
              </div>

              <ProgresoEquipaje
                historial={datos.historial}
                ultimoEscaneo={datos.ultimo_escaneo}
              />

              <dl className="datos-resumen">
                <div className="dato-par">
                  <dt>Equipaje</dt>
                  <dd className="mono">{datos.equipaje_id}</dd>
                </div>
                <div className="dato-par">
                  <dt>Vuelo</dt>
                  <dd className="mono">{datos.vuelo_id}</dd>
                </div>
                <div className="dato-par">
                  <dt>Corte aplicado</dt>
                  <dd>{fechaConLocal(datos.corte_utc)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Incidencia visible</dt>
                  <dd>
                    {datos.incidencia === null
                      ? "Sin incidencia reportada"
                      : `${datos.incidencia.estado_incidencia} (${datos.incidencia.incidencia_id})`}
                  </dd>
                </div>
              </dl>

              {datos.incidencia !== null && (
                <div className="alerta-acceso" role="status">
                  <strong>Incidencia registrada: {datos.incidencia.tipo_incidencia}</strong>
                  <p>
                    Estado: {datos.incidencia.estado_incidencia} · reportada el{" "}
                    {fechaConLocal(datos.incidencia.fecha_reporte_utc)} · código{" "}
                    <span className="mono">{datos.incidencia.incidencia_id}</span>.
                  </p>
                </div>
              )}

              <div>
                <h3 className="subtitulo-seccion">
                  Recorrido confirmado ({datos.historial.length})
                </h3>
                {datos.historial.length === 0 ? (
                  <p className="sin-datos">Sin eventos confirmados en el historial al corte.</p>
                ) : (
                  <ol className="linea-tiempo">
                    {datos.historial.map((escaneo, indice) => {
                      const esReciente = indice === datos.historial.length - 1;
                      return (
                        <li
                          key={escaneo.evento_id}
                          className={
                            esReciente ? "linea-tiempo-item reciente" : "linea-tiempo-item"
                          }
                        >
                          <p className="linea-tiempo-titulo">
                            {etiquetaTipoEvento(escaneo.tipo_evento)}
                          </p>
                          <p className="micro">
                            {etiquetaAeropuerto(escaneo.aeropuerto)} ·{" "}
                            <span className="mono">{escaneo.nodo_id}</span> ·{" "}
                            {fechaConLocal(escaneo.fecha_hora_utc)} · {escaneo.tecnologia} ·{" "}
                            <span className="mono">{escaneo.evento_id}</span>
                          </p>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </div>

              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      )}
    </Panel>
  );
}
