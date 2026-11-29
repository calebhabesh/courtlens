/**
 * A measure's hover or definition text with "Lower is better." added when the smaller number is the
 * better result (points allowed, turnovers, fouls, opponent shooting). Text that already says so is
 * left as it is.
 */
export function withDirection(text: string, lowerBetter: boolean): string {
  if (!lowerBetter || /lower is better/i.test(text)) return text;
  const trimmed = text.trim();
  return `${/[.!?]$/.test(trimmed) ? trimmed : `${trimmed.replace(/[;:,]$/, "")}.`} Lower is better.`;
}
