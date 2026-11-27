/**
 * Presentación única de los cinco estados de UI de §9, compartida por ambos
 * paneles: `cargando` (esqueleto), `datos`, `datos + avisos[]` (banda
 * informativa), `error` (`mensaje` + `traza_id` copiable) y `sin datos`
 * (mensaje explícito, nunca un panel vacío en silencio).
 */
import { useState } from "react";
import type { ReactNode } from "react";

import { ErrorApiRespuesta } from "../api/cliente";
import type { Aviso, ErrorApi, Meta, SobreRespuesta } from "../api/esquema";
import type { ErrorPolling } from "../api/usePolling";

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
      <span>Cargando…</span>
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
            <strong>{aviso.codigo}</strong> <span>{aviso.mensaje}</span>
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
      <p className="error-detalle">
        {error !== undefined && <span>{error.codigo}</span>}
        {http !== undefined && http > 0 && <span> · HTTP {http}</span>}
      </p>
      {traza !== undefined && (
        <p className="error-traza">
          <span>traza_id</span> <code>{traza}</code>{" "}
          <button type="button" className="boton-secundario" onClick={() => void copiar()}>
            Copiar traza
          </button>
          {copiado && <span className="copiado">copiada</span>}
        </p>
      )}
    </div>
  );
}

/** Recordatorio explícito cuando aún no hay token de prueba configurado. */
export function SinToken() {
  return (
    <p className="sin-datos">
      Falta el token de Supabase Auth. Pégalo arriba (campo de prueba local) para consultar la API.
    </p>
  );
}

/** Pie del sobre con la procedencia de los datos, sin secretos. */
export function PieMeta({ meta }: { meta: Meta }) {
  return (
    <p className="pie-meta">
      <span>traza_id</span> <code>{meta.traza_id}</code> · <span>{meta.recurso}</span> · origen{" "}
      {meta.origen} · datos {meta.version_datos}
      {meta.corte_utc !== null && <> · corte {meta.corte_utc}</>}
    </p>
  );
}
