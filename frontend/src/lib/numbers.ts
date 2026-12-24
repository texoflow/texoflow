/**
 * Whole numbers a browser cannot hold: above 2**53 it rounds them without a word, so an order
 * number would be sent, or written to a file, as a different one.
 */

export const TOO_LARGE = `This whole number is too large to keep exact. The largest is ${Number.MAX_SAFE_INTEGER.toLocaleString("en")}.`;

/** Whether a number, or JSON, as written holds a whole number that would be rounded. */
export function wouldRound(written: string): boolean {
  const outsideText = written.replace(/"(?:\\.|[^"\\])*"/g, '""');
  const numbers = outsideText.match(/\d+(?:\.\d+)?(?:e[+-]?\d+)?/gi) ?? [];
  return numbers.some((n) => {
    const value = Number(n);
    return /e/i.test(n)
      ? !Number.isFinite(value)
      : Number.isInteger(value) && !Number.isSafeInteger(value);
  });
}
