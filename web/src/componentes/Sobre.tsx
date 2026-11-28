/**
 * Presentación única de los cinco estados de UI de §9, compartida por todos los
 * paneles: `cargando` (esqueleto), `datos`, `datos + avisos[]` (banda
 * informativa), `error` (`mensaje` + `traza_id` copiable) y `sin datos`
 * (mensaje explícito, nunca un panel vacío en silencio).
 */
import { useState } from "react";
import type { ReactNode } from "react";

import { ErrorApiRespuesta } from "../api/cliente";
import type { Aviso, ErrorApi, Meta, SobreRespuesta } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";
import { fechaCortaUtc } from "../pantallas/formato";

/** Rama de éxito del sobre. */
export type SobreExitoso<T> = Extract<SobreRespuesta<T>, { ok: true }>;

export type PropsSobre<T> = {
  sobre: SobreRespuesta<T> | null;
  error?: ErrorPolling | null;
  cargando?: boolean;
  estaVacio?: (datos: T) => boolean;
  mensajeVacio?: string;
  /** Texto del estado «sin datos» cuando todavía no hubo respuesta. */
  mensajeSinRespuesta?: string;
  children: (datos: T, sobre: SobreExitoso<T>) => ReactNode;
};

const SIN_DATOS = "Sin datos todavía. Inicia sesión y vuelve a intentarlo.";

export function Sobre<T>({
  sobre,
  error = null,
  cargando = false,
  estaVacio,
  mensajeVacio,
  mensajeSinRespuesta,
  children,
}: PropsSobre<T>) {
  if (error !== null) {
    return error instanceof ErrorApiRespuesta ? (
      <BloqueError error={error.sobre} http={error.http} />
    ) : (
      <BloqueError mensaje={error.message} />
    );
  }

  if (sobre === null) {
    return cargando ? (
      <Esqueleto />
    ) : (
      <p className="sin-datos">{mensajeSinRespuesta ?? SIN_DATOS}</p>
    );
  }

  if (!sobre.ok) {
    return <BloqueError error={sobre.error} />;
  }

  const vacio = estaVacio?.(sobre.datos) ?? false;
  return (
    <>
      <BandaAvisos avisos={sobre.avisos} />
      {vacio ? (
        <p className="sin-datos">{mensajeVacio ?? "La consulta no devolvió datos al corte."}</p>
      ) : (
        children(sobre.datos, sobre)
      )}
    </>
  );
}

/** Esqueleto de carga con `role="status"` para lectores de pantalla. */
export function Esqueleto({ lineas = 3 }: { lineas?: number }) {
  return (
    <div className="esqueleto" role="status" aria-busy="true">
      <span className="micro">Cargando…</span>
      {Array.from({ length: lineas }, (_, indice) => (
        <span className="esqueleto-linea" key={indice} aria-hidden="true" />
      ))}
    </div>
  );
}

/** Banda informativa de `avisos[]`; `[]` no pinta nada. */
export function BandaAvisos({ avisos }: { avisos: Aviso[] }) {
  if (avisos.length === 0) return null;
  return (
    <aside className="avisos" aria-label="Avisos de la respuesta">
      <ul>
        {avisos.map((aviso) => (
          <li key={`${aviso.codigo}-${aviso.mensaje}`} data-nivel={aviso.nivel}>
            <span className="aviso-codigo mono">{aviso.codigo}</span>{" "}
            <span>{aviso.mensaje}</span>
          </li>
        ))}
      </ul>
    </aside>
  );
}

/** Bloque de error: mensaje del contrato y `traza_id` copiable. */
export function BloqueError({
  error,
  http,
  mensaje,
}: {
  error?: ErrorApi;
  http?: number;
  mensaje?: string;
}) {
  const traza = error?.traza_id;
  const [copiado, setCopiado] = useState(false);
  const texto = error?.mensaje ?? mensaje ?? "No se pudo completar la petición.";

  async function copiar() {
    if (traza === undefined) return;
    if (navigator.clipboard === undefined) return;
    try {
      await navigator.clipboard.writeText(traza);
      setCopiado(true);
    } catch {
      setCopiado(false);
    }
  }

  return (
    <div className="error" role="alert">
      <p className="error-mensaje">{texto}</p>
      {(error !== undefined || (http !== undefined && http > 0)) && (
        <p className="error-detalle">
          {error !== undefined && <span className="mono">{error.codigo}</span>}
          {http !== undefined && http > 0 && <span className="mono"> · HTTP {http}</span>}
        </p>
      )}
      {traza !== undefined && (
        <div className="error-traza">
          <span>
            traza_id <code className="mono">{traza}</code>
          </span>
          <button type="button" className="boton-secundario" onClick={() => void copiar()}>
            Copiar traza
          </button>
          {copiado && <span className="copiado">Copiada</span>}
        </div>
      )}
    </div>
  );
}

/** Recordatorio explícito cuando no hay sesión activa. */
export function SinToken() {
  return <p className="sin-datos">{SIN_DATOS}</p>;
}

/** Pie discreto con frescura visible y trazabilidad técnica plegable. */
export function PieMeta({ meta }: { meta: Meta }) {
  return (
    <div className="pie-meta">
      <div className="pie-meta-frescura">
        <span className="punto-frescura" aria-hidden="true" />
        <span>
          {meta.corte_utc !== null
            ? `Datos al corte ${fechaCortaUtc(meta.corte_utc)}`
            : `Actualizado ${fechaCortaUtc(meta.generado_en)}`}
        </span>
        <span className="sep" aria-hidden="true">
          ·
        </span>
        <span>versión {meta.version_datos}</span>
      </div>

      <details className="detalles-tecnicos">
        <summary>Detalles técnicos</summary>
        <p className="micro mono">
          traza_id {meta.traza_id} · recurso {meta.recurso} · origen {meta.origen}
          {meta.corte_utc !== null ? ` · corte ${meta.corte_utc}` : ""}
        </p>
      </details>
    </div>
  );
}
