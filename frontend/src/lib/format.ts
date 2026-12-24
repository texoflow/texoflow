/** Values as words: amounts, times, and text with nothing hidden in it. */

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

/**
 * Invisible and direction-changing characters as codes, so text cannot pose as something else.
 * The one kept is the ordinary "show this symbol as an emoji" mark. The terminal does the same in
 * `src/texoflow/security/hidden.py`: keep the two alike.
 */
export function visible(written: string): string {
  return written
    .replaceAll("\r\n", "\n")
    .replace(
      /[^\P{C}\n\t]|\p{Default_Ignorable_Code_Point}|[\u2028\u2029\u2800]/gu,
      (character, at: number, all: string) =>
        character === "\ufe0f" && /[\p{So}\p{Sm}]$/u.test(all.slice(Math.max(0, at - 2), at))
          ? character
          : `[U+${(character.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}]`,
    );
}

/** `visible`, with long empty stretches named: they would push text out of sight. */
export function exact(written: string): string {
  return visible(written)
    .replace(
      /\n(?:[^\S\n]*\n){5,}/g,
      (gap) => `\n[${String(gap.split("\n").length - 2)} empty lines]\n`,
    )
    .replace(/[^\S\n]{40,}/g, (gap) => ` [${String(gap.length)} spaces] `);
}
