import fs from "node:fs";
import { defineConfig } from "@playwright/test";

function ensureShortChromeTmpDir(): void {
  const current = process.env.TMPDIR?.trim();
  if (current && current.length > 50 && fs.existsSync("/tmp")) {
    process.env.TMPDIR = "/tmp";
    process.env.TEMP = "/tmp";
    process.env.TMP = "/tmp";
  }
}

ensureShortChromeTmpDir();

function resolveChromiumExecutable(): string | undefined {
  const explicit = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH?.trim();
  if (explicit) {
    return explicit;
  }
  for (const candidate of ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"]) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return undefined;
}

const executablePath = resolveChromiumExecutable();

export default defineConfig({
  testDir: ".",
  testMatch: "**/*.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 30_000,
  expect: {
    timeout: 10_000,
  },
  reporter: [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL || "http://127.0.0.1:80",
    headless: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    launchOptions: executablePath
      ? {
          executablePath,
          args: ["--no-sandbox", "--disable-dev-shm-usage"],
        }
      : {
          args: ["--no-sandbox", "--disable-dev-shm-usage"],
        },
  },
});
