#!/usr/bin/env node

import { readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";

function arg(name) {
  const at = process.argv.indexOf(`--${name}`);
  if (at < 0 || !process.argv[at + 1]) {
    console.error(`missing --${name}`);
    process.exit(2);
  }
  return process.argv[at + 1];
}

const pkgDir = resolve(arg("pkg"));
const listPath = resolve(arg("list"));
const outPath = resolve(arg("out"));

const pkg = JSON.parse(readFileSync(join(pkgDir, "package.json"), "utf8"));

function readIcon(name) {
  let svg;
  try {
    svg = readFileSync(join(pkgDir, "icons", `${name}.svg`), "utf8");
  } catch {
    return null;
  }
  const out = [];
  for (const match of svg.matchAll(/<(path|circle|rect|line|polyline|polygon|ellipse)\s+([^>]*?)\s*\/>/gs)) {
    const attrs = {};
    for (const a of match[2].matchAll(/([\w-]+)="([^"]*)"/g)) attrs[a[1]] = a[2];
    out.push([match[1], attrs]);
  }
  return out.length ? out : null;
}
const names = [...new Set(JSON.parse(readFileSync(listPath, "utf8")).icons)].sort();

const camel = (key) => key.replace(/-([a-z])/g, (_, c) => c.toUpperCase());

const nodes = Object.fromEntries(names.map((n) => [n, readIcon(n)]));
const missing = names.filter((n) => !nodes[n]);
if (missing.length) {
  console.error(`not in lucide-static@${pkg.version}: ${missing.join(", ")}`);
  process.exit(1);
}

const body = names
  .map((name) => {
    const children = nodes[name].map(([tag, attrs]) => {
      const clean = Object.fromEntries(Object.entries(attrs).map(([k, v]) => [camel(k), String(v)]));
      return `[${JSON.stringify(tag)}, ${JSON.stringify(clean)}]`;
    });
    return `  ${JSON.stringify(name)}: [${children.join(", ")}],`;
  })
  .join("\n");

writeFileSync(
  outPath,
  `/*!
 * Generated from lucide-static@${pkg.version} (ISC) by tools/web/gen_lucide_icons.mjs from the names in lib/lucideIcons.json.
 * Do not edit by hand. Each icon is the list of its SVG child elements on a 24 x 24 grid.
 */
export type LucideNode = readonly [tag: string, attrs: Readonly<Record<string, string>>];

export const LUCIDE_ICON_NODES: Readonly<Record<string, readonly LucideNode[]>> = {
${body}
};
`,
);
console.log(`${outPath}: ${names.length} icons from lucide-static@${pkg.version}`);
