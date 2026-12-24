/**
 * Text in a form that means nothing yet, like half a JSON list. It stays in its control and never
 * reaches the file, so the page has to know about it: nothing may say "saved" while it is there.
 */

import { createContext, useCallback, useContext, useEffect, useId, useState } from "react";

type Report = (field: string, unfinished: boolean) => void;

/** Where the controls of a form report. Each form, and the page round it, provides its own. */
export const Unfinished = createContext<Report>(() => undefined);

/** For a control: says whether what is written in it cannot be used yet. */
export function useReport(unfinished: boolean): void {
  const report = useContext(Unfinished);
  const field = useId();
  useEffect(() => {
    report(field, unfinished);
    return () => {
      report(field, false);
    };
  }, [report, field, unfinished]);
}

/** For a form: how many of its controls hold such text, and what they report to. */
export function useUnfinished(): [number, Report] {
  const [fields, setFields] = useState<ReadonlySet<string>>(new Set());
  const report = useCallback((field: string, unfinished: boolean) => {
    setFields((before) => {
      if (before.has(field) === unfinished) {
        return before;
      }
      const next = new Set(before);
      if (unfinished) {
        next.add(field);
      } else {
        next.delete(field);
      }
      return next;
    });
  }, []);
  return [fields.size, report];
}

/** Take the person to the first control that needs attention. */
export function showUnfinished(inside: ParentNode | null): void {
  inside?.querySelector<HTMLElement>("[aria-invalid=true]")?.focus();
}
