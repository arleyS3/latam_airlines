/**
 * Cliente único de §9: **un solo punto de parseo** para las nueve rutas
 * publicadas de `/api/v1`.
 *
 * Reglas que este módulo concentra:
 * - `Authorization: Bearer <jwt>` y `Accept: application/json` siempre;
 * - `Content-Type` solo cuando hay cuerpo, `If-None-Match` solo con `etag` y
 *   `Idempotency-Key` solo cuando la mutación la exige;
 * - `304` se traduce a `sin_cambios` **sin parsear** el cuerpo;
 * - un sobre con `ok: false` se lanza como `ErrorApiRespuesta` con el `error`
 *   del contrato y el `status` HTTP, para que la UI muestre `mensaje` y
 *   `traza_id` sin inventar nada;
 * - la base se lee de `VITE_API_BASE_URL` (sin barra final): vacía o ausente
 *   significa **mismo origen** (el proxy de desarrollo de Vite reenvía
 *   `/api/v1` a la API local, así el navegador nunca cruza de origen y la
 *   regla de CORS de `AGENT.md:825` no aplica); una URL absoluta significa
 *   acceso directo, que exige un origen `https` autorizado por la API.
 */
import type { ErrorApi, SobreRespuesta } from "./esquema";

/** Prefijo común de las rutas publicadas (§5). */
export const PREFIJO_API = "/api/v1";

/** Error del sobre único: `codigo`, `mensaje`, `detalle` y `traza_id` (§4.3). */
export class ErrorApiRespuesta extends Error {
  constructor(
    readonly sobre: ErrorApi,
    readonly http: number,
  ) {
    super(sobre.mensaje);
    this.name = "ErrorApiRespuesta";
  }
}

/** Resultado de una lectura: datos nuevos o `304` sin cambios. */
export type Resultado<T> =
  | { tipo: "datos"; sobre: SobreRespuesta<T>; etag: string | null }
  | { tipo: "sin_cambios"; etag: string | null };

/** Opciones de una petición al servicio. */
export type OpcionesPeticion = {
  token: string;
  metodo?: "GET" | "POST";
  cuerpo?: unknown;
  etag?: string;
  idempotencyKey?: string;
  senal?: AbortSignal;
};

/**
 * Base de la API desde `VITE_API_BASE_URL` (se recorta la barra final).
 *
 * Devuelve `""` cuando la variable falta o está vacía: es el modo
 * mismo-origen, en el que las peticiones salen relativas a la página y el proxy
 * de Vite las reenvía a la API local.
 */
function baseApi(): string {
  const configurada: unknown = import.meta.env.VITE_API_BASE_URL;
  return typeof configurada === "string" ? configurada.replace(/\/+$/u, "") : "";
}

/** Ejecuta una petición tipada contra el sobre único de la API. */
export async function pedir<T>(ruta: string, opciones: OpcionesPeticion): Promise<Resultado<T>> {
  const base = baseApi();

  // Con `base` vacía la ruta ya empieza por `/`, así que la URL queda relativa
  // al origen de la página y pasa por el proxy de desarrollo.
  const respuesta = await fetch(`${base}${ruta}`, {
    method: opciones.metodo ?? "GET",
    signal: opciones.senal,
    headers: {
      Authorization: `Bearer ${opciones.token}`,
      Accept: "application/json",
      ...(opciones.cuerpo !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(opciones.etag ? { "If-None-Match": opciones.etag } : {}),
      ...(opciones.idempotencyKey ? { "Idempotency-Key": opciones.idempotencyKey } : {}),
    },
    body: opciones.cuerpo !== undefined ? JSON.stringify(opciones.cuerpo) : undefined,
  });

  if (respuesta.status === 304) {
    return { tipo: "sin_cambios", etag: opciones.etag ?? null };
  }

  const sobre = (await respuesta.json()) as SobreRespuesta<T>;
  if (!sobre.ok) throw new ErrorApiRespuesta(sobre.error, respuesta.status);
  return { tipo: "datos", sobre, etag: respuesta.headers.get("ETag") };
}
