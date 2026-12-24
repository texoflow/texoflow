/** Starts the page: the styles that everything shares, then the app. */

import "./theme/fonts.css";
import "./theme/tokens.css";
import "./ui/base.css";
import "./ui/ui.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";

const root = document.getElementById("root");
if (root === null) {
  throw new Error(
    "Texo Flow Studio could not start: the #root element is missing from index.html.",
  );
}
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
