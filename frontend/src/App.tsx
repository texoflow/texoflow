/** Which page the address asks for: the editor, or the style guide. */

import { BASE } from "./lib/api";
import { Editor } from "./routes/Editor";
import { Styleguide } from "./routes/Styleguide";
import { PageBoundary } from "./ui/Boundary";

export function App() {
  return (
    <PageBoundary>
      {window.location.pathname === `${BASE}/styleguide` ? <Styleguide /> : <Editor />}
    </PageBoundary>
  );
}
