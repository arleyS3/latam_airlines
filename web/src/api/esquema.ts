/**
 * Capa fina de nombres del contrato (§9) sobre `tipos.gen.ts`.
 *
 * `tipos.gen.ts` es **generado** por `openapi-typescript` y nunca se edita a
 * mano (§4.4); sus esquemas viven anidados en `components["schemas"]` y los
 * sobres genéricos se materializan como `Sobre_<X>_`. Este módulo solo publica
 * los nombres y las formas que declara §9 para que las pantallas importen
 * siempre de aquí.
 *
 * Divergencias conscientes entre §9 y el OpenAPI publicado (se prefieren los
 * tipos generados porque describen lo que la API responde hoy, §4.4):
 *
 * - `SobreRespuesta<T>` es una unión discriminada por `ok`; los `Sobre_<X>_`
 *   generados la publican como `ok: boolean` con `datos: X | null`, que no
 *   permite estrechar. Se declara la unión de §9 sobre `Meta`/`ErrorApi`.
 * - `Riesgo`: §9 lo declara con `disponible: true | false` booleanos;
 *   `openapi-typescript` convierte el discriminador booleano en los literales
 *   de cadena `"true"`/`"false"`. En el JSON viaja un booleano, así que se
 *   declara con los booleanos de §9 y `AlertaDetalle` hereda esa corrección.
 * - `AlertaDetalle` de §9 exige `confirmacion_requerida: true` y un `riesgo`
 *   no nulo; §5.4 publica `confirmacion_requerida: false` cuando la alerta ya
 *   tiene decisión, omite `riesgo` para `presentador` y agrega `motivo` y
 *   `antiguedad_min`. Se conservan las claves publicadas y se hace `riesgo`
 *   anulable.
 * - `ConsultaCopiloto` de §9 no declara `idempotente`; el OpenAPI sí lo
 *   publica (§4.2) y la UI lo necesita para mostrar la repetición.
 */
import type { components } from "./tipos.gen";

type Esquemas = components["schemas"];

/** `meta` del sobre único (§4.1). */
export type Meta = Esquemas["Meta"];
/** Elemento de `avisos`; siempre presente, `[]` cuando no hay nada (§4.2). */
export type Aviso = Esquemas["Aviso"];
/** Catálogo cerrado de `error.codigo` (§4.3). */
export type CodigoError = Esquemas["CodigoError"];
/** Cuerpo de `error` cuando `ok` es `false` (§4.3). */
export type ErrorApi = Esquemas["ErrorApi"];

/** Un escaneo de `ultimo_escaneo` y de `historial` (§5.1). */
export type Escaneo = Esquemas["EscaneoEstado"];
/** `datos` de `GET /api/v1/equipajes/{codigo}/estado` (§5.1). */
export type EstadoEquipaje = Esquemas["EstadoEquipaje"];

/** Un segmento de la respuesta mixta del Copiloto (§5.2). */
export type Segmento = Esquemas["SegmentoConsulta"];
/** `datos` de `POST /api/v1/copiloto/consultas` (§5.2). */
export type ConsultaCopiloto = Esquemas["ConsultaCopiloto"];

/** Item de `GET /api/v1/rampa/alertas` (§5.3). */
export type AlertaResumen = Esquemas["AlertaResumen"];
/** Motivo operativo del detalle de alerta (§5.4). */
export type MotivoAlerta = Esquemas["MotivoAlerta"];
/** Un paso de la ruta A* del Centinela (§5.4, §6.1). */
export type PasoRuta = Esquemas["PasoRuta"];
/** Ruta A* del detalle de alerta (§5.4). */
export type RutaAlerta = Esquemas["RutaAlerta"];

/**
 * Variantes de `riesgo` del detalle de alerta (§5.4): nunca son un veredicto,
 * solo un puntaje orientativo con umbral.
 */
export type Riesgo =
  | {
      disponible: true;
      puntaje: number;
      umbral: number;
      supera_umbral: boolean;
      modelo: string;
      corte_utc: string;
    }
  | { disponible: false; motivo: string };

/**
 * `datos` de `GET /api/v1/rampa/alertas/{alerta_id}` (§5.4): las claves del
 * resumen más `ruta`, `riesgo` y `confirmacion_requerida`, con las claves
 * publicadas `motivo` y `antiguedad_min`. `riesgo` falta en la respuesta del
 * `presentador`, por eso es anulable aquí.
 */
export type AlertaDetalle = Omit<Esquemas["AlertaDetalle"], "riesgo"> & {
  riesgo: Riesgo | null;
};

/** `datos` del `POST` de decisión (§5.6). */
export type DecisionEjecutada = Esquemas["DecisionEjecutada"];
/** `datos` del `GET` de auditoría de la decisión (§5.6). */
export type DecisionRegistrada = Esquemas["DecisionRegistrada"];

/** `datos` de `POST /api/v1/simulacion/avanzar` (§5.5). */
export type AvanceSimulacion = Esquemas["AvanceSimulacion"];
/** Cuerpo de `POST /api/v1/simulacion/avanzar` (§5.5). */
export type SolicitudAvance = Esquemas["SolicitudAvance"];

/** `datos` de `GET /api/v1/modelo/metricas` (§5.7). */
export type MetricasModelo = Esquemas["MetricasModelo"];
/** `datos` de `GET /api/v1/panel/decisiones` (agregado de decisiones humanas). */
export type PanelDecisiones = Esquemas["PanelDecisiones"];
/** Arco dirigido cerrado en una simulación what-if (`GET /api/v1/rampa/ruta`). */
export type AristaCerrada = Esquemas["AristaCerrada"];
/** `datos` de `GET /api/v1/rampa/ruta` (what-if de cierre de tramos, §6.1). */
export type EvaluacionRuta = Esquemas["EvaluacionRuta"];
/** `datos` de `GET /api/v1/vuelos/{vuelo_id}/perfil` (§5.8). */
export type PerfilVuelo = Esquemas["PerfilVuelo"];
/** `datos` de `GET /api/v1/salud` (§5). */
export type EstadoSalud = Esquemas["EstadoSalud"];

/** Cuerpo de `POST /api/v1/copiloto/consultas` (§5.2). */
export type SolicitudConsulta = Esquemas["SolicitudConsulta"];
/** Cuerpo de `POST /api/v1/rampa/alertas/{id}/decision` (§5.6). */
export type SolicitudDecision = Esquemas["SolicitudDecision"];

/** Colección paginada por keyset (§4.2, §5.3). */
export interface Lista<T> {
  items: T[];
  siguiente_cursor: string | null;
}

/** Sobre único de §4.1: éxito y error comparten forma, solo cambia `ok`. */
export type SobreRespuesta<T> =
  | { ok: true; datos: T; error: null; meta: Meta; avisos: Aviso[] }
  | { ok: false; datos: null; error: ErrorApi; meta: Meta; avisos: Aviso[] };
