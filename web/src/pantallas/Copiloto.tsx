/**
 * Copiloto de Equipaje (§5.2 · `T8`).
 *
 * Presenta una experiencia conversacional clara con chips rápidos de maletas
 * asignadas (auto-sincronizando el código en la pregunta para evitar 400 por
 * códigos duplicados), preguntas sugeridas, badge visible del modo de
 * clasificación (IA externa vs TF-IDF local) y selector amigable de corte.
 */
import { useState } from "react";

import { pedir } from "../api/cliente";
import type { ConsultaCopiloto, SobreRespuesta, SolicitudConsulta } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";
import { nuevaClaveIdempotencia } from "../componentes/idempotencia";
import { Panel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import {
  MALETAS_DEMO,
  RUTA_CONSULTAS,
  etiquetaIntencionCopiloto,
  etiquetaModoCopiloto,
  fechaCortaUtc,
  localAUtcIso,
  siNo,
} from "./formato";

type Envio = { clave: string; cuerpo: SolicitudConsulta };

const PATRON_CODIGO_EN_TEXTO = /\bBAG-(?:\d{6}|9\d{12})\b/giu;

function etiquetaTipoSegmento(tipo: string): string {
  const mapa: Record<string, string> = {
    ESTADO: "Estado confirmado",
    PROCEDIMIENTO: "Procedimiento",
    ACLARACION: "Aclaración",
    ATENCION_HUMANA: "Atención humana",
  };
  return mapa[tipo] ?? tipo;
}

export function Copiloto({ token }: { token: string }) {
  const [equipajeId, setEquipajeId] = useState("BAG-000040");
  const [pregunta, setPregunta] = useState("¿Dónde está mi maleta BAG-000040?");
  const [canal, setCanal] = useState<"APP" | "WEB">("APP");
  const [corteLocal, setCorteLocal] = useState("");
  const [clave, setClave] = useState(() => nuevaClaveIdempotencia());
  const [ultimo, setUltimo] = useState<Envio | null>(null);
  const [sobre, setSobre] = useState<SobreRespuesta<ConsultaCopiloto> | null>(null);
  const [error, setError] = useState<ErrorPolling | null>(null);
  const [enviando, setEnviando] = useState(false);

  const equipajeLimpio = equipajeId.trim().toUpperCase();
  const corteUtc = localAUtcIso(corteLocal);

  const preguntasSugeridas = [
    `¿Dónde está mi maleta ${equipajeLimpio || "BAG-000040"}?`,
    "¿Qué significa un escaneo faltante?",
    "¿Cuándo debo reportar una demora en la faja?",
    "¿Cómo funciona el seguimiento con código QR y BLE?",
  ];

  function seleccionarMaleta(nueva: string): void {
    setEquipajeId(nueva);
    setPregunta((actual) =>
      PATRON_CODIGO_EN_TEXTO.test(actual)
        ? actual.replace(PATRON_CODIGO_EN_TEXTO, nueva)
        : actual,
    );
  }

  function cuerpoActual(): SolicitudConsulta {
    const cuerpo: SolicitudConsulta = {
      canal,
      equipaje_id: equipajeLimpio,
      pregunta: pregunta.trim(),
    };
    if (corteUtc !== "") cuerpo.corte_utc = corteUtc;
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
      setError(
        causa instanceof Error ? causa : new Error("Fallo de red al consultar el Copiloto."),
      );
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
      eyebrow="Asistente guiado"
      titulo="Copiloto de Equipaje"
      ruta="POST /api/v1/copiloto/consultas"
      descripcion="Combina el último estado confirmado de tu maleta con los procedimientos oficiales citados."
      ariaBusy={enviando}
    >
      {token === "" ? (
        <SinToken />
      ) : (
        <>
          <div className="panel-cuerpo">
            <div className="chips-maletas" role="group" aria-label="Maletas rápidas de demostración">
              <span className="micro">Maletas asignadas:</span>
              {MALETAS_DEMO.map((maleta) => {
                const activa = equipajeLimpio === maleta;
                return (
                  <button
                    type="button"
                    key={maleta}
                    className={activa ? "chip activo" : "chip"}
                    aria-pressed={activa}
                    onClick={() => seleccionarMaleta(maleta)}
                  >
                    <span className="mono">{maleta}</span>
                  </button>
                );
              })}
            </div>

            <div>
              <p className="eyebrow">Preguntas frecuentes</p>
              <div className="chips">
                {preguntasSugeridas.map((sugerencia) => (
                  <button
                    type="button"
                    key={sugerencia}
                    className="chip"
                    onClick={() => setPregunta(sugerencia)}
                  >
                    {sugerencia}
                  </button>
                ))}
              </div>
            </div>

            <form
              className="formulario"
              onSubmit={(evento) => {
                evento.preventDefault();
                consultar();
              }}
            >
              <label className="campo campo-ancho">
                Tu consulta
                <textarea
                  value={pregunta}
                  onChange={(evento) => setPregunta(evento.target.value)}
                  rows={3}
                  maxLength={450}
                  placeholder="Escribe tu pregunta sobre el estado o procedimiento de equipaje…"
                />
              </label>

              <label className="campo">
                Código de equipaje
                <input
                  value={equipajeId}
                  onChange={(evento) => setEquipajeId(evento.target.value)}
                  placeholder="BAG-000040"
                  spellCheck={false}
                />
              </label>

              <div className="acciones">
                <button
                  type="submit"
                  className="boton-primario"
                  disabled={enviando || pregunta.trim() === ""}
                >
                  {enviando ? "Consultando…" : "Consultar al Copiloto"}
                </button>
                <span className="micro tabular">{pregunta.length}/450 caracteres</span>
              </div>

              <details className="detalles-tecnicos campo-ancho">
                <summary>Opciones avanzadas y pruebas de idempotencia</summary>
                <div className="formulario">
                  <label className="campo">
                    Canal
                    <select
                      value={canal}
                      onChange={(evento) =>
                        setCanal(evento.target.value === "WEB" ? "WEB" : "APP")
                      }
                    >
                      <option value="APP">APP</option>
                      <option value="WEB">WEB</option>
                    </select>
                  </label>
                  <label className="campo">
                    Corte temporal opcional (hora local)
                    <input
                      type="datetime-local"
                      value={corteLocal}
                      onChange={(evento) => setCorteLocal(evento.target.value)}
                    />
                  </label>
                </div>
                {corteUtc !== "" && (
                  <p className="micro">
                    Corte enviado (UTC): <code className="mono">{corteUtc}</code>{" "}
                    <button
                      type="button"
                      className="boton-copiar"
                      onClick={() => setCorteLocal("")}
                    >
                      Limpiar corte
                    </button>
                  </p>
                )}
                <p className="micro">
                  Idempotency-Key: <code className="mono">{clave}</code>
                </p>
                <div className="acciones">
                  <button
                    type="button"
                    className="boton-quiet"
                    disabled={ultimo === null || enviando}
                    onClick={() => {
                      if (ultimo !== null) void enviar(ultimo);
                    }}
                  >
                    Repetir misma clave y cuerpo
                  </button>
                  <button
                    type="button"
                    className="boton-quiet"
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
                    Probar conflicto 409
                  </button>
                </div>
              </details>
            </form>
          </div>

          <Sobre<ConsultaCopiloto>
            sobre={sobre}
            error={error}
            cargando={enviando}
            estaVacio={(datos) => datos.segmentos.length === 0}
            mensajeVacio="La consulta no devolvió segmentos; intenta reformular tu pregunta."
            mensajeSinRespuesta="Escribe una pregunta o elige una sugerencia para consultar al Copiloto."
          >
            {(datos, exitoso) => (
              <>
                <div className="copiloto-cabecera-respuesta">
                  <span className="badge-modo-ia" data-modo={datos.modo}>
                    {etiquetaModoCopiloto(datos.modo)}
                  </span>
                  <span className="badge">{etiquetaIntencionCopiloto(datos.intencion)}</span>
                  <span className="micro">Corte: {fechaCortaUtc(datos.corte_utc)}</span>
                </div>

                <ol className="segmentos">
                  {datos.segmentos.map((segmento, indice) => (
                    <li
                      key={`${segmento.tipo}-${indice}`}
                      className="segmento-tarjeta"
                      data-tipo={segmento.tipo}
                    >
                      <div className="segmento-cabecera">
                        <span
                          className={
                            segmento.tipo === "ATENCION_HUMANA" ? "badge-alerta" : "badge"
                          }
                        >
                          {etiquetaTipoSegmento(segmento.tipo)}
                        </span>
                        {datos.requiere_humano && segmento.tipo === "ATENCION_HUMANA" && (
                          <span className="micro">Se recomienda derivación a agente</span>
                        )}
                      </div>
                      <h4>{segmento.titulo}</h4>
                      <p>{segmento.mensaje}</p>
                      {segmento.fuente === null ? (
                        <p className="micro">Respuesta estructurada sin cita documental adicional.</p>
                      ) : (
                        <p className="micro">
                          Fuente ({segmento.fuente.tipo}): {segmento.fuente.referencia} ·{" "}
                          <code className="mono">{segmento.fuente.id}</code>
                        </p>
                      )}
                    </li>
                  ))}
                </ol>

                <details className="detalles-tecnicos">
                  <summary>Resumen técnico de la consulta</summary>
                  <dl className="datos-resumen">
                    <div className="dato-par">
                      <dt>Consulta</dt>
                      <dd className="mono">{datos.consulta_id}</dd>
                    </div>
                    <div className="dato-par">
                      <dt>Intención</dt>
                      <dd>{datos.intencion}</dd>
                    </div>
                    <div className="dato-par">
                      <dt>Modo</dt>
                      <dd>{datos.modo}</dd>
                    </div>
                    <div className="dato-par">
                      <dt>Requiere humano</dt>
                      <dd>{datos.requiere_humano ? "Sí" : "No"}</dd>
                    </div>
                    <div className="dato-par">
                      <dt>Idempotente</dt>
                      <dd>{siNo(datos.idempotente)}</dd>
                    </div>
                    <div className="dato-par">
                      <dt>Corte UTC</dt>
                      <dd>{fechaCortaUtc(datos.corte_utc)}</dd>
                    </div>
                  </dl>
                </details>

                <PieMeta meta={exitoso.meta} />
              </>
            )}
          </Sobre>
        </>
      )}
    </Panel>
  );
}
