/**
 * Panel del pasajero · Copiloto de Equipaje (§5.2).
 *
 * La mutación exige `Idempotency-Key` (UUID v4). La pantalla permite tres usos:
 * consultar con una clave nueva, **repetir la misma clave con el mismo cuerpo**
 * (el servicio responde `idempotente: true`) y **reusar la clave con otra
 * carga** (el servicio responde `409 CONFLICTO_IDEMPOTENCIA`, que se muestra con
 * su `traza_id`).
 */
import { useState } from "react";

import { pedir } from "../api/cliente";
import type { ConsultaCopiloto, SobreRespuesta, SolicitudConsulta } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";
import { nuevaClaveIdempotencia } from "../componentes/idempotencia";
import { Panel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaUtc, RUTA_CONSULTAS, siNo } from "./formato";

type Envio = { clave: string; cuerpo: SolicitudConsulta };

export function Copiloto({ token }: { token: string }) {
  const [pregunta, setPregunta] = useState("¿Dónde está mi maleta BAG-000040?");
  const [equipajeId, setEquipajeId] = useState("BAG-000040");
  const [canal, setCanal] = useState<"APP" | "WEB">("APP");
  const [corte, setCorte] = useState("");
  const [clave, setClave] = useState(() => nuevaClaveIdempotencia());
  const [ultimo, setUltimo] = useState<Envio | null>(null);
  const [sobre, setSobre] = useState<SobreRespuesta<ConsultaCopiloto> | null>(null);
  const [error, setError] = useState<ErrorPolling | null>(null);
  const [enviando, setEnviando] = useState(false);

  function cuerpoActual(): SolicitudConsulta {
    const cuerpo: SolicitudConsulta = {
      canal,
      equipaje_id: equipajeId.trim(),
      pregunta: pregunta.trim(),
    };
    if (corte.trim() !== "") cuerpo.corte_utc = corte.trim();
    return cuerpo;
  }

  async function enviar(envio: Envio): Promise<void> {
    setEnviando(true);
    setUltimo(envio);
    setClave(envio.clave);
    setError(null);
    try {
      const resultado = await pedir<ConsultaCopiloto>(RUTA_CONSULTAS, {
        token,
        metodo: "POST",
        cuerpo: envio.cuerpo,
        idempotencyKey: envio.clave,
      });
      setSobre(resultado.tipo === "datos" ? resultado.sobre : null);
    } catch (causa: unknown) {
      setSobre(null);
      setError(causa instanceof Error ? causa : new Error("Fallo de red al consultar el Copiloto."));
    } finally {
      setEnviando(false);
    }
  }

  function consultar(): void {
    const nueva = nuevaClaveIdempotencia();
    setClave(nueva);
    void enviar({ clave: nueva, cuerpo: cuerpoActual() });
  }

  return (
    <Panel
      titulo="Copiloto de Equipaje"
      ruta="POST /api/v1/copiloto/consultas"
      descripcion="Respuesta mixta por segmentos (estado confirmado + procedimiento documental). Cada envío lleva una Idempotency-Key UUID."
    >
      {token === "" ? (
        <SinToken />
      ) : (
        <>
          <form
            className="formulario"
            onSubmit={(evento) => {
              evento.preventDefault();
              consultar();
            }}
          >
            <label className="campo campo-ancho">
              Pregunta
              <textarea
                value={pregunta}
                onChange={(evento) => setPregunta(evento.target.value)}
                rows={3}
                maxLength={450}
              />
            </label>
            <label className="campo">
              equipaje_id
              <input
                value={equipajeId}
                onChange={(evento) => setEquipajeId(evento.target.value)}
                placeholder="BAG-000040"
                spellCheck={false}
              />
            </label>
            <label className="campo">
              canal
              <select
                value={canal}
                onChange={(evento) => setCanal(evento.target.value === "WEB" ? "WEB" : "APP")}
              >
                <option value="APP">APP</option>
                <option value="WEB">WEB</option>
              </select>
            </label>
            <label className="campo">
              corte_utc (opcional)
              <input
                value={corte}
                onChange={(evento) => setCorte(evento.target.value)}
                placeholder="2026-07-01T17:36:00Z"
                spellCheck={false}
              />
            </label>
            <div className="acciones">
              <button type="submit" className="boton" disabled={enviando}>
                {enviando ? "Consultando…" : "Consultar"}
              </button>
              <button
                type="button"
                className="boton-secundario"
                disabled={ultimo === null || enviando}
                onClick={() => {
                  if (ultimo !== null) void enviar(ultimo);
                }}
              >
                Repetir misma clave y cuerpo
              </button>
              <button
                type="button"
                className="boton-secundario"
                disabled={ultimo === null || enviando}
                onClick={() => {
                  if (ultimo === null) return;
                  void enviar({
                    clave: ultimo.clave,
                    cuerpo: {
                      ...ultimo.cuerpo,
                      pregunta: `Reintento con cuerpo distinto para ${ultimo.cuerpo.equipaje_id}`,
                    },
                  });
                }}
              >
                Forzar 409: misma clave, otro cuerpo
              </button>
            </div>
            <p className="clave-idempotencia">
              <span>Idempotency-Key</span> <code>{clave}</code>
            </p>
          </form>

          <Sobre<ConsultaCopiloto>
            sobre={sobre}
            error={error}
            cargando={enviando}
            estaVacio={(datos) => datos.segmentos.length === 0}
            mensajeVacio="La consulta no devolvió segmentos; revisa la pregunta."
            mensajeSinRespuesta="Todavía no consultaste al Copiloto desde esta pantalla."
          >
            {(datos, exitoso) => (
              <>
                <dl className="datos">
                  <dt>consulta_id</dt>
                    <dd>{datos.consulta_id}</dd>
                    <dt>intencion</dt>
                    <dd>{datos.intencion}</dd>
                    <dt>modo</dt>
                    <dd>{datos.modo}</dd>
                    <dt>requiere_humano</dt>
                    <dd>{siNo(datos.requiere_humano)}</dd>
                    <dt>idempotente</dt>
                    <dd>
                      <strong>{siNo(datos.idempotente)}</strong>
                      {datos.idempotente
                        ? " · la clave se repitió con el mismo cuerpo y no se volvió a escribir"
                        : " · primera ejecución de esta clave"}
                    </dd>
                    <dt>corte_utc</dt>
                    <dd>{fechaUtc(datos.corte_utc)}</dd>
                  </dl>

                  <ol className="segmentos">
                    {datos.segmentos.map((segmento, indice) => (
                      <li key={`${segmento.tipo}-${indice}`} data-tipo={segmento.tipo}>
                        <h4>
                          {segmento.tipo} · {segmento.titulo}
                        </h4>
                        <p>{segmento.mensaje}</p>
                        {segmento.fuente === null ? (
                          <p className="nota">Sin cita documental para este segmento.</p>
                        ) : (
                          <p className="nota">
                            Fuente {segmento.fuente.tipo}: {segmento.fuente.referencia} ·{" "}
                            <code>{segmento.fuente.id}</code>
                          </p>
                        )}
                      </li>
                    ))}
                  </ol>

                <PieMeta meta={exitoso.meta} />
              </>
            )}
          </Sobre>
        </>
      )}
    </Panel>
  );
}
