export function parseAmount(input: unknown): number {
  if (typeof input !== "object" || input === null || !("value" in input)) {
    throw new Error("Expected an object with a numeric value field");
  }
  const parsed = Number((input as { value: unknown }).value);
  if (Number.isNaN(parsed)) {
    throw new Error("Amount must be a valid number");
  }
  return parsed;
}
