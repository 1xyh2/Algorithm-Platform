import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const PROBE_TIMEOUT_MS = 2000;

function resolveApiInternalUrl(): string {
  const raw = process.env.API_INTERNAL_URL?.trim();
  return (raw && raw.length > 0 ? raw : "http://api:8000").replace(/\/+$/, "");
}

function classifyFetchError(err: unknown): string {
  if (err instanceof Error && (err.name === "TimeoutError" || err.name === "AbortError")) {
    return "upstream_timeout";
  }
  return "upstream_unreachable";
}

export async function GET() {
  const startedAt = Date.now();
  const readyzUrl = `${resolveApiInternalUrl()}/readyz`;

  try {
    const response = await fetch(readyzUrl, {
      method: "GET",
      cache: "no-store",
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    });
    const latencyMs = Date.now() - startedAt;
    await response.body?.cancel().catch(() => undefined);

    if (response.status === 200) {
      return NextResponse.json(
        {
          status: "ok",
          service: "web",
          dependencies: {
            api: {
              status: "ok",
              latency_ms: latencyMs,
            },
          },
        },
        { status: 200 },
      );
    }

    return NextResponse.json(
      {
        status: "not_ready",
        service: "web",
        dependencies: {
          api: {
            status: "error",
            latency_ms: latencyMs,
            error: `upstream_http_${response.status}`,
          },
        },
      },
      { status: 503 },
    );
  } catch (err: unknown) {
    const latencyMs = Date.now() - startedAt;
    return NextResponse.json(
      {
        status: "not_ready",
        service: "web",
        dependencies: {
          api: {
            status: "error",
            latency_ms: latencyMs,
            error: classifyFetchError(err),
          },
        },
      },
      { status: 503 },
    );
  }
}
