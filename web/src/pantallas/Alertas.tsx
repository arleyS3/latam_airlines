/**
 * Panel del operador · alertas de rampa (§5.3, §5.4 y §5.6).
 *
 * - Listado: `GET /api/v1/rampa/alertas?airport=…` con polling de §9 (15 s en
 *   reposo, 10 s con el panel activo) y filtros del catálogo.
 * - Detalle: `GET /api/v1/rampa/alertas/{alerta_id}` con `ruta`, `riesgo`,
 *   `motivo` y `confirmacion_requerida`.
 * - Decisión: `POST …/decision` con `Idempotency-Key`; muestra `idempotente` al
 *   repetir la clave y el `409 CONFLICTO_IDEMPOTENCIA` cuando la clave se reusa
 *   con otra carga o la alerta ya estaba decidida.
 * - Auditoría: `GET …/decision`, solo cuando ya hay una decisión registrada.
 */
import { useState } from "react";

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
import { INTERVALO_REPOSO_MS, usePolling } from "../api/usePolling";
import type { ErrorPolling } from "../api/usePolling";
import { nuevaClaveIdempotencia } from "../componentes/idempotencia";
import { Panel, useActividadPanel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import {
  fechaUtc,
  numero,
  rutaAlerta,
  rutaAlertas,
  rutaDecision,
  siNo,
} from "./formato";

export function Alertas({ token }: { token: string }) {
  const [aeropuerto, setAeropuerto] = useState("");
  const [estado, setEstado] = useState("");
  const [prioridad, setPrioridad] = useState("");
  const [seleccionada, setSeleccionada] = useState<string | null>(null);
  const { activo, manejadores } = useActividadPanel();

  const ruta = token === "" ? null : rutaAlertas(aeropuerto, estado, prioridad);
  const { sobre, error, cargando } = usePolling<Lista<AlertaResumen>>(
    ruta,
    token,
    INTERVALO_REPOSO_MS,
    { activo },
  );

  return (
    <>
      <Panel
        titulo="Alertas de rampa"
        ruta="GET /api/v1/rampa/alertas?airport=…"
        descripcion="Orden estable: prioridad ALTA primero, fecha descendente y alerta_id ascendente."
        ariaBusy={cargando}
        manejadores={manejadores}
      >
        <div className="formulario">
          <label className="campo">
            airport
            <select value={aeropuerto} onChange={(evento) => setAeropuerto(evento.target.value)}>
              <option value="">alcance del rol</option>
              <option value="SCL">SCL</option>
              <option value="LIM">LIM</option>
            </select>
          </label>
          <label className="campo">
            estado
            <select value={estado} onChange={(evento) => setEstado(evento.target.value)}>
              <option value="">todos</option>
              <option value="PENDIENTE_REVISION">PENDIENTE_REVISION</option>
              <option value="EN_REVISION">EN_REVISION</option>
              <option value="CONFIRMADA">CONFIRMADA</option>
              <option value="RECHAZADA">RECHAZADA</option>
            </select>
          </label>
          <label className="campo">
            prioridad
            <select value={prioridad} onChange={(evento) => setPrioridad(evento.target.value)}>
              <option value="">todas</option>
              <option value="ALTA">ALTA</option>
              <option value="MEDIA">MEDIA</option>
            </select>
          </label>
        </div>

        {token === "" ? (
          <SinToken />
        ) : (
          <Sobre<Lista<AlertaResumen>>
            sobre={sobre}
            error={error}
            cargando={cargando}
            estaVacio={(datos) => datos.items.length === 0}
            mensajeVacio="No hay alertas para este filtro en el alcance del rol."
          >
            {(datos, exitoso) => (
              <>
                <ul className="lista-alertas">
                  {datos.items.map((alerta) => (
                    <li key={alerta.alerta_id} data-prioridad={alerta.prioridad}>
                      <div>
                        <p className="destacado">
                          {alerta.alerta_id} · {alerta.prioridad} · {alerta.tipo_alerta}
                        </p>
                        <p className="nota">
                          {alerta.aeropuerto} · {alerta.estado_alerta} ·{" "}
                          {fechaUtc(alerta.fecha_alerta_utc)} · {alerta.equipaje_id} ·{" "}
                          {alerta.vuelo_id} · {alerta.ultimo_nodo_confirmado} →{" "}
                          {alerta.nodo_objetivo}
                        </p>
                      </div>
                      <button
                        type="button"
                        className="boton-secundario"
                        aria-pressed={seleccionada === alerta.alerta_id}
                        onClick={() => setSeleccionada(alerta.alerta_id)}
                      >
                        {seleccionada === alerta.alerta_id ? "Detalle abierto" : "Ver detalle"}
                      </button>
                    </li>
                  ))}
                </ul>
                {datos.siguiente_cursor !== null && (
                  <p className="nota">
                    Hay más alertas en el alcance: el servicio devolvió{" "}
                    <code>siguiente_cursor</code> (paginación por keyset, §4.2).
                  </p>
                )}
                <PieMeta meta={exitoso.meta} />
              </>
            )}
          </Sobre>
        )}
      </Panel>

      {seleccionada !== null && token !== "" && (
        <DetalleAlerta
          key={seleccionada}
          token={token}
          alertaId={seleccionada}
          onCerrar={() => setSeleccionada(null)}
        />
      )}
    </>
  );
}

function DetalleAlerta({
  token,
  alertaId,
  onCerrar,
}: {
  token: string;
  alertaId: string;
  onCerrar: () => void;
}) {
  const { activo, manejadores } = useActividadPanel();
  const [mostrarAuditoria, setMostrarAuditoria] = useState(false);
  const [mutando, setMutando] = useState(false);
  // `aria-busy` del panel: carga del detalle o mutación de decisión en vuelo.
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
    { activo: activoPolling, habilitado: mostrarAuditoria || hayDecision },
  );

  return (
    <Panel
      titulo={`Detalle ${alertaId}`}
      ruta="GET /api/v1/rampa/alertas/{alerta_id}"
      descripcion="Ruta A* del Centinela, riesgo orientativo y confirmación humana de la rampa."
      ariaBusy={cargando || mutando}
      manejadores={manejadores}
      acciones={
        <button type="button" className="boton-secundario" onClick={onCerrar}>
          Cerrar detalle
        </button>
      }
    >
      <Sobre<AlertaDetalle> sobre={sobre} error={error} cargando={cargando}>
        {(datos, exitoso) => (
          <>
            <dl className="datos">
              <dt>alerta_id</dt>
              <dd>{datos.alerta_id}</dd>
              <dt>aeropuerto</dt>
              <dd>{datos.aeropuerto}</dd>
              <dt>tipo_alerta</dt>
              <dd>{datos.tipo_alerta}</dd>
              <dt>prioridad</dt>
              <dd>{datos.prioridad}</dd>
              <dt>estado_alerta</dt>
              <dd>{datos.estado_alerta}</dd>
              <dt>fecha_alerta_utc</dt>
              <dd>{fechaUtc(datos.fecha_alerta_utc)}</dd>
              <dt>antiguedad_min</dt>
              <dd>{numero(datos.antiguedad_min)} min</dd>
              <dt>equipaje_id</dt>
              <dd>{datos.equipaje_id}</dd>
              <dt>vuelo_id</dt>
              <dd>{datos.vuelo_id}</dd>
              <dt>nodos</dt>
              <dd>
                {datos.ultimo_nodo_confirmado} → {datos.nodo_objetivo} (destino de verificación)
              </dd>
              <dt>confirmacion_requerida</dt>
              <dd>
                <strong>{siNo(datos.confirmacion_requerida)}</strong>
                {datos.confirmacion_requerida
                  ? " · la confirmación corresponde al personal de rampa"
                  : " · la alerta ya tiene una decisión registrada"}
              </dd>
            </dl>

            <h3>Motivo operativo</h3>
            <p>{datos.motivo.texto}</p>
            <p className="nota">
              referencia {fechaUtc(datos.motivo.referencia_utc)} ·{" "}
              {numero(datos.motivo.minutos)} min desde la alerta
            </p>

            <h3>Ruta A*</h3>
            {datos.ruta === null ? (
              <p className="sin-datos">
                El último nodo confirmado y el destino no comparten camino activo (SIN_RUTA_INTERNA).
              </p>
            ) : (
              <>
                <p className="nota">
                  algoritmo {datos.ruta.algoritmo} · {numero(datos.ruta.minutos, 3)} min
                </p>
                <ol className="historial">
                  {datos.ruta.pasos.map((paso) => (
                    <li key={paso.nodo_id}>
                      <code>{paso.nodo_id}</code> · {paso.nombre_zona}
                    </li>
                  ))}
                </ol>
              </>
            )}

            <h3>Riesgo</h3>
            {datos.riesgo === null ? (
              <p className="sin-datos">El detalle no incluye riesgo para este rol (§8).</p>
            ) : datos.riesgo.disponible ? (
              <p>
                puntaje {numero(datos.riesgo.puntaje, 4)} · umbral{" "}
                {numero(datos.riesgo.umbral, 4)} · supera_umbral{" "}
                {siNo(datos.riesgo.supera_umbral)} · modelo {datos.riesgo.modelo} · corte{" "}
                {fechaUtc(datos.riesgo.corte_utc)}
              </p>
            ) : (
              <p>No disponible: {datos.riesgo.motivo}</p>
            )}

            <FormularioDecision
              token={token}
              alertaId={alertaId}
              confirmacionRequerida={datos.confirmacion_requerida}
              onDecidido={() => setMostrarAuditoria(true)}
              onOcupado={setMutando}
            />

            {(mostrarAuditoria || hayDecision) && (
              <>
                <h3>Auditoría de la decisión</h3>
                <Sobre<DecisionRegistrada>
                  sobre={auditoria.sobre}
                  error={auditoria.error}
                  cargando={auditoria.cargando}
                  mensajeVacio="La alerta todavía no tiene una decisión registrada."
                >
                  {(decision, exitosoAuditoria) => (
                    <>
                      <dl className="datos">
                        <dt>decision_id</dt>
                        <dd>{decision.decision_id}</dd>
                        <dt>decision</dt>
                        <dd>{decision.decision}</dd>
                        <dt>decidido_en</dt>
                        <dd>{fechaUtc(decision.decidido_en)}</dd>
                        <dt>motivo</dt>
                        <dd>{decision.motivo ?? "sin motivo"}</dd>
                        <dt>ruta mostrada</dt>
                        <dd>
                          {decision.ruta_minutos === null
                            ? "sin ruta"
                            : `${numero(decision.ruta_minutos, 3)} min · ${decision.ruta_pasos.length} pasos`}
                        </dd>
                        <dt>riesgo mostrado</dt>
                        <dd>
                          {siNo(decision.riesgo_mostrado)} ·{" "}
                          {decision.riesgo_puntaje === null
                            ? "sin puntaje"
                            : numero(decision.riesgo_puntaje, 4)}
                        </dd>
                      </dl>
                      <PieMeta meta={exitosoAuditoria.meta} />
                    </>
                  )}
                </Sobre>
              </>
            )}

            <PieMeta meta={exitoso.meta} />
          </>
        )}
      </Sobre>
    </Panel>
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
    <section className="subpanel" aria-busy={enviando}>
      <h3>Registrar decisión</h3>
      <p className="nota">
        El cuerpo solo lleva <code>decision</code> y <code>motivo</code> opcional; la identidad y el
        aeropuerto los aporta la ruta autenticada. Cada envío lleva una{" "}
        <code>Idempotency-Key</code> UUID v4.
      </p>
      <form
        className="formulario"
        onSubmit={(evento) => {
          evento.preventDefault();
          void decidir({ clave, cuerpo: cuerpoDelFormulario() });
        }}
      >
        <label className="campo">
          decision
          <select
            value={decision}
            onChange={(evento) => setDecision(evento.target.value as SolicitudDecision["decision"])}
          >
            <option value="CONFIRMADA">CONFIRMADA</option>
            <option value="RECHAZADA">RECHAZADA</option>
            <option value="ESCALADA">ESCALADA</option>
          </select>
        </label>
        <label className="campo campo-ancho">
          motivo (opcional, ≤ 500)
          <textarea
            value={motivo}
            onChange={(evento) => setMotivo(evento.target.value)}
            rows={2}
            maxLength={500}
          />
        </label>
        <div className="acciones">
          <button type="submit" className="boton" disabled={!confirmacionRequerida || enviando}>
            {enviando ? "Registrando…" : "Registrar decisión"}
          </button>
          <button
            type="button"
            className="boton-secundario"
            disabled={ultimo === null || enviando}
            onClick={() => {
              if (ultimo !== null) void decidir(ultimo);
            }}
          >
            Repetir misma clave y cuerpo
          </button>
          <button
            type="button"
            className="boton-secundario"
            disabled={enviando}
            onClick={() => setClave(nuevaClaveIdempotencia())}
          >
            Nueva Idempotency-Key
          </button>
        </div>
        <p className="clave-idempotencia">
          <span>Idempotency-Key</span> <code>{clave}</code>
        </p>
        {!confirmacionRequerida && (
          <p className="nota">
            La alerta ya está decidida: el servicio respondería{" "}
            <code>409 CONFLICTO_IDEMPOTENCIA</code> con <code>detalle.motivo = ya_decidida</code>.
          </p>
        )}
      </form>

      <Sobre<DecisionEjecutada>
        sobre={sobre}
        error={error}
        cargando={enviando}
        mensajeSinRespuesta="Todavía no se registró una decisión desde esta pantalla."
      >
        {(datos, exitoso) => (
          <>
            <dl className="datos">
              <dt>decision_id</dt>
              <dd>{datos.decision_id}</dd>
              <dt>decision</dt>
              <dd>{datos.decision}</dd>
              <dt>decidido_en</dt>
              <dd>{fechaUtc(datos.decidido_en)}</dd>
              <dt>idempotente</dt>
              <dd>
                <strong>{siNo(datos.idempotente)}</strong>
              </dd>
            </dl>
            <PieMeta meta={exitoso.meta} />
          </>
        )}
      </Sobre>
    </section>
  );
}
