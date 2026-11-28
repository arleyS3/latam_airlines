/**
 * Ayudas de presentación compartidas por las pantallas: fechas en UTC, cifras
 * legibles, etiquetas en español natural y construcción de rutas del contrato
 * (§5). Nada inventa datos: solo formatea lo que publica el sobre.
 */
import { PREFIJO_API } from "../api/cliente";

/** Fecha ISO-8601 en hora UTC con segundos; `—` si falta. */
export function fechaUtc(iso: string | null | undefined): string {
  if (iso === null || iso === undefined || iso === "") return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  return `${fecha.toISOString().replace("T", " ").replace(/\.\d{3}Z$/u, "Z")}`;
}

/** Hora corta UTC (`dd/mm/aaaa hh:mm UTC`) para cabeceras y tarjetas limpias. */
export function fechaCortaUtc(iso: string | null | undefined): string {
  if (iso === null || iso === undefined || iso === "") return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  const dia = String(fecha.getUTCDate()).padStart(2, "0");
  const mes = String(fecha.getUTCMonth() + 1).padStart(2, "0");
  const anio = fecha.getUTCFullYear();
  const hora = String(fecha.getUTCHours()).padStart(2, "0");
  const min = String(fecha.getUTCMinutes()).padStart(2, "0");
  return `${dia}/${mes}/${anio} ${hora}:${min} UTC`;
}

/** Hora local corta del navegador (`hh:mm hora local`); `null` si la fecha no es válida. */
export function horaLocalCorta(iso: string | null | undefined): string | null {
  if (iso === null || iso === undefined || iso === "") return null;
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return null;
  const hora = String(fecha.getHours()).padStart(2, "0");
  const min = String(fecha.getMinutes()).padStart(2, "0");
  return `${hora}:${min} hora local`;
}

/**
 * Convierte el valor de `<input type="datetime-local">` (`YYYY-MM-DDTHH:MM`)
 * en una cadena ISO-8601 UTC estricta con sufijo `Z` (`YYYY-MM-DDTHH:MM:00Z`).
 */
export function localAUtcIso(valorDatetimeLocal: string): string {
  const limpio = valorDatetimeLocal.trim();
  const coincidencia = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/u.exec(limpio);
  if (coincidencia === null) return "";
  const anio = Number(coincidencia[1]);
  const mes = Number(coincidencia[2]);
  const dia = Number(coincidencia[3]);
  const hora = Number(coincidencia[4]);
  const minuto = Number(coincidencia[5]);
  const segundo = coincidencia[6] !== undefined ? Number(coincidencia[6]) : 0;
  const fecha = new Date(anio, mes - 1, dia, hora, minuto, segundo, 0);
  if (Number.isNaN(fecha.getTime())) return "";
  return fecha.toISOString().replace(/\.\d{3}Z$/u, "Z");
}

/** Convierte una fecha UTC ISO-8601 a valor `YYYY-MM-DDTHH:MM` para `<input type="datetime-local">`. */
export function utcIsoALocalInput(iso: string): string {
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return "";
  const anio = fecha.getFullYear();
  const mes = String(fecha.getMonth() + 1).padStart(2, "0");
  const dia = String(fecha.getDate()).padStart(2, "0");
  const hora = String(fecha.getHours()).padStart(2, "0");
  const min = String(fecha.getMinutes()).padStart(2, "0");
  return `${anio}-${mes}-${dia}T${hora}:${min}`;
}

/** Etiqueta legible para el modo de respuesta del Copiloto (§5.2). */
export function etiquetaModoCopiloto(modo: string): string {
  const mapa: Record<string, string> = {
    CLASIFICADOR_EXTERNO: "Clasificador IA",
    RESPALDO_ESTRUCTURADO: "Respaldo local TF-IDF",
    ESTRUCTURADO: "Motor local TF-IDF",
  };
  return mapa[modo] ?? modo;
}

/** Etiqueta legible para la intención detectada por el Copiloto (§5.2). */
export function etiquetaIntencionCopiloto(intencion: string): string {
  const mapa: Record<string, string> = {
    ESTADO: "Estado del equipaje",
    PROCEDIMIENTO: "Procedimiento",
    MIXTA: "Mixta (estado + procedimiento)",
    ACLARACION: "Aclaración",
    FUERA_DE_ALCANCE: "Fuera de alcance",
  };
  return mapa[intencion] ?? intencion;
}

/** Patrón vigente de códigos de equipaje (semilla de 6 dígitos o cron de 13 dígitos). */
export const PATRON_EQUIPAJE = /^BAG-(?:\d{6}|9\d{12})$/u;

/** Tres maletas oficiales de demostración (`api/datos/titulares.py`). */
export const MALETAS_DEMO = ["BAG-000040", "BAG-000317", "BAG-000742"] as const;

export type AtajoCorte = { etiqueta: string; utc: string };

/** Atajos reales de viaje en el tiempo por maleta de demostración (`eventos_escaneo.csv`). */
export const ATAJOS_CORTE_DEMO: Record<string, readonly AtajoCorte[]> = {
  "BAG-000040": [
    { etiqueta: "Check-in", utc: "2026-07-01T17:36:00Z" },
    { etiqueta: "En vuelo", utc: "2026-07-01T20:00:00Z" },
    { etiqueta: "Llegada a faja", utc: "2026-07-01T23:55:00Z" },
  ],
  "BAG-000317": [
    { etiqueta: "Check-in", utc: "2026-07-04T22:10:00Z" },
    { etiqueta: "En vuelo", utc: "2026-07-05T00:00:00Z" },
    { etiqueta: "Llegada a faja", utc: "2026-07-05T04:15:00Z" },
  ],
  "BAG-000742": [
    { etiqueta: "Check-in", utc: "2026-07-09T16:40:00Z" },
    { etiqueta: "En vuelo", utc: "2026-07-09T20:00:00Z" },
    { etiqueta: "Llegada a faja", utc: "2026-07-09T23:59:00Z" },
  ],
};

