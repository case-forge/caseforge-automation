
export const ROOT_PX = 18;

const SIZE_PROPERTY = /^(?:(?:min|max)-)?(?:height|width)$|^(?:row-|column-)?gap$|^padding(?:-[a-z]+)*$|^margin(?:-[a-z]+)*$/;

const TOLERANCE_PX = 0.05;

export function fractionalSizes(css: string): string[] {
  const found: string[] = [];
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");

  for (const rule of plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = rule[1].trim().replace(/\s+/g, " ");
    for (const declaration of rule[2].split(";")) {
      const colon = declaration.indexOf(":");
      if (colon < 0) continue;
      const property = declaration.slice(0, colon).trim().toLowerCase();
      const value = declaration.slice(colon + 1).trim();
      if (property.startsWith("--") || !SIZE_PROPERTY.test(property)) continue;
      const fractional = [...value.matchAll(/(-?\d*\.?\d+)rem/g)].some((m) => {
        const px = Number(m[1]) * ROOT_PX;
        return Math.abs(px - Math.round(px)) > TOLERANCE_PX;
      });
      if (fractional) found.push(`${selector} | ${property}: ${value.replace(/\s+/g, " ")}`);
    }
  }
  return found.sort();
}

export function newerThan(current: string[], baseline: string[]): string[] {
  const left = new Map<string, number>();
  for (const entry of baseline) left.set(entry, (left.get(entry) ?? 0) + 1);
  const extra: string[] = [];
  for (const entry of current) {
    const n = left.get(entry) ?? 0;
    if (n > 0) left.set(entry, n - 1);
    else extra.push(entry);
  }
  return extra;
}
