/**
 * Hook de polling de §9. No hay WebSockets ni SSE; el contrato completo vive
 * aquí, regla por regla:
 *
 * 1. **Intervalo**: 15 s por defecto (`INTERVALO_REPOSO_MS`) y 10 s mientras el
 *    panel está activo (`INTERVALO_ACTIVO_MS`, por `aria-busy` o foco).
 * 2. **Jitter** ±20 % en cada espera para desincronizar clientes.
 * 3. **Backoff** 1, 2, 4, 8 y 15 s ante `5xx`/red, con tope de 15 s, que se
 *    reinicia al primer ciclo con éxito.
 * 4. **Pausa** con `document.visibilityState !== "visible"`; al volver, un
 *    `visibilitychange` dispara el refresco inmediato.
 * 5. **Caché**: `If-None-Match` con el último `ETag`; un `304` no actualiza
 *    ningún estado, así que no re-renderiza.
 * 6. **Cancelación**: un `AbortController` por ciclo y otro abortado al
 *    desmontar o al cambiar de recurso.
 * 7. **Datos**: el estado se reemplaza íntegro con `datos`; nunca se fusionan
 *    parches.
 *
 * Un ciclo que falla tampoco actualiza el intervalo del `useEffect`: la espera
 * se calcula en cada programación, y `activo` se lee por referencia para que un
 * cambio de foco no reinicie el ciclo con una petición extra.
 */
import { useEffect, useRef, useState } from "react";

import { ErrorApiRespuesta, pedir } from "./cliente";
import type { SobreRespuesta } from "./esquema";

/** Intervalo de reposo (§9: 15 s en `/rampa/alertas*` y estado). */
export const INTERVALO_REPOSO_MS = 15_000;
/** Intervalo con el panel activo (`aria-busy` o foco). */
export const INTERVALO_ACTIVO_MS = 10_000;
/** Escalones de recuperación ante `5xx`/red; el último es el tope. */
export const RETRASOS_RECUPERACION_MS = [1_000, 2_000, 4_000, 8_000, 15_000] as const;
/**
 * Tope explícito del backoff (§9: «15 s máximo»). No depende de `intervaloMs`
 * ni de `activo`: la cadencia de 10 s con el panel activo es otra regla y nunca
 * recorta la escalera de recuperación.
 */
export const RECUPERACION_MAXIMA_MS = 15_000;

/** Error visible de la UI: el del sobre o el de red/transporte. */
export type ErrorPolling = ErrorApiRespuesta | Error;

/** Ajustes de una consulta periódica. */
export type OpcionesPolling = {
  /** `true` mientras el panel tiene foco o está ocupado (`aria-busy`). */
  activo?: boolean;
  /** `false` desactiva el ciclo (por ejemplo, un filtro incompleto). */
  habilitado?: boolean;
  /** `true` para rutas públicas como `/salud`, que no exigen token. */
  sinToken?: boolean;
};

/**
 * Retraso base antes del siguiente ciclo, sin jitter. Son dos reglas distintas:
 *
 * - **éxito** (`fallos = 0`): la cadencia vigente, 15 s en reposo o 10 s con el
 *   panel activo (`aria-busy` o foco);
 * - **fallo** (`fallos > 0`): la escalera 1, 2, 4, 8 y 15 s, con el tope
 *   explícito `RECUPERACION_MAXIMA_MS`, independiente de `intervaloMs` y de
 *   `activo`.
 */
export function retrasoBase(fallos: number, intervaloMs: number, activo: boolean): number {
  if (fallos <= 0) {
    return activo ? Math.min(intervaloMs, INTERVALO_ACTIVO_MS) : intervaloMs;
  }
  const indice = Math.min(fallos - 1, RETRASOS_RECUPERACION_MS.length - 1);
  return Math.min(
    RECUPERACION_MAXIMA_MS,
    RETRASOS_RECUPERACION_MS[indice] ?? RECUPERACION_MAXIMA_MS,
  );
}

/** Aplica el jitter de ±20 % al retraso base. */
export function conJitter(retraso: number): number {
  return retraso * (0.8 + Math.random() * 0.4);
}

