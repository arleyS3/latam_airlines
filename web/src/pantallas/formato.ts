/**
 * Ayudas de presentación compartidas por las pantallas: fechas en UTC, cifras
 * legibles y validaciones de los parámetros del contrato (§5). Nada de esto
 * inventa datos: solo formatea lo que publica el sobre.
 */
import { PREFIJO_API } from "../api/cliente";

/** Fecha ISO-8601 en hora UTC con segundos; `—` si falta. */
export function fechaUtc(iso: string | null | undefined): string {
  if (iso === null || iso === undefined || iso === "") return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  return `${fecha.toISOString().replace("T", " ").replace(/\.\d{3}Z$/u, "Z")}`;
}

/** Número con separador de miles es-CL y decimales fijos. */
export function numero(valor: number, decimales = 0): string {
  return valor.toLocaleString("es-CL", {
    minimumFractionDigits: decimales,
    maximumFractionDigits: decimales,
  });
}

/** `true`/`false` explícito, para banderas del contrato. */
export function siNo(valor: boolean): string {
  return valor ? "true" : "false";
}

/** Construye `?a=1&b=2` omitiendo valores vacíos. */
export function consulta(parametros: Record<string, string>): string {
  const buscador = new URLSearchParams();
  for (const [clave, valor] of Object.entries(parametros)) {
    if (valor !== "") buscador.set(clave, valor);
  }
  const texto = buscador.toString();
  return texto === "" ? "" : `?${texto}`;
}

/** Ruta del contrato para el estado de un equipaje (§5.1). */
export function rutaEquipaje(codigo: string, corte: string): string {
  return `${PREFIJO_API}/equipajes/${encodeURIComponent(codigo)}/estado${consulta({ corte })}`;
}

/** Ruta del contrato para el listado de alertas (§5.3). */
export function rutaAlertas(aeropuerto: string, estado: string, prioridad: string): string {
  return `${PREFIJO_API}/rampa/alertas${consulta({ airport: aeropuerto, estado, prioridad })}`;
}

/** Ruta del contrato para el detalle de una alerta (§5.4). */
export function rutaAlerta(alertaId: string): string {
  return `${PREFIJO_API}/rampa/alertas/${encodeURIComponent(alertaId)}`;
}

/** Ruta del contrato para la decisión de una alerta (§5.6). */
export function rutaDecision(alertaId: string): string {
  return `${rutaAlerta(alertaId)}/decision`;
}

/** Ruta del contrato para el perfil retrospectivo del vuelo (§5.8). */
export function rutaPerfilVuelo(vueloId: string): string {
  return `${PREFIJO_API}/vuelos/${encodeURIComponent(vueloId)}/perfil`;
}

export const RUTA_SALUD = `${PREFIJO_API}/salud`;
export const RUTA_METRICAS = `${PREFIJO_API}/modelo/metricas`;
export const RUTA_CONSULTAS = `${PREFIJO_API}/copiloto/consultas`;
export const RUTA_SIMULACION = `${PREFIJO_API}/simulacion/avanzar`;
