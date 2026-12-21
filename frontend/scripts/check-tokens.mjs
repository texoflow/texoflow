// Design rules that a linter for code cannot see. Usage: node scripts/check-tokens.mjs [folder]
// Outside theme/: no raw colours, font sizes, weights or radii. Everywhere: no banned effects,
// and nothing loaded from another site.
import { readdirSync, readFileSync } from "node:fs";
import { join, relative, sep } from "node:path";

const root = process.argv[2] ?? "src";

const outsideTheme = [
  [/#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b(?![\w-])/i, "raw hex colour"],
  [/\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(/i, "raw colour"],
  [/(?:^|[;{\s])(?:color|background|background-color|border-color|fill|stroke):\s*(?:white|black|red|green|blue|gr[ae]y|orange|yellow|purple)\b/i, "named colour"],
  [/font-size:(?!\s*(?:var\(|inherit))/, "raw font size"],
  [/font-weight:(?!\s*(?:var\(|inherit))/, "raw font weight"],
  [/border(?:-[a-z]+)*-radius:(?!\s*(?:var\(|calc\(var\(|0;|inherit))/, "raw radius"],
  [/transition(?:-duration)?:[^;]*\b\d+m?s\b/, "raw duration"],
];
const everywhere = [
  [/gradient\(/i, "gradient"],
  [/backdrop-filter|filter:\s*blur/i, "blur effect"],
  [/text-transform:\s*uppercase/i, "all-caps text"],
  [/(?:url\(|@import|src=|href=)\s*["']?(?:https?:)?\/\//i, "address on another site"],
  [/\p{Extended_Pictographic}/u, "emoji"],
];

const problems = [];
for (const entry of readdirSync(root, { recursive: true, withFileTypes: true })) {
  if (!entry.isFile() || !/\.(?:css|tsx?|svg|html)$/.test(entry.name)) continue;
  const path = join(entry.parentPath, entry.name);
  const inTheme = relative(root, path).split(sep)[0] === "theme";
  const rules = inTheme ? everywhere : [...outsideTheme, ...everywhere];
  readFileSync(path, "utf8")
    .split("\n")
    .forEach((line, index) => {
      for (const [pattern, what] of rules) {
        if (pattern.test(line)) {
          problems.push(`${path}:${index + 1}: ${what}: ${line.trim()}`);
        }
      }
    });
}

if (problems.length > 0) {
  console.error(problems.join("\n"));
  console.error("Use a token from src/theme/tokens.css instead.");
  process.exit(1);
}
