import { cpSync, existsSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.resolve(scriptDir, "..");
const sourceDir = path.join(webRoot, "node_modules", "monaco-editor", "min", "vs");
const targetDir = path.join(webRoot, "public", "monaco", "vs");

if (!existsSync(sourceDir)) {
  console.error(`Monaco assets not found at ${sourceDir}. Run npm install first.`);
  process.exit(1);
}

rmSync(targetDir, { recursive: true, force: true });
mkdirSync(path.dirname(targetDir), { recursive: true });
cpSync(sourceDir, targetDir, { recursive: true });
