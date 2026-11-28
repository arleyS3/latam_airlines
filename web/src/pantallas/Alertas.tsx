/**
 * Panel operativo · alertas de rampa (§5.3, §5.4, §5.6, `T6` y `T8`).
 *
 * Aplica composición Maestro–Detalle real (columna derecha sticky en escritorio):
 * - Sin alerta seleccionada: muestra la guía «Qué hago ahora».
 * - Al seleccionar una alerta: reemplaza la columna derecha por el detalle
 *   completo (motivo, ruta A* gráfica, simulador what-if, riesgo y decisión).
 * - El resumen agregado de decisiones (`GET /api/v1/panel/decisiones`) aparece
 *   destacado en la parte superior, desplegable en un clic (Opción A).
 */
import { useRef, useState } from "react";

import { pedir } from "../api/cliente";
import type {
  AlertaDetalle,
  AlertaResumen,
  DecisionEjecutada,
  DecisionRegistrada,
  Lista,
  SobreRespuesta,
  SolicitudDecision,
} from "../api/esquema";
import type { Rol } from "../api/sesion";
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import type { ErrorPolling } from "../api/usePolling";
import { CodigoCopiable } from "../componentes/CodigoCopiable";
import { nuevaClaveIdempotencia } from "../componentes/idempotencia";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { RutaGrafica } from "../componentes/RutaGrafica";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import {
  duracionMinutos,
  etiquetaAeropuerto,
  etiquetaDecision,
  etiquetaEstadoAlerta,
  etiquetaTipoAlerta,
  fechaCortaUtc,
  fechaUtc,
  numero,
  rutaAlerta,
  rutaAlertas,
  rutaDecision,
  siNo,
} from "./formato";
import { ResumenDecisiones } from "./ResumenDecisiones";
import { SimuladorCierre } from "./SimuladorCierre";

export type PropsAlertas = {
  token: string;
  rol: Rol;
  aeropuerto: string | null;
};

