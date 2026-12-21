import { BASE } from "./lib/api";
import { Editor } from "./routes/Editor";
import { Styleguide } from "./routes/Styleguide";

export function App() {
  return window.location.pathname === `${BASE}/styleguide` ? <Styleguide /> : <Editor />;
}
