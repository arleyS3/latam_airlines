import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Las pruebas nunca tocan la red ni archivos: cada una instala su doble de
// `fetch` y los timers falsos que necesite. Aquí solo se desmonta el DOM.
afterEach(() => {
  cleanup();
});
