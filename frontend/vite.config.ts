import { defineConfig } from "vite";

// The built Studio ships inside the Python wheel; users never need Node.js.
export default defineConfig({
  base: "./",
  build: {
    outDir: "../src/texoflow/studio/static",
    emptyOutDir: true,
    assetsInlineLimit: 0, // keep fonts and icons as files so the CSP stays `default-src 'self'`
    // The first versions with light-dark(), which tokens.css relies on.
    target: ["chrome123", "firefox120", "safari17.5"],
    license: { fileName: "licenses/third-party.md" },
    sourcemap: false,
    chunkSizeWarningLimit: 800, // served from this computer, never over a network
  },
});