export function Alertas({ token, rol, aeropuerto: aeropuertoSesion }: PropsAlertas) {
  const esOperador = rol === "operador";
  const aeropuertoFijo = esOperador ? (aeropuertoSesion ?? "") : "";
  const [aeropuertoFiltro, setAeropuertoFiltro] = useState(aeropuertoFijo);
  const [estado, setEstado] = useState("");
  const [prioridad, setPrioridad] = useState("");
  const [seleccionada, setSeleccionada] = useState<string | null>(null);
  const [resumenAbierto, setResumenAbierto] = useState(false);
  const panelDerechoRef = useRef<HTMLDivElement | null>(null);
  const { activo, manejadores } = useActividadPanel();

  const aeropuertoEfectivo = esOperador ? aeropuertoFijo : aeropuertoFiltro;
  const etiquetaAlcance = etiquetaAeropuerto(aeropuertoEfectivo);
  const ruta = token === "" ? null : rutaAlertas(aeropuertoEfectivo, estado, prioridad);
  const { sobre, error, cargando } = usePolling<Lista<AlertaResumen>>(
    ruta,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  function seleccionarAlerta(alertaId: string): void {
    setSeleccionada(alertaId);
    if (window.innerWidth < 1024) {
      window.setTimeout(() => {
        panelDerechoRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 40);
    }
  }

  return (
    <div className="panel">
      <Panel
        eyebrow={esOperador ? `Centinela · ${etiquetaAlcance}` : "Vista de lectura"}
        titulo="Alertas de rampa"
        ruta="GET /api/v1/rampa/alertas?airport=…"
        descripcion={
          esOperador
            ? "Priorizadas por urgencia y hora de alerta. Selecciona un caso para ver su ruta A*, simular cierres y registrar tu confirmación."
            : "Modo solo lectura para presentación: inspecciona la bandeja, las rutas A* y el agregado de decisiones sin riesgo ni mutaciones."
        }
        ariaBusy={cargando}
        manejadores={manejadores}
      >
        <div className="formulario">
          <label className="campo">
            airport
            <select
              value={aeropuertoEfectivo}
              disabled={esOperador}
              onChange={(evento) => setAeropuertoFiltro(evento.target.value)}
            >
              {!esOperador && <option value="">Todos los aeropuertos (SCL y LIM)</option>}
              <option value="SCL">SCL · Santiago</option>
              <option value="LIM">LIM · Lima</option>
            </select>
          </label>
          <label className="campo">
            Estado
            <select value={estado} onChange={(evento) => setEstado(evento.target.value)}>
              <option value="">Todos los estados</option>
              <option value="PENDIENTE_REVISION">Pendiente de revisión</option>
              <option value="EN_REVISION">En revisión</option>
              <option value="CONFIRMADA">Confirmada</option>
              <option value="RECHAZADA">Rechazada</option>
            </select>
          </label>
          <label className="campo">
            Prioridad
            <select value={prioridad} onChange={(evento) => setPrioridad(evento.target.value)}>
              <option value="">Todas las prioridades</option>
              <option value="ALTA">Alta</option>
              <option value="MEDIA">Media</option>
            </select>
          </label>
        </div>

        {esOperador && (
          <p className="micro">
            Tu cuenta cubre solo <strong>{etiquetaAlcance}</strong>; el filtro de aeropuerto viene
            fijado desde tu sesión (§8).
          </p>
        )}

        {token !== "" && (
          <details
            className="bloque-plegable resumen-banner"
            open={resumenAbierto}
            onToggle={(evento) => setResumenAbierto(evento.currentTarget.open)}
          >
            <summary>
              <span className="resumen-banner-titulo">
                <span className="badge">Auditoría agregada</span>
                <span>Resumen de decisiones humanas ({etiquetaAlcance})</span>
              </span>
            </summary>
            {resumenAbierto && (
              <div className="bloque-plegable-cuerpo">
                <ResumenDecisiones token={token} />
              </div>
            )}
          </details>
        )}

        {token === "" ? (
          <SinToken />
        ) : (
          <Sobre<Lista<AlertaResumen>>
            sobre={sobre}
            error={error}
            cargando={cargando}
            estaVacio={(datos) => datos.items.length === 0}
            mensajeVacio="No hay alertas para este filtro en el alcance de tu cuenta."
          >
            {(datos, exitoso) => {
              const primeraPendiente =
                datos.items.find((item) => item.estado_alerta === "PENDIENTE_REVISION") ??
                datos.items[0] ??
                null;

              return (
                <>
                  <div
                    className={
                      seleccionada !== null
                        ? "alertas-layout con-detalle"
                        : "alertas-layout"
                    }
                  >
                    <div>
                      <ul className="lista-alertas">
                        {datos.items.map((alerta, indice) => {
                          const esPrioritaria =
                            indice === 0 && alerta.estado_alerta === "PENDIENTE_REVISION";
                          const abierta = seleccionada === alerta.alerta_id;

                          return (
                            <li
                              key={alerta.alerta_id}
                              data-prioridad={alerta.prioridad}
                              className={[
                                "alerta-tarjeta",
                                esPrioritaria ? "es-prioritaria" : "",
                                abierta ? "seleccionada" : "",
                              ]
                                .filter(Boolean)
                                .join(" ")}
                            >
                              <div className="alerta-top">
                                <span
                                  className={alerta.prioridad === "ALTA" ? "badge-alerta" : "badge"}
                                >
                                  {esPrioritaria
                                    ? "Requiere acción hoy"
                                    : alerta.prioridad === "ALTA"
                                      ? "Prioridad alta"
                                      : "Prioridad media"}
                                </span>
                                <span className="badge">
                                  {etiquetaEstadoAlerta(alerta.estado_alerta)}
                                </span>
                              </div>

                              <h3 className="alerta-titular">
                                {etiquetaTipoAlerta(alerta.tipo_alerta)}
                              </h3>

                              <div className="alerta-codigos">
                                <CodigoCopiable etiqueta="Equipaje" valor={alerta.equipaje_id} />
                                <CodigoCopiable etiqueta="Vuelo" valor={alerta.vuelo_id} />
                              </div>

                              <p className="alerta-resumen">
                                <strong>{etiquetaAeropuerto(alerta.aeropuerto)}</strong> · tramo{" "}
                                <code className="mono">{alerta.ultimo_nodo_confirmado}</code> →{" "}
                                <code className="mono">{alerta.nodo_objetivo}</code>
                              </p>

                              <div className="alerta-pie">
                                <p className="alerta-meta">
                                  <span className="mono">{alerta.alerta_id}</span>
                                  <span className="sep">·</span>
                                  <span>{fechaCortaUtc(alerta.fecha_alerta_utc)}</span>
                                </p>
                                <button
                                  type="button"
                                  className={abierta ? "boton-primario" : "boton-secundario"}
                                  aria-pressed={abierta}
                                  onClick={() => seleccionarAlerta(alerta.alerta_id)}
                                >
                                  {abierta ? "Detalle abierto" : "Ver detalle"}
                                </button>
                              </div>
                            </li>
                          );
                        })}
                      </ul>

                      {datos.siguiente_cursor !== null && (
                        <p className="micro">
                          Hay más alertas disponibles en tu alcance (paginación por cursor activa).
                        </p>
                      )}
                    </div>

                    <div className="alertas-panel-derecho" ref={panelDerechoRef}>
                      {seleccionada !== null ? (
                        <DetalleAlerta
                          key={seleccionada}
                          token={token}
                          rol={rol}
                          alertaId={seleccionada}
                          onCerrar={() => setSeleccionada(null)}
                        />
                      ) : (
                        primeraPendiente !== null && (
                          <aside className="siguiente-paso" aria-labelledby="titulo-que-hacer">
                            <p className="eyebrow">Qué hago ahora</p>
                            <h3 id="titulo-que-hacer">
                              {esOperador
                                ? "Empieza por la más prioritaria"
                                : "Explora el primer caso"}
                            </h3>
                            <p>
                              Abre <span className="mono">{primeraPendiente.alerta_id}</span> (
                              <span className="mono">{primeraPendiente.equipaje_id}</span>) para
                              revisar la ruta A* sugerida hacia{" "}
                              <span className="mono">{primeraPendiente.nodo_objetivo}</span>
                              {esOperador
                                ? " y registrar la confirmación de rampa con tu rol."
                                : " en modo solo lectura."}
                            </p>
                            <button
                              type="button"
                              className="boton-primario"
                              onClick={() => seleccionarAlerta(primeraPendiente.alerta_id)}
                            >
                              Abrir {primeraPendiente.alerta_id}
                            </button>
                            <p className="micro">
                              El riesgo orientativo se consulta únicamente dentro del detalle para
                              el rol operador.
                            </p>
                          </aside>
                        )
                      )}
                    </div>
                  </div>

                  <PieMeta meta={exitoso.meta} />
                </>
              );
            }}
          </Sobre>
        )}
      </Panel>
    </div>
  );
}

function DetalleAlerta({
  token,
  rol,
  alertaId,
  onCerrar,
}: {
  token: string;
  rol: Rol;
  alertaId: string;
  onCerrar: () => void;
}) {
  const esOperador = rol === "operador";
  const { activo, manejadores } = useActividadPanel();
  const [mostrarAuditoria, setMostrarAuditoria] = useState(false);
  const [mutando, setMutando] = useState(false);
  const activoPolling = activo || mutando;

  const { sobre, error, cargando } = usePolling<AlertaDetalle>(
    rutaAlerta(alertaId),
    token,
    INTERVALO_REPOSO_MS,
    { activo: activoPolling },
  );
  const detalle = sobre !== null && sobre.ok ? sobre.datos : null;
  const hayDecision = detalle !== null && !detalle.confirmacion_requerida;
  const auditoria = usePolling<DecisionRegistrada>(
    rutaDecision(alertaId),
    token,
    INTERVALO_REPOSO_MS,
    { activo: activoPolling, habilitado: esOperador && (mostrarAuditoria || hayDecision) },
  );

  return (
    <div className="panel-tarjeta detalle-fijo">
      <Panel
        eyebrow="Detalle operativo"
        titulo={`Detalle ${alertaId}`}
        ruta="GET /api/v1/rampa/alertas/{alerta_id}"
        descripcion="Ruta de verificación A*, contexto de la alerta y confirmación humana de rampa."
        ariaBusy={cargando || mutando}
        manejadores={manejadores}
        acciones={
          <button type="button" className="boton-quiet" onClick={onCerrar}>
            Cerrar detalle
          </button>
        }
      >
        <Sobre<AlertaDetalle> sobre={sobre} error={error} cargando={cargando}>
          {(datos, exitoso) => (
            <>
              <div className="alerta-codigos">
                <CodigoCopiable etiqueta="Equipaje" valor={datos.equipaje_id} />
                <CodigoCopiable etiqueta="Vuelo" valor={datos.vuelo_id} />
              </div>

              <dl className="datos-resumen">
                <div className="dato-par">
                  <dt>Aeropuerto y prioridad</dt>
                  <dd>
                    {etiquetaAeropuerto(datos.aeropuerto)} · {datos.prioridad}
                  </dd>
                </div>
                <div className="dato-par">
                  <dt>Estado actual</dt>
                  <dd>{etiquetaEstadoAlerta(datos.estado_alerta)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Antigüedad</dt>
                  <dd>{duracionMinutos(datos.antiguedad_min)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Confirmación humana</dt>
                  <dd>
                    {datos.confirmacion_requerida ? "Pendiente de rampa" : "Decisión registrada"}
                  </dd>
                </div>
              </dl>

              <div>
                <h3 className="subtitulo-seccion">Motivo operativo</h3>
                <p>{datos.motivo.texto}</p>
                <p className="micro">
                  Referencia {fechaCortaUtc(datos.motivo.referencia_utc)} ·{" "}
                  {numero(datos.motivo.minutos)} min desde la alerta ({fechaUtc(datos.fecha_alerta_utc)})
                </p>
              </div>

              <div className="panel-cuerpo">
                <h3 className="subtitulo-seccion">Ruta de verificación (A*)</h3>
                {datos.ruta === null ? (
                  <p className="sin-datos">
                    El último nodo confirmado y el destino no comparten camino activo
                    (SIN_RUTA_INTERNA).
                  </p>
                ) : (
                  <>
                    <RutaGrafica ruta={datos.ruta} />
                    <p className="micro">
                      El último paso es un destino de verificación para el personal de rampa, no una
                      confirmación automática de ubicación.
                    </p>
                  </>
                )}
              </div>

              <SimuladorCierre
                token={token}
                origenInicial={datos.ultimo_nodo_confirmado}
                destinoInicial={datos.nodo_objetivo}
                pasosRutaActual={datos.ruta?.pasos ?? []}
              />

              <div className="banda-riesgo">
                <p className="eyebrow">Riesgo orientativo</p>
                {!esOperador || datos.riesgo === null ? (
                  <p className="micro">
                    El riesgo orientativo no se muestra para este rol según la matriz de permisos
                    (§8).
                  </p>
                ) : datos.riesgo.disponible ? (
                  <p className="tabular">
                    puntaje {numero(datos.riesgo.puntaje, 4)} · umbral{" "}
                    {numero(datos.riesgo.umbral, 4)} · supera umbral:{" "}
                    <strong>{datos.riesgo.supera_umbral ? "Sí" : "No"}</strong> · modelo{" "}
                    <span className="mono">{datos.riesgo.modelo}</span> · corte{" "}
                    {fechaCortaUtc(datos.riesgo.corte_utc)}
                  </p>
                ) : (
                  <p className="micro">No disponible al corte: {datos.riesgo.motivo}</p>
                )}
              </div>

              {esOperador && (
                <FormularioDecision
                  token={token}
                  alertaId={alertaId}
                  confirmacionRequerida={datos.confirmacion_requerida}
                  onDecidido={() => setMostrarAuditoria(true)}
                  onOcupado={setMutando}
                />
              )}

              {esOperador && (mostrarAuditoria || hayDecision) && (
                <div className="panel-cuerpo">
                  <h3 className="subtitulo-seccion">Auditoría de la decisión</h3>
                  <Sobre<DecisionRegistrada>
                    sobre={auditoria.sobre}
                    error={auditoria.error}
                    cargando={auditoria.cargando}
                    mensajeVacio="La alerta todavía no tiene una decisión registrada."
                  >
                    {(decision, exitosoAuditoria) => (
                      <>
                        <dl className="datos-resumen">
                          <div className="dato-par">
                            <dt>Decisión</dt>
                            <dd>{etiquetaDecision(decision.decision)}</dd>
                          </div>
                          <div className="dato-par">
                            <dt>Registrada en</dt>
                            <dd>{fechaCortaUtc(decision.decidido_en)}</dd>
                          </div>
                          <div className="dato-par">
                            <dt>Motivo</dt>
                            <dd>{decision.motivo ?? "Sin motivo adicional"}</dd>
                          </div>
                          <div className="dato-par">
                            <dt>Ruta mostrada</dt>
                            <dd>
                              {decision.ruta_minutos === null
                                ? "Sin ruta"
                                : `${numero(decision.ruta_minutos, 3)} min · ${decision.ruta_pasos.length} pasos`}
                            </dd>
                          </div>
                          <div className="dato-par">
                            <dt>Riesgo mostrado</dt>
                            <dd>
                              {decision.riesgo_mostrado ? "Sí" : "No"} ·{" "}
                              {decision.riesgo_puntaje === null
                                ? "sin puntaje"
                                : numero(decision.riesgo_puntaje, 4)}
                            </dd>
                          </div>
                        </dl>
                        <PieMeta meta={exitosoAuditoria.meta} />
                      </>
                    )}
                  </Sobre>
                </div>
              )}

              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      </Panel>
    </div>
  );
}

type EnvioDecision = { clave: string; cuerpo: SolicitudDecision };

function FormularioDecision({
  token,
  alertaId,
  confirmacionRequerida,
  onDecidido,
  onOcupado,
}: {
  token: string;
  alertaId: string;
  confirmacionRequerida: boolean;
  onDecidido: () => void;
  onOcupado: (ocupado: boolean) => void;
}) {
  const [decision, setDecision] = useState<SolicitudDecision["decision"]>("CONFIRMADA");
  const [motivo, setMotivo] = useState("");
  const [clave, setClave] = useState(() => nuevaClaveIdempotencia());
  const [ultimo, setUltimo] = useState<EnvioDecision | null>(null);
  const [sobre, setSobre] = useState<SobreRespuesta<DecisionEjecutada> | null>(null);
  const [error, setError] = useState<ErrorPolling | null>(null);
  const [enviando, setEnviando] = useState(false);

  async function decidir(envio: EnvioDecision): Promise<void> {
    setEnviando(true);
    onOcupado(true);
    setUltimo(envio);
    setClave(envio.clave);
    setError(null);
    try {
      const resultado = await pedir<DecisionEjecutada>(rutaDecision(alertaId), {
        token,
        metodo: "POST",
        cuerpo: envio.cuerpo,
        idempotencyKey: envio.clave,
      });
      setSobre(resultado.tipo === "datos" ? resultado.sobre : null);
      onDecidido();
    } catch (causa: unknown) {
      setSobre(null);
      setError(causa instanceof Error ? causa : new Error("Fallo de red al decidir la alerta."));
    } finally {
      setEnviando(false);
      onOcupado(false);
    }
  }

  function cuerpoDelFormulario(): SolicitudDecision {
    const cuerpo: SolicitudDecision = { decision };
    if (motivo.trim() !== "") cuerpo.motivo = motivo.trim();
    return cuerpo;
  }

  return (
    <section className="panel-tarjeta" aria-busy={enviando}>
      <div>
        <p className="eyebrow">Confirmación humana</p>
        <h3 className="subtitulo-seccion">Registrar decisión</h3>
        <p className="micro">
          Tu rol y aeropuerto se toman de tu sesión. Una vez confirmada o rechazada, la decisión
          queda auditada y no se sobrescribe.
        </p>
      </div>

      <form
        className="formulario"
        onSubmit={(evento) => {
          evento.preventDefault();
          void decidir({ clave, cuerpo: cuerpoDelFormulario() });
        }}
      >
        <label className="campo">
          Acción operativa
          <select
            value={decision}
            disabled={!confirmacionRequerida || enviando}
            onChange={(evento) => setDecision(evento.target.value as SolicitudDecision["decision"])}
          >
            <option value="CONFIRMADA">Confirmar verificación</option>
            <option value="RECHAZADA">Rechazar alerta</option>
            <option value="ESCALADA">Escalar a revisión</option>
          </select>
        </label>
        <label className="campo campo-ancho">
          Motivo o nota de rampa (opcional, máximo 500 caracteres)
          <textarea
            value={motivo}
            disabled={!confirmacionRequerida || enviando}
            onChange={(evento) => setMotivo(evento.target.value)}
            placeholder="Ej. Maleta verificada en faja con personal de rampa."
            rows={2}
            maxLength={500}
          />
        </label>

        <div className="acciones">
          <button type="submit" className="boton-primario" disabled={!confirmacionRequerida || enviando}>
            {enviando ? "Registrando…" : "Registrar decisión"}
          </button>
          {!confirmacionRequerida && (
            <span className="micro">Esta alerta ya cuenta con una decisión registrada.</span>
          )}
        </div>

        <details className="detalles-tecnicos campo-ancho">
          <summary>Opciones avanzadas de idempotencia</summary>
          <p className="micro">
            Clave actual: <code className="mono">{clave}</code>
          </p>
          <div className="acciones">
            <button
              type="button"
              className="boton-quiet"
              disabled={ultimo === null || enviando}
              onClick={() => {
                if (ultimo !== null) void decidir(ultimo);
              }}
            >
              Repetir misma clave y cuerpo
            </button>
            <button
              type="button"
              className="boton-quiet"
              disabled={enviando}
              onClick={() => setClave(nuevaClaveIdempotencia())}
            >
              Generar nueva clave
            </button>
          </div>
        </details>
      </form>

      {(sobre !== null || error !== null || enviando) && (
        <Sobre<DecisionEjecutada> sobre={sobre} error={error} cargando={enviando}>
          {(datos, exitoso) => (
            <>
              <dl className="datos-resumen">
                <div className="dato-par">
                  <dt>Decisión registrada</dt>
                  <dd>{etiquetaDecision(datos.decision)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Hora UTC</dt>
                  <dd>{fechaCortaUtc(datos.decidido_en)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Idempotente</dt>
                  <dd>{siNo(datos.idempotente)}</dd>
                </div>
                <div className="dato-par">
                  <dt>Identificador</dt>
                  <dd className="mono">{datos.decision_id}</dd>
                </div>
              </dl>
              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      )}
    </section>
  );
}
