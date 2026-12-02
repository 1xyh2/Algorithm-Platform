package obs_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
)

func TestLogger_RedactsSecretsAndSourceCode(t *testing.T) {
	var buf bytes.Buffer
	redisSecret := "super-secret-redis-pass-123"
	sandboxSecret := "super-secret-sandbox-token-456"
	redactor := obs.NewRedactor(redisSecret, sandboxSecret)

	logger := obs.NewLogger(&buf, obs.ParseLogLevel("info"), redactor)
	logger.Error("failed with "+redisSecret,
		"job_id", "j-1",
		"caller_id", "c-1",
		"job_type", "custom_run",
		"language", "cpp17",
		"verdict", "SE",
		"latency_ms", int64(42),
		"source_code", "int main() { return 0; }",
		"error", errors.New("auth failed for "+sandboxSecret),
	)

	line := strings.TrimSpace(buf.String())
	if strings.Contains(line, "\n") {
		t.Fatalf("expected single-line JSON log, got: %q", line)
	}
	if strings.Contains(line, redisSecret) || strings.Contains(line, sandboxSecret) {
		t.Fatalf("secret leaked in log output: %s", line)
	}
	if strings.Contains(line, "int main()") {
		t.Fatalf("source_code leaked in log output: %s", line)
	}

	var parsed map[string]any
	if err := json.Unmarshal([]byte(line), &parsed); err != nil {
		t.Fatalf("log line is not valid JSON: %v", err)
	}
	for _, field := range []string{"ts", "level", "service", "job_id", "caller_id", "job_type", "language", "verdict", "latency_ms", "msg"} {
		if _, ok := parsed[field]; !ok {
			t.Fatalf("missing required log field %q in %v", field, parsed)
		}
	}
	if parsed["service"] != obs.ServiceName {
		t.Fatalf("service = %v, want %s", parsed["service"], obs.ServiceName)
	}
}

func TestOpsServer_HealthzAndReadyz(t *testing.T) {
	secret := "top-secret-password"
	redactor := obs.NewRedactor(secret)

	var redisErr, sandboxErr error
	hb := time.Now()

	srv := obs.NewServer(":0", obs.ReadinessDeps{
		RedisPing:       func(context.Context) error { return redisErr },
		SandboxPing:     func(context.Context) error { return sandboxErr },
		LastHeartbeat:   func() time.Time { return hb },
		HeartbeatMaxAge: 5 * time.Second,
		Redactor:        redactor,
	})

	// /healthz always returns 200.
	rec := httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("/healthz status = %d, want 200", rec.Code)
	}

	// /readyz returns 200 when all dependencies are healthy.
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("/readyz healthy status = %d, want 200 (body=%s)", rec.Code, rec.Body.String())
	}

	// /readyz returns 503 and redacts secret if Redis ping fails.
	redisErr = errors.New("WRONGPASS " + secret)
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz redis failure status = %d, want 503", rec.Code)
	}
	if strings.Contains(rec.Body.String(), secret) {
		t.Fatalf("/readyz leaked secret: %s", rec.Body.String())
	}
	redisErr = nil

	// /readyz returns 503 if sandbox ping fails.
	sandboxErr = errors.New("connection refused")
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz sandbox failure status = %d, want 503", rec.Code)
	}
	sandboxErr = nil

	// /readyz returns 503 if consumer heartbeat is stale.
	hb = time.Now().Add(-10 * time.Second)
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz stale heartbeat status = %d, want 503", rec.Code)
	}
}
