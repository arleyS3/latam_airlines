import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Frontend de prueba (AGENT.md §9): Vite + React + TypeScript estricto, sin
// biblioteca de componentes ni Tailwind. Vitest corre en jsdom y nunca toca la
// red: cada prueba sustituye `fetch` por un doble.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Proxy de desarrollo (AGENT.md §8, CORS): la API solo concede CORS a
    // orígenes `https` y descarta cualquier otro valor, `*` incluido, así que
    // `http://localhost:5173` quedaría bloqueado. El navegador pide `/api/v1/…`
    // a su propio origen y Vite reenvía a la API local: nunca hay petición
    // cruzada. No lo sustituyas por un comodín ni por una URL absoluta.
    proxy: {
      "/api/v1": {
        target: "https://api-production-045e7e10.up.railway.app",
        changeOrigin: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/pruebas/configuracion.ts"],
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
    restoreMocks: true,
    unstubGlobals: true,
    unstubEnvs: true,
  },
});
