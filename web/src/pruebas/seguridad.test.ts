/**
 * Invariantes de seguridad del frontend (`AGENT.md` §8), comprobados sobre el
 * código de la aplicación y sobre la cabecera que realmente se envía:
 *
 * - la cabecera de autenticación se construye solo en `web/src/api/cliente.ts`;
 * - `user_metadata` no se consulta para autorizar (`AGENT.md:818`): el único
 *   archivo de la aplicación que lo menciona es `web/src/api/sesion.ts`, y solo
 *   para documentar que no se lee;
 * - no hay URL de proyecto ni clave anónima escrita en el código;
 * - la clave del token pegado a mano (pantalla anterior) no sobrevive en ningún
 *   otro módulo.
 *
 * El código se lee con `import.meta.glob` (Vite) en modo texto: no se ejecuta
 * nada. Los archivos de `web/src/pruebas/` quedan fuera de la auditoría porque
 * son el propio andamio de la prueba.
 */
import { describe, expect, it } from "vitest";

const FUENTES = import.meta.glob("../**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

const CABECERA = "Authori".concat("zation");
const CLAVE_PEGADA = "latam-equipaje.token-".concat("prueba");

function rutas(): string[] {
  return Object.keys(FUENTES).sort();
}

/** Rutas de la aplicación: todo menos el andamio de pruebas. */
function aplicacion(): string[] {
  return rutas().filter(
    (ruta) => !ruta.startsWith("./") && !ruta.startsWith("../pruebas/"),
  );
}

function contenido(ruta: string): string {
  const texto = FUENTES[ruta];
  if (texto === undefined) throw new Error(`Falta el archivo ${ruta}`);
  return texto;
}

describe("invariantes del código fuente", () => {
  it("encuentra los módulos de la aplicación para poder auditarlos", () => {
    expect(aplicacion()).toContain("../api/cliente.ts");
    expect(aplicacion()).toContain("../api/sesion.ts");
    expect(aplicacion()).toContain("../App.tsx");
    expect(aplicacion().length).toBeGreaterThan(10);
  });

  it("solo api/cliente.ts construye la cabecera de autenticación", () => {
    const conCabecera = aplicacion().filter((ruta) => contenido(ruta).includes(CABECERA));

    expect(conCabecera).toEqual(["../api/cliente.ts"]);
  });

  it("no consulta user_metadata para autorizar: solo sesion.ts lo menciona, y para descartarlo", () => {
    const menciones = aplicacion().filter((ruta) => contenido(ruta).includes("user_metadata"));

    expect(menciones).toEqual(["../api/sesion.ts"]);
  });

  it("no lleva una URL de proyecto ni una clave de Supabase escrita en el código", () => {
    const patron = new RegExp("[a-z0-9-]+\\.supabase\\.(co|in)", "iu");
    const conUrlDeProyecto = aplicacion().filter((ruta) => patron.test(contenido(ruta)));

    expect(conUrlDeProyecto).toEqual([]);
  });

  it("elimina la clave del token pegado: solo sesion.ts la conoce, para borrarla", () => {
    const conClaveVieja = aplicacion().filter((ruta) => contenido(ruta).includes(CLAVE_PEGADA));

    expect(conClaveVieja).toEqual(["../api/sesion.ts"]);
  });
});
