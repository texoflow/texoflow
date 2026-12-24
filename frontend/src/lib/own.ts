/**
 * Looking things up by a name that a person chose. Steps, inputs and agents may be called
 * `constructor` or `toString`; a plain `record[name]` would then find JavaScript's own property.
 */
export function own<T>(record: Readonly<Record<string, T>> | undefined, name: string): T | undefined {
  return record !== undefined && Object.hasOwn(record, name) ? record[name] : undefined;
}
