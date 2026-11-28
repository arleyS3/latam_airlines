/**
 * Simulador what-if de cierre de tramos (`GET /api/v1/rampa/ruta`, §6.1).
 *
 * Permite al operador o presentador evaluar qué ruta A* alternativa queda al
 * cerrar uno o más arcos dirigidos (`NODO_A>NODO_B`) o nodos intermedios (hasta
 * 8 cierres por consulta). No persiste nada ni afirma cierres reales ni pérdida.
 */
import { useState } from "react";
import type { FormEvent } from "react";

import { pedir } from "../api/cliente";
import type { EvaluacionRuta, PasoRuta, RutaAlerta, SobreRespuesta } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";
import { RutaGrafica } from "../componentes/RutaGrafica";
import { PieMeta, Sobre } from "../componentes/Sobre";
import { numero, rutaCierreTramos } from "./formato";

const MAX_CIERRES = 8;

function aristasDe(pasos: readonly PasoRuta[]): string[] {
  const resultado: string[] = [];
  for (let i = 0; i < pasos.length - 1; i += 1) {
    const a = pasos[i]?.nodo_id;
    const b = pasos[i + 1]?.nodo_id;
    if (a && b) resultado.push(`${a}>${b}`);
  }
  return resultado;
}

function ColumnaRuta({
  titulo,
  ruta,
  vacio,
}: {
  titulo: string;
  ruta: RutaAlerta | null;
  vacio: string;
}) {
  return (
    <div className="whatif-col">
      <p className="eyebrow">{titulo}</p>
      {ruta === null ? <p className="sin-datos">{vacio}</p> : <RutaGrafica ruta={ruta} compacta />}
    </div>
  );
}

export function SimuladorCierre({
  token,
  origenInicial,
  destinoInicial,
  pasosRutaActual,
}: {
  token: string;
  origenInicial: string;
  destinoInicial: string;
  pasosRutaActual: readonly PasoRuta[];
}) {
  const tramosSugeridos = aristasDe(pasosRutaActual);
  const [origen, setOrigen] = useState(origenInicial);
  const [destino, setDestino] = useState(destinoInicial);
  const [tramosCerrados, setTramosCerrados] = useState<string[]>(() =>
    tramosSugeridos[0] !== undefined ? [tramosSugeridos[0]] : [],
  );
  const [nodosExtra, setNodosExtra] = useState("");
  const [sobre, setSobre] = useState<SobreRespuesta<EvaluacionRuta> | null>(null);
  const [error, setError] = useState<ErrorPolling | null>(null);
  const [cargando, setCargando] = useState(false);

  const listaNodosExtra = nodosExtra
    .split(",")
    .map((n) => n.trim().toUpperCase())
    .filter((n) => n !== "");

  const totalCierres = tramosCerrados.length + listaNodosExtra.length;

  function alternarTramo(arista: string): void {
    setTramosCerrados((previos) => {
      if (previos.includes(arista)) {
        return previos.filter((item) => item !== arista);
      }
      if (previos.length + listaNodosExtra.length >= MAX_CIERRES) {
        return previos;
      }
      return [...previos, arista];
    });
  }

  async function simular(evento: FormEvent<HTMLFormElement>): Promise<void> {
    evento.preventDefault();
    if (totalCierres === 0 || totalCierres > MAX_CIERRES) return;
    setCargando(true);
    setError(null);
    try {
      const ruta = rutaCierreTramos(origen, destino, tramosCerrados, listaNodosExtra);
      const resultado = await pedir<EvaluacionRuta>(ruta, { token });
      setSobre(resultado.tipo === "datos" ? resultado.sobre : null);
    } catch (causa: unknown) {
      setSobre(null);
      setError(
        causa instanceof Error ? causa : new Error("No se pudo simular el cierre de tramos."),
      );
    } finally {
      setCargando(false);
    }
  }

  return (
    <details className="bloque-plegable">
      <summary>Simular cierre de tramo (what-if)</summary>
      <div className="bloque-plegable-cuerpo">
        <p className="micro">
          Evalúa cómo cambia la ruta de verificación si un tramo o zona se bloquea temporalmente.
          Esta simulación es solo informativa y no modifica la operación real.
        </p>

        <form className="formulario" onSubmit={(evento) => void simular(evento)}>
          <label className="campo">
            Nodo de origen
            <input
              value={origen}
              onChange={(evento) => setOrigen(evento.target.value)}
              placeholder="LIM03"
              spellCheck={false}
            />
          </label>
          <label className="campo">
            Nodo de destino
            <input
              value={destino}
              onChange={(evento) => setDestino(evento.target.value)}
              placeholder="LIM06"
              spellCheck={false}
            />
          </label>

          {tramosSugeridos.length > 0 && (
            <div className="campo campo-ancho">
              <span>Tramos de la ruta actual (selecciona los que quieres cerrar)</span>
              <div className="tramos-selector">
                {tramosSugeridos.map((arista) => {
                  const activo = tramosCerrados.includes(arista);
                  return (
                    <button
                      type="button"
                      key={arista}
                      className={activo ? "tramo-opcion cerrado" : "tramo-opcion"}
                      aria-pressed={activo}
                      onClick={() => alternarTramo(arista)}
                    >
                      <span className="mono">{arista.replace(">", " → ")}</span>
                      <span>{activo ? "Cerrado" : "Abierto"}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <label className="campo campo-ancho">
            Cerrar nodos completos (opcional, separados por coma, ej. LIM04)
            <input
              value={nodosExtra}
              onChange={(evento) => setNodosExtra(evento.target.value)}
              placeholder="LIM04"
              spellCheck={false}
            />
          </label>

          <div className="acciones">
            <button
              type="submit"
              className="boton-secundario"
              disabled={cargando || totalCierres === 0 || totalCierres > MAX_CIERRES}
            >
              {cargando ? "Evaluando ruta…" : "Simular cierre"}
            </button>
            <span className="micro tabular">
              {totalCierres} de {MAX_CIERRES} cierres seleccionados
            </span>
          </div>
        </form>

        <Sobre<EvaluacionRuta>
          sobre={sobre}
          error={error}
          cargando={cargando}
          mensajeSinRespuesta="Elige al menos un tramo o nodo para ver el impacto en la ruta."
        >
          {(datos, exitoso) => (
            <>
              <div className="banda-riesgo">
                <p>
                  <strong>{datos.explicacion}</strong>
                </p>
                <p className="micro tabular">
                  {datos.delta_minutos !== null
                    ? `Impacto estimado: ${datos.delta_minutos >= 0 ? "+" : ""}${numero(datos.delta_minutos, 3)} min`
                    : "Sin ruta interna alternativa con los cierres aplicados."}
                  {datos.aviso !== null && (
                    <>
                      {" "}
                      · <code className="mono">{datos.aviso}</code>
                    </>
                  )}
                </p>
              </div>

              <div className="whatif-comparacion">
                <ColumnaRuta
                  titulo="Ruta vigente"
                  ruta={datos.ruta_antes}
                  vacio="Sin ruta vigente entre esos nodos."
                />
                <ColumnaRuta
                  titulo="Ruta con cierre simulado"
                  ruta={datos.ruta_despues}
                  vacio="No queda camino interno disponible con este cierre (SIN_RUTA_INTERNA)."
                />
              </div>

              <PieMeta meta={exitoso.meta} />
            </>
          )}
        </Sobre>
      </div>
    </details>
  );
}
