/**
 * Panel del operador · avance manual de la simulación (§5.5).
 *
 * `POST /api/v1/simulacion/avanzar` exige `Idempotency-Key` UUID v4. La
 * pantalla muestra `paso` e `idempotente` y permite repetir la misma clave con
 * el mismo cuerpo (no-op idempotente) o con otra carga (409).
 */
import { useState } from "react";

import { pedir } from "../api/cliente";
import type { AvanceSimulacion, SobreRespuesta, SolicitudAvance } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";
import { nuevaClaveIdempotencia } from "../componentes/idempotencia";
import { Panel } from "../componentes/Panel";
import { PieMeta, SinToken, Sobre } from "../componentes/Sobre";
import { fechaUtc, RUTA_SIMULACION, siNo } from "./formato";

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
      setError(causa instanceof Error ? causa : new Error("Fallo de red al avanzar la simulación."));
    } finally {
      setEnviando(false);
    }
  }

  const cuerpo = cuerpoActual();

  return (
    <Panel
      titulo="Simulación de demostración"
      ruta="POST /api/v1/simulacion/avanzar"
      descripcion="Mueve el reloj en intervalos de 5 minutos: pasos entre 1 y 100000 y hasta_utc solo recorta el avance."
      ariaBusy={enviando}
    >
      {token === "" ? (
        <SinToken />
      ) : (
        <>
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
              pasos
              <input
                type="number"
                min={1}
                max={100000}
                value={pasos}
                onChange={(evento) => setPasos(evento.target.value)}
              />
            </label>
            <label className="campo">
              hasta_utc (opcional)
              <input
                value={hasta}
                onChange={(evento) => setHasta(evento.target.value)}
                placeholder="2026-07-02T00:40:00Z"
                spellCheck={false}
              />
            </label>
            {cuerpo === null && (
              <p className="sin-datos">pasos debe ser un entero entre 1 y 100000.</p>
            )}
            <div className="acciones">
              <button type="submit" className="boton" disabled={enviando || cuerpo === null}>
                {enviando ? "Avanzando…" : "Avanzar"}
              </button>
              <button
                type="button"
                className="boton-secundario"
                disabled={ultimo === null || enviando}
                onClick={() => {
                  if (ultimo !== null) void avanzar(ultimo);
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
                  void avanzar({
                    clave: ultimo.clave,
                    cuerpo: {
                      ...ultimo.cuerpo,
                      pasos: ultimo.cuerpo.pasos === 1 ? 2 : 1,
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

          <Sobre<AvanceSimulacion>
            sobre={sobre}
            error={error}
            cargando={enviando}
            mensajeSinRespuesta="Todavía no se avanzó la simulación desde esta pantalla."
          >
            {(datos, exitoso) => (
              <>
                <dl className="datos">
                  <dt>simulacion_id</dt>
                  <dd>{datos.simulacion_id}</dd>
                  <dt>paso</dt>
                  <dd>
                    <strong>{datos.paso}</strong>
                  </dd>
                  <dt>reloj_utc</dt>
                  <dd>{fechaUtc(datos.reloj_utc)}</dd>
                  <dt>estado</dt>
                  <dd>{datos.estado}</dd>
                  <dt>idempotente</dt>
                  <dd>
                    <strong>{siNo(datos.idempotente)}</strong>
                    {datos.idempotente
                      ? " · la clave se repitió y no se volvió a escribir"
                      : " · ejecución real de esta clave"}
                  </dd>
                  <dt>eventos_generados</dt>
                  <dd>{datos.eventos_generados}</dd>
                  <dt>alertas_generadas</dt>
                  <dd>{datos.alertas_generadas}</dd>
                  <dt>proximo_paso_utc</dt>
                  <dd>
                    {datos.proximo_paso_utc === null
                      ? "sin próximo paso: simulación TERMINAL"
                      : fechaUtc(datos.proximo_paso_utc)}
                  </dd>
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
