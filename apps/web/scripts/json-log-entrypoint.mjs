import { spawn } from "node:child_process";
import path from "node:path";
import process from "node:process";

const REDACTED = "[REDACTED]";
const SERVICE_NAME = process.env.SERVICE_NAME?.trim() || "web";
const SERVER_SCRIPT = path.resolve(process.cwd(), process.env.WEB_SERVER_SCRIPT?.trim() || "server.js");

const SENSITIVE_KEY_TOKENS = [
  "password",
  "passwd",
  "secret",
  "token",
  "cookie",
  "authorization",
  "api_key",
  "apikey",
  "source_code",
  "private_key",
  "credential",
];

const INLINE_PATTERNS = [
  [/(:\/\/[^:/@\s]+:)([^@\s]+)(@)/gi, `$1${REDACTED}$3`],
  [/(Bearer\s+)([^\s,;\"']+)/gi, `$1${REDACTED}`],
  [/((?:Set-)?Cookie\s*[:=]\s*)([^\r\n]+)/gi, `$1${REDACTED}`],
  [/((?:['"])?\b(?:password|passwd|secret|token|api_key|apikey|session_id|source_code)\b(?:['"])?\s*[:=]\s*)(['"]?)([^'"\s,;}{]+)\2/gi, `$1$2${REDACTED}$2`],
];

const ANSI_PATTERN = /\x1B\[[0-9;?]*[ -/]*[@-~]/g;

function isSensitiveKey(key) {
  const lowered = String(key).toLowerCase().replaceAll("-", "_");
  return SENSITIVE_KEY_TOKENS.some((token) => lowered.includes(token));
}

const ENV_SECRETS = Array.from(
  new Set(
    Object.entries(process.env)
      .filter(([key, val]) => isSensitiveKey(key) && typeof val === "string" && val.length >= 4)
      .map(([, val]) => val),
  ),
).sort((a, b) => b.length - a.length);

function redactText(text) {
  let out = String(text).replace(ANSI_PATTERN, "");
  for (const secret of ENV_SECRETS) {
    if (out.includes(secret)) {
      out = out.split(secret).join(REDACTED);
    }
  }
  for (const [pattern, replacement] of INLINE_PATTERNS) {
    out = out.replace(pattern, replacement);
  }
  return out;
}

function redactValue(value, key = null) {
  if (key !== null && isSensitiveKey(key)) {
    return REDACTED;
  }
  if (typeof value === "string") {
    return redactText(value);
  }
  if (Array.isArray(value)) {
    return value.map((item) => redactValue(item));
  }
  if (value !== null && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      out[k] = redactValue(v, k);
    }
    return out;
  }
  return value;
}

function normalizeLevel(raw, fallback) {
  const lowered = String(raw || "").trim().toLowerCase();
  if (lowered === "warn" || lowered === "warning") return "warn";
  if (lowered === "error" || lowered === "critical" || lowered === "fatal") return "error";
  if (lowered === "debug") return "debug";
  if (lowered === "info") return "info";
  return fallback;
}

function inferLevel(text, stream) {
  if (stream === "stderr") {
    return /\bwarn(?:ing)?\b/i.test(text) ? "warn" : "error";
  }
  if (/\b(?:error|fatal|exception|unhandled)\b/i.test(text)) {
    return "error";
  }
  if (/\bwarn(?:ing)?\b/i.test(text)) {
    return "warn";
  }
  return "info";
}

function emitRecord(record) {
  process.stdout.write(`${JSON.stringify(record)}\n`);
}

function emitLine(rawLine, stream) {
  const cleaned = String(rawLine).replace(/\r$/, "").replace(ANSI_PATTERN, "").trim();
  if (!cleaned) {
    return;
  }

  if (cleaned.startsWith("{") && cleaned.endsWith("}")) {
    try {
      const parsed = JSON.parse(cleaned);
      if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
        const fallbackLevel = stream === "stderr" ? "error" : "info";
        const rawTs = typeof parsed.ts === "string" && !Number.isNaN(Date.parse(parsed.ts))
          ? parsed.ts
          : new Date().toISOString();
        const redacted = redactValue(parsed);
        const rawMsg = typeof redacted.msg === "string"
          ? redacted.msg
          : typeof redacted.message === "string"
            ? redacted.message
            : JSON.stringify(redacted);
        const record = {
          ts: rawTs,
          level: normalizeLevel(redacted.level, fallbackLevel),
          service: SERVICE_NAME,
          msg: redactText(rawMsg),
        };
        for (const [k, v] of Object.entries(redacted)) {
          if (k === "ts" || k === "level" || k === "service" || k === "msg" || k === "message") {
            continue;
          }
          record[k] = v;
        }
        emitRecord(record);
        return;
      }
    } catch {
    }
  }

  emitRecord({
    ts: new Date().toISOString(),
    level: inferLevel(cleaned, stream),
    service: SERVICE_NAME,
    stream,
    msg: redactText(cleaned),
  });
}

function attachLineStream(readable, streamName) {
  let buffer = "";
  readable.setEncoding("utf8");
  readable.on("data", (chunk) => {
    buffer += chunk;
    let idx;
    while ((idx = buffer.indexOf("\n")) !== -1) {
      const line = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 1);
      emitLine(line, streamName);
    }
  });
  return () => {
    if (buffer.length > 0) {
      emitLine(buffer, streamName);
      buffer = "";
    }
  };
}

const child = spawn(process.execPath, [SERVER_SCRIPT], {
  env: {
    ...process.env,
    NO_COLOR: "1",
    FORCE_COLOR: "0",
  },
  stdio: ["ignore", "pipe", "pipe"],
});

const flushStdout = attachLineStream(child.stdout, "stdout");
const flushStderr = attachLineStream(child.stderr, "stderr");

let shuttingDown = false;
let receivedSignal = null;

function forwardSignal(sig) {
  if (shuttingDown) {
    return;
  }
  shuttingDown = true;
  receivedSignal = sig;
  emitRecord({
    ts: new Date().toISOString(),
    level: "info",
    service: SERVICE_NAME,
    msg: "shutdown signal received",
    signal: sig,
  });
  if (child.pid && child.exitCode === null && child.signalCode === null) {
    child.kill(sig);
  }
}

process.on("SIGTERM", () => forwardSignal("SIGTERM"));
process.on("SIGINT", () => forwardSignal("SIGINT"));

child.on("error", (err) => {
  emitRecord({
    ts: new Date().toISOString(),
    level: "error",
    service: SERVICE_NAME,
    msg: redactText(`failed to start web server: ${err.message}`),
  });
  process.exit(1);
});

child.on("close", (code, signal) => {
  flushStdout();
  flushStderr();
  const cleanShutdown =
    shuttingDown && (code === 0 || signal === receivedSignal || signal === "SIGTERM" || signal === "SIGINT");
  emitRecord({
    ts: new Date().toISOString(),
    level: cleanShutdown || code === 0 ? "info" : "error",
    service: SERVICE_NAME,
    msg: cleanShutdown ? "web stopped cleanly" : "web server exited",
    exit_code: code,
    signal,
  });
  if (cleanShutdown) {
    process.exit(0);
  }
  process.exit(typeof code === "number" ? code : 1);
});
