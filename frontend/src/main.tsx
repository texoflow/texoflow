import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";

const root = document.getElementById("root");
if (root === null) {
  throw new Error("Texo Flow Studio could not start: the #root element is missing from index.html.");
}
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
