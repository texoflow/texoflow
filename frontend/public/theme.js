// Runs before the first paint, so a saved theme never flashes. Kept in step with lib/theme.ts.
(() => {
  try {
    const saved = localStorage.getItem("texo-theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
    }
  } catch {
    // Storage is blocked: follow the system.
  }
})();
