/**
 * Navegación por rol y gating de permisos (`AGENT.md` §8, `T6`).
 *
 * Cada rol recibe exactamente el conjunto de pantallas que autoriza la matriz
 * de §8. Una ruta solicitada fuera de ese conjunto se bloquea con un motivo
 * legible sin disparar ninguna consulta a la API.
 */
import type { Rol } from "../api/sesion";

export type Pantalla =
  | "equipaje"
  | "copiloto"
  | "alertas"
  | "simulacion"
  | "metricas"
  | "perfil";

const PANTALLAS_CONOCIDAS: readonly Pantalla[] = [
  "equipaje",
  "copiloto",
  "alertas",
  "simulacion",
  "metricas",
  "perfil",
];

/** Matriz de pantallas permitidas por rol (`AGENT.md:833-840`). */
export const PANTALLAS_POR_ROL: Record<Rol, readonly Pantalla[]> = {
  pasajero: ["equipaje", "copiloto"],
  operador: ["alertas", "simulacion", "metricas", "perfil"],
  presentador: ["alertas", "equipaje"],
};

/** Etiqueta principal de navegación de cada pantalla. */
export const TITULO_PANTALLA: Record<Pantalla, string> = {
  equipaje: "Estado de mi equipaje",
  copiloto: "Copiloto de Equipaje",
  alertas: "Alertas de rampa",
  simulacion: "Simulación",
  metricas: "Métricas del modelo",
  perfil: "Perfil de vuelo",
};

/** Descripción breve mostrada en el riel de escritorio. */
export const SUBTITULO_PANTALLA: Record<Pantalla, string> = {
  equipaje: "Lecturas confirmadas e historial",
  copiloto: "Consultas guiadas y procedimientos",
  alertas: "Bandeja, decisiones y cierre de tramos",
  simulacion: "Avance del reloj operativo",
  metricas: "Auditoría del último lote SVM",
  perfil: "Grupos retrospectivos K-Means",
};

const DESCRIPCION_SECCION: Record<Pantalla, string> = {
  equipaje: "estado de equipaje",
  copiloto: "copiloto de equipaje",
  alertas: "alertas de rampa",
  simulacion: "simulación operativa",
  metricas: "métricas del modelo",
  perfil: "perfil retrospectivo de vuelo",
};

export type DecisionAcceso =
  | { permitida: true }
  | { permitida: false; motivo: string };

/** Pantallas concedidas a un rol según la matriz de §8. */
export function pantallasDe(rol: Rol): readonly Pantalla[] {
  return PANTALLAS_POR_ROL[rol];
}

/** Decide si `rol` puede abrir `pantalla` y explica el motivo si no. */
export function puedeVer(rol: Rol, pantalla: Pantalla): DecisionAcceso {
  if (PANTALLAS_POR_ROL[rol].includes(pantalla)) {
    return { permitida: true };
  }
  return {
    permitida: false,
    motivo: `La sección de ${DESCRIPCION_SECCION[pantalla]} no está disponible para tu rol (${rol}) según la matriz de permisos de §8.`,
  };
}

/** Extrae una pantalla válida del hash de la URL sin aceptar roles ni tokens. */
export function pantallaDeHash(hash: string): Pantalla | null {
  const limpio = hash.replace(/^#\/?/u, "").trim().toLowerCase();
  if (limpio === "") return null;
  if ((PANTALLAS_CONOCIDAS as readonly string[]).includes(limpio)) {
    return limpio as Pantalla;
  }
  return null;
}

/** Construye el hash canónico (`#/pantalla`) para una pantalla. */
export function hashDePantalla(pantalla: Pantalla): string {
  return `#/${pantalla}`;
}
