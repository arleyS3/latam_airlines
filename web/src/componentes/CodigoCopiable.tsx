/**
 * Píldora compacta para identificadores largos (especialmente códigos generados
 * por `pg_cron` como `BAG-9261127183031`) con botón discreto de copiado.
 */
import { useState } from "react";

export function CodigoCopiable({
  etiqueta,
  valor,
}: {
  etiqueta?: string;
  valor: string;
}) {
  const [copiado, setCopiado] = useState(false);

  async function copiar(): Promise<void> {
    if (navigator.clipboard === undefined) return;
    try {
      await navigator.clipboard.writeText(valor);
      setCopiado(true);
      window.setTimeout(() => setCopiado(false), 1500);
    } catch {
      setCopiado(false);
    }
  }

  return (
    <span className="codigo-pill">
      {etiqueta !== undefined && <span className="codigo-etiqueta">{etiqueta}</span>}
      <code className="mono">{valor}</code>
      <button
        type="button"
        className="boton-copiar"
        aria-label={`Copiar ${valor}`}
        title={`Copiar ${valor}`}
        onClick={() => void copiar()}
      >
        {copiado ? "Copiado" : "Copiar"}
      </button>
    </span>
  );
}
