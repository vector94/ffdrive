// Writes ui_build/source-hash.txt, a fingerprint of the page's sources and the API schema its types come from, after
// each build. The Python tests compute the
// same hash (tests/test_ui_build.py) and fail when the committed build is older than ui/.
// Each file adds its POSIX path, a NUL, its bytes (CRLF read as LF, so a Windows checkout agrees) and a NUL, in path
// order. Hidden files, such as .DS_Store, are not sources.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

const ui = fileURLToPath(new URL("..", import.meta.url));
const root = join(ui, "..");
const TOP = ["index.html", "package.json", "package-lock.json", "vite.config.ts", "tsconfig.json", "openapi.json"];

function files(dir) {
  return readdirSync(dir, { withFileTypes: true })
    .filter((entry) => !entry.name.startsWith("."))
    .flatMap((entry) => {
      const path = join(dir, entry.name);
      return entry.isDirectory() ? files(path) : entry.isFile() ? [path] : [];
    });
}

const names = [...TOP.map((name) => join(ui, name)), ...files(join(ui, "src"))]
  .map((path) => relative(root, path).split(sep).join("/"))
  .sort();
const hash = createHash("sha256");
for (const name of names) {
  const bytes = Buffer.from(readFileSync(join(root, name)).toString("latin1").replaceAll("\r\n", "\n"), "latin1");
  hash.update(name, "utf8").update("\0").update(bytes).update("\0");
}
writeFileSync(join(root, "src", "slimstore", "web", "ui_build", "source-hash.txt"), `${hash.digest("hex")}\n`);