/** Consulta `ruta` periódicamente y publica el sobre, el error y la carga. */
export function usePolling<T>(
  ruta: string | null,
  token: string,
  intervaloMs = INTERVALO_REPOSO_MS,
  opciones: OpcionesPolling = {},
) {
  const { activo = false, habilitado = true, sinToken = false } = opciones;

  const [sobre, setSobre] = useState<SobreRespuesta<T> | null>(null);
  const [error, setError] = useState<ErrorPolling | null>(null);
  const [cargando, setCargando] = useState(
    () => ruta !== null && habilitado && (sinToken || token !== ""),
  );

  const cargandoRef = useRef(cargando);
  const marcarCargando = (valor: boolean): void => {
    // React puede re-renderizar una vez al asignar el mismo valor; un `304`
    // solo cumple «no re-renderiza» si no se llama a ningún `setState`.
    if (cargandoRef.current === valor) return;
    cargandoRef.current = valor;
    setCargando(valor);
  };

  const etag = useRef<string | null>(null);
  const fallos = useRef(0);
  const recibioRespuesta = useRef(false);
  const activoRef = useRef(activo);
  activoRef.current = activo;

  useEffect(() => {
    const puedeConsultar = ruta !== null && habilitado && (sinToken || token !== "");

    // Cambió el recurso (ruta, token o habilitación): se descarta lo anterior.
    etag.current = null;
    fallos.current = 0;
    recibioRespuesta.current = false;
    setSobre(null);
    setError(null);
    marcarCargando(puedeConsultar);

    let cancelado = false;
    let temporizador: number | undefined;
    let control: AbortController | null = null;
    let cicloEnCurso = false;
    // Volver a la pestaña durante una petición en vuelo no puede perder el
    // refresco: se anota y el siguiente ciclo arranca con espera 0 al terminar.
    let refrescoPendiente = false;

    function programar(espera: number): void {
      if (temporizador !== undefined) window.clearTimeout(temporizador);
      temporizador = window.setTimeout(() => {
        void ciclo();
      }, espera);
    }

    async function ciclo(): Promise<void> {
      if (cancelado) return;
      if (cicloEnCurso) {
        refrescoPendiente = true;
        return;
      }
      // Al volver de una pestaña oculta o al disparar un temporizador viejo, solo
      // puede quedar una espera pendiente: se cancela antes de programar otra.
      if (temporizador !== undefined) {
        window.clearTimeout(temporizador);
        temporizador = undefined;
      }
      // Sin token, sin ruta o con el ciclo deshabilitado: «sin datos» explícito.
      if (!puedeConsultar) {
        marcarCargando(false);
        return;
      }
      // Pestaña oculta: el ciclo se detiene; `visibilitychange` lo reanuda.
      if (document.visibilityState !== "visible") {
        marcarCargando(false);
        return;
      }

      cicloEnCurso = true;
      // Un `AbortController` por ciclo: el anterior no puede seguir vivo.
      control?.abort();
      const actual = new AbortController();
      control = actual;
      if (!recibioRespuesta.current) marcarCargando(true);

      try {
        const resultado = await pedir<T>(ruta, {
          token,
          etag: etag.current ?? undefined,
          senal: actual.signal,
        });
        if (cancelado || actual.signal.aborted) return;
        if (resultado.tipo === "sin_cambios") {
          // 304: nada cambió, ningún `setState` y por tanto ningún render.
          return;
        }
        recibioRespuesta.current = true;
        etag.current = resultado.etag;
        // Reemplazo íntegro del estado: nunca se fusionan parches.
        setSobre(resultado.sobre);
        setError(null);
        fallos.current = 0;
      } catch (causa: unknown) {
        if (cancelado || actual.signal.aborted) return;
        setError(causa instanceof Error ? causa : new Error("Fallo de red al consultar la API."));
        fallos.current += 1;
      } finally {
        cicloEnCurso = false;
        if (!cancelado && control === actual) {
          marcarCargando(false);
          if (refrescoPendiente) {
            // Refresco pedido por `visibilitychange`: inmediato, una sola espera.
            refrescoPendiente = false;
            programar(0);
          } else {
            programar(conJitter(retrasoBase(fallos.current, intervaloMs, activoRef.current)));
          }
        }
      }
    }

    function alVolver(): void {
      if (document.visibilityState === "visible") void ciclo();
    }

    document.addEventListener("visibilitychange", alVolver);
    void ciclo();

    return () => {
      cancelado = true;
      control?.abort();
      window.clearTimeout(temporizador);
      document.removeEventListener("visibilitychange", alVolver);
    };
  }, [ruta, token, intervaloMs, habilitado, sinToken]);

  return { sobre, error, cargando };
}
