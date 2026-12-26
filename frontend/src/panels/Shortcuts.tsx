/** The list of keyboard shortcuts (Ctrl+/). */

import { X } from "lucide-react";
import { type Ref } from "react";

import { ICON, IconButton } from "../ui";

const GROUPS: { title: string; keys: [string[], string][] }[] = [
  {
    title: "Everywhere",
    keys: [
      [["Ctrl", "S"], "Save the workflow"],
      [["Ctrl", "/"], "Show this list"],
      [["Tab"], "Go to the next control"],
    ],
  },
  {
    title: "Canvas",
    keys: [
      [["Tab"], "Go to the next thread or step"],
      [["Left"], "Go to the step before"],
      [["Right"], "Go to the step after"],
      [["Up"], "Go to the step above, between steps that run side by side"],
      [["Down"], "Go to the step below, between steps that run side by side"],
      [["Enter"], "Open the step's settings"],
      [["Escape"], "Go back from the settings to the step"],
      [["Shift", "Arrow"], "Move the step"],
      [["Delete"], "Remove the step or thread"],
    ],
  },
  {
    title: "Outline",
    keys: [
      [["Up"], "Go to the step above"],
      [["Down"], "Go to the step below"],
      [["Home"], "Go to the first step"],
      [["End"], "Go to the last step"],
      [["Enter"], "Open or close the step's settings"],
    ],
  },
];

/** The keyboard shortcuts. A native dialog: it keeps the focus, and Escape closes it. */
export function Shortcuts({ ref }: { ref: Ref<HTMLDialogElement> }) {
  return (
    <dialog className="modal shortcuts" aria-labelledby="shortcuts-title" ref={ref}>
      <div className="panel-head">
        <h2 id="shortcuts-title">Keyboard shortcuts</h2>
        <form method="dialog">
          <IconButton label="Close" type="submit">
            <X size={ICON} aria-hidden />
          </IconButton>
        </form>
      </div>
      <div className="shortcuts-body">
        {GROUPS.map(({ title, keys }) => (
          <section key={title}>
            <h3>{title}</h3>
            <dl>
              {keys.map(([combo, does]) => (
                <div key={does}>
                  <dt>
                    {combo.map((key) => (
                      <kbd key={key}>{key}</kbd>
                    ))}
                  </dt>
                  <dd>{does}</dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
        <p className="muted">
          The outline shows the same workflow as a list. Everything except a step&apos;s place on
          the canvas can be changed there too.
        </p>
      </div>
    </dialog>
  );
}
