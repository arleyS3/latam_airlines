/**
 * Avance manual de la simulación operativa (§5.5 · `T8`).
 *
 * Usa la misma función SQL que la agenda periódica `pg_cron` en pasos de 5 min.
 * Presenta controles limpios y guarda las pruebas de idempotencia/409 en un
 * bloque plegable.
 */
import { useState } from "react";

import { pedir } from "../api/cliente";
import type { AvanceSimulacion, SobreRespuesta, SolicitudAvance } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";
import { nuevaClaveIdempotencia } from "../componentes/idempotencia";
import { Panel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaCortaUtc, numero, RUTA_SIMULACION, siNo } from "./formato";

type Envio = { clave: string; cuerpo: SolicitudAvance };

export function Simulacion({ token }: { token: string }) {
  const [pasos, setPasos] = useState("1");
  const [hasta, setHasta] = useState("");
  const [clave, setClave] = useState(() => nuevaClaveIdempotencia());
  const [ultimo, setUltimo] = useState<Envio | null>(null);
  const [sobre, setSobre] = useState<SobreRespuesta<AvanceSimulacion> | null>(null);
  const [error, setError] = useState<ErrorPolling | null>(null);
  const [enviando, setEnviando] = useState(false);

  function cuerpoActual(): SolicitudAvance | null {
    const intervalos = Number(pasos);
    if (!Number.isInteger(intervalos) || intervalos < 1 || intervalos > 100_000) return null;
    const cuerpo: SolicitudAvance = { pasos: intervalos };
    if (hasta.trim() !== "") cuerpo.hasta_utc = hasta.trim();
    return cuerpo;
  }

  async function avanzar(envio: Envio): Promise<void> {
    setEnviando(true);
    setUltimo(envio);
    setClave(envio.clave);
    setError(null);
    try {
      const resultado = await pedir<AvanceSimulacion>(RUTA_SIMULACION, {
        token,
        metodo: "POST",
        cuerpo: envio.cuerpo,
        idempotencyKey: envio.clave,
      });
      setSobre(resultado.tipo === "datos" ? resultado.sobre : null);
    } catch (causa: unknown) {
      setSobre(null);
      setError(
        causa instanceof Error ? causa : new Error("Fallo de red al avanzar la simulación."),
      );
    } finally {
      setEnviando(false);
    }
  }

  const cuerpo = cuerpoActual();

  return (
    <Panel
      eyebrow="Reloj operativo"
      titulo="Simulación de demostración"
      ruta="POST /api/v1/simulacion/avanzar"
      descripcion="Avanza el reloj de la operación en franjas de 5 minutos usando la misma función que ejecuta pg_cron."
      ariaBusy={enviando}
    >
      {token === "" ? (
        <SinToken />
      ) : (
        <>
          <div className="chips" aria-label="Atajos de pasos">
            {[
              { valor: "1", texto: "+1 paso (5 min)" },
              { valor: "3", texto: "+3 pasos (15 min)" },
              { valor: "6", texto: "+6 pasos (30 min)" },
            ].map((atajo) => (
              <button
                type="button"
                key={atajo.valor}
                className="chip"
                onClick={() => setPasos(atajo.valor)}
              >
                {atajo.texto}
              </button>
            ))}
          </div>

          <form
            className="formulario"
            onSubmit={(evento) => {
              evento.preventDefault();
              if (cuerpo === null) return;
              const nueva = nuevaClaveIdempotencia();
              setClave(nueva);
              void avanzar({ clave: nueva, cuerpo });
            }}
          >
            <label className="campo">
              Pasos a avanzar (5 min c/u)
              <input
                type="number"
                min={1}
                max={100000}
                value={pasos}
                onChange={(evento) => setPasos(evento.target.value)}
              />
            </label>

            <div className="acciones">
              <button
                type="submit"
                className="boton-primario"
                disabled={enviando || cuerpo === null}
              >
                {enviando ? "Avanzando reloj…" : "Avanzar simulación"}
              </button>
              {cuerpo === null && (
                <span className="micro">Ingresa un número entero entre 1 y 100 000.</span>
              )}
            </div>

            <details className="detalles-tecnicos campo-ancho">
              <summary>Tope temporal y opciones de idempotencia</summary>
              <div className="formulario">
                <label className="campo">
                  Tope hasta_utc (opcional, solo recorta)
                  <input
                    value={hasta}
                    onChange={(evento) => setHasta(evento.target.value)}
                    placeholder="2026-07-02T00:40:00Z"
                    spellCheck={false}
                  />
                </label>
              </div>
              <p className="micro">
                Idempotency-Key: <code className="mono">{clave}</code>
              </p>
              <div className="acciones">
                <button
                  type="button"
                  className="boton-quiet"
                  disabled={ultimo === null || enviando}
                  onClick={() => {
                    if (ultimo !== null) void avanzar(ultimo);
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
                    void avanzar({
                      clave: ultimo.clave,
                      cuerpo: {
                        ...ultimo.cuerpo,
                        pasos: ultimo.cuerpo.pasos === 1 ? 2 : 1,
                      },
                    });
                  }}
                >
                  Probar conflicto 409
                </button>
              </div>
            </details>
          </form>

          <Sobre<AvanceSimulacion>
            sobre={sobre}
            error={error}
            cargando={enviando}
            mensajeSinRespuesta="Todavía no se avanzó la simulación desde esta sesión."
          >
            {(datos, exitoso) => (
              <>
                <div className="kpi-grid">
                  <div className="kpi-card">
                    <span className="kpi-etiqueta">Paso actual</span>
                    <span className="kpi-valor">{numero(datos.paso)}</span>
                    <span className="kpi-sub">Estado: {datos.estado}</span>
                  </div>
                  <div className="kpi-card">
                    <span className="kpi-etiqueta">Reloj operativo</span>
                    <span className="kpi-valor">{fechaCortaUtc(datos.reloj_utc)}</span>
                    <span className="kpi-sub">
                      Próximo:{" "}
                      {datos.proximo_paso_utc === null
                        ? "Terminal"
                        : fechaCortaUtc(datos.proximo_paso_utc)}
                    </span>
                  </div>
                  <div className="kpi-card">
                    <span className="kpi-etiqueta">Eventos generados</span>
                    <span className="kpi-valor">{numero(datos.eventos_generados)}</span>
                    <span className="kpi-sub">
                      Alertas directas: {numero(datos.alertas_generadas)}
                    </span>
                  </div>
                </div>

                <dl className="datos-resumen">
                  <div className="dato-par">
                    <dt>Simulación</dt>
                    <dd className="mono">{datos.simulacion_id}</dd>
                  </div>
                  <div className="dato-par">
                    <dt>Respuesta idempotente</dt>
                    <dd>{siNo(datos.idempotente)}</dd>
                  </div>
                </dl>

                <PieMeta meta={exitoso.meta} />
              </>
            )}
          </Sobre>
        </>
      )}
    </Panel>
  );
}
