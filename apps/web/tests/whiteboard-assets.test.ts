import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readdir, readFile } from "node:fs/promises";
import test from "node:test";

test("all packaged Excalidraw fonts and algorithm stencils are available offline", async () => {
  execFileSync(process.execPath, ["scripts/copy-excalidraw-assets.mjs"]);
  const source = "node_modules/@excalidraw/excalidraw/dist/prod/fonts";
  const target = "public/excalidraw";
  const fonts = (await readdir(source, { recursive: true })).filter((name) =>
    name.endsWith(".woff2"),
  );
  assert.ok(fonts.length > 0);
  for (const font of fonts) {
    assert.deepEqual(
      await readFile(`${target}/fonts/${font}`),
      await readFile(`${source}/${font}`),
    );
  }
  const library = JSON.parse(await readFile(`${target}/algorithm-stencils.excalidrawlib`, "utf8"));
  assert.deepEqual(
    library.libraryItems.map((item: { name: string }) => item.name),
    ["1D array", "2D DP table", "Binary tree / graph nodes", "Linked list", "Stack", "Queue"],
  );
  assert.ok(
    library.libraryItems.every((item: { elements: unknown[] }) => item.elements.length >= 3),
  );
});
