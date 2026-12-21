import type { Json } from "./types";

export function plural(count: number, word: string): string {
  return `${String(count)} ${word}${count === 1 ? "" : "s"}`;
}

export function dollars(value: number): string {
  return value === 0 ? "$0" : value < 0.0001 ? "under $0.0001" : `$${value.toFixed(4)}`;
}

/** A limit as somebody would write it: $0.25, not $0.2500. */
export function price(value: number): string {
  return `$${value < 0.01 ? String(value) : value.toFixed(2)}`;
}

export function seconds(value: number): string {
  if (value > 0 && value < 0.05) {
    return "<0.1 s";
  }
  return value < 60 ? `${value.toFixed(1)} s` : `${String(Math.round(value / 60))} min`;
}

/** The value when it is plain text, also inside `{text: "..."}` (a step without set fields). */
export function textOf(value: Json): string | null {
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "object" && value !== null && !Array.isArray(value)) {
    const { text, ...others } = value;
    return typeof text === "string" && Object.keys(others).length === 0 ? text : null;
  }
  return null;
}

/** A value for people: text as it is, everything else as indented JSON with every name. */
export function shown(value: Json): string {
  return textOf(value) ?? JSON.stringify(value, null, 2);
}

/** Invisible and direction-changing characters as codes, so text cannot pose as something else. */
export function visible(written: string): string {
  return written.replace(
    /[^\P{C}\n\t]|\u034f|\u17b4|\u17b5|[\u115f\u1160\u2028\u2029\u2800\u3164\uffa0]/gu,
    (character) =>
      `[U+${(character.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}]`,
  );
}
