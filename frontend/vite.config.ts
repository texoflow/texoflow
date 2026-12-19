import { defineConfig } from "vite";

// The built Studio ships inside the Python wheel; users never need Node.js.
export default defineConfig({
  base: "./",
  build: {
    outDir: "../src/texoflow/studio/static",
    emptyOutDir: true,
    assetsInlineLimit: 0, // keep fonts and icons as files so the CSP stays `default-src 'self'`
    sourcemap: false,
  },
});