/** Número con separador de miles es-CL y decimales fijos. */
export function numero(valor: number, decimales = 0): string {
  return valor.toLocaleString("es-CL", {
    minimumFractionDigits: decimales,
    maximumFractionDigits: decimales,
  });
}

/** Porcentaje legible desde una proporción 0..1; `—` cuando no aplica. */
export function porcentaje(valor: number | null | undefined, decimales = 1): string {
  if (valor === null || valor === undefined || Number.isNaN(valor)) return "—";
  return `${numero(valor * 100, decimales)} %`;
}

/** Duración legible en minutos o horas y minutos. */
export function duracionMinutos(minutos: number | null | undefined): string {
  if (minutos === null || minutos === undefined || Number.isNaN(minutos)) return "—";
  if (minutos < 60) return `${numero(minutos)} min`;
  const horas = Math.floor(minutos / 60);
  const resto = Math.round(minutos % 60);
  return resto === 0 ? `${horas} h` : `${horas} h ${String(resto).padStart(2, "0")} min`;
}

/** `true`/`false` explícito, para banderas del contrato. */
export function siNo(valor: boolean): string {
  return valor ? "true" : "false";
}

/** Etiqueta natural en español para los tipos de evento de escaneo (§2). */
export function etiquetaTipoEvento(tipo: string): string {
  const mapa: Record<string, string> = {
    CHECKIN: "Check-in",
    CLASIFICACION_ORIGEN: "Clasificación en origen",
    CARGA_CONFIRMADA: "Carga confirmada en avión",
    DESCARGA_CONFIRMADA: "Descarga confirmada",
    CLASIFICACION_DESTINO: "Clasificación en destino",
    INGRESO_FAJA: "Ingreso a faja de entrega",
  };
  return mapa[tipo] ?? tipo;
}

/** Titular humano para los tipos de alerta operativa (§2). */
export function etiquetaTipoAlerta(tipo: string): string {
  const mapa: Record<string, string> = {
    CARGA_SIN_ESCANEO: "Falta una lectura de carga",
    ENTREGA_NO_CONFIRMADA: "Entrega pendiente de confirmación",
  };
  return mapa[tipo] ?? tipo;
}

/** Etiqueta humana para el estado de una alerta (§5.3). */
export function etiquetaEstadoAlerta(estado: string): string {
  const mapa: Record<string, string> = {
    PENDIENTE_REVISION: "Pendiente de revisión",
    EN_REVISION: "En revisión",
    CONFIRMADA: "Confirmada",
    RECHAZADA: "Rechazada",
  };
  return mapa[estado] ?? estado;
}

/** Etiqueta humana para el nombre de una decisión (§5.6). */
export function etiquetaDecision(decision: string): string {
  const mapa: Record<string, string> = {
    CONFIRMADA: "Confirmada",
    RECHAZADA: "Rechazada",
    ESCALADA: "Escalada",
  };
  return mapa[decision] ?? decision;
}

/** Etiqueta humana para aeropuerto (`SCL`/`LIM`). */
export function etiquetaAeropuerto(codigo: string | null | undefined): string {
  const limpio = codigo?.trim().toUpperCase() ?? "";
  if (limpio === "LIM") return "Lima (LIM)";
  if (limpio === "SCL") return "Santiago (SCL)";
  if (limpio === "") return "SCL y LIM";
  return limpio;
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

/** Ruta del contrato para simular cierres what-if de tramos o nodos (§6.1). */
export function rutaCierreTramos(
  origen: string,
  destino: string,
  cerrar: readonly string[] = [],
  cerrarNodo: readonly string[] = [],
): string {
  const buscador = new URLSearchParams();
  buscador.set("origen", origen.trim().toUpperCase());
  buscador.set("destino", destino.trim().toUpperCase());
  for (const arista of cerrar) {
    const limpia = arista.trim().toUpperCase();
    if (limpia !== "") buscador.append("cerrar", limpia);
  }
  for (const nodo of cerrarNodo) {
    const limpio = nodo.trim().toUpperCase();
    if (limpio !== "") buscador.append("cerrar_nodo", limpio);
  }
  return `${PREFIJO_API}/rampa/ruta?${buscador.toString()}`;
}

/** Ruta del contrato para el perfil retrospectivo del vuelo (§5.8). */
export function rutaPerfilVuelo(vueloId: string): string {
  return `${PREFIJO_API}/vuelos/${encodeURIComponent(vueloId)}/perfil`;
}

export const RUTA_SALUD = `${PREFIJO_API}/salud`;
export const RUTA_METRICAS = `${PREFIJO_API}/modelo/metricas`;
export const RUTA_PANEL_DECISIONES = `${PREFIJO_API}/panel/decisiones`;
export const RUTA_CONSULTAS = `${PREFIJO_API}/copiloto/consultas`;
export const RUTA_SIMULACION = `${PREFIJO_API}/simulacion/avanzar`;
