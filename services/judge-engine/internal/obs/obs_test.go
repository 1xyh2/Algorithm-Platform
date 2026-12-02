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
	sourceCanary := "SECRET_USER_SOURCE_CANARY_987654"
	redactor := obs.NewRedactor(redisSecret, sandboxSecret)

	logger := obs.NewLogger(&buf, obs.ParseLogLevel("info"), redactor)
	logger.Error("failed with "+redisSecret,
		"job_id", "j-1",
		"caller_id", "c-1",
		"job_type", "custom_run",
		"language", "cpp17",
		"verdict", "SE",
		"latency_ms", int64(42),
		"source_code", "int main() { /* "+sourceCanary+" */ return 0; }",
		"Source_Code", sourceCanary,
		"raw_bytes", []byte("token="+sandboxSecret),
		"error", errors.New("auth failed for "+sandboxSecret),
	)

	line := strings.TrimSpace(buf.String())
	if strings.Contains(line, "\n") {
		t.Fatalf("expected single-line JSON log, got: %q", line)
	}
	if strings.Contains(line, redisSecret) || strings.Contains(line, sandboxSecret) {
		t.Fatalf("secret leaked in log output: %s", line)
	}
	if strings.Contains(line, sourceCanary) || strings.Contains(line, "int main()") {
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
	if _, ok := parsed["time"]; ok {
		t.Fatalf("unexpected default slog 'time' key; expected 'ts' only: %v", parsed)
	}
	tsStr, ok := parsed["ts"].(string)
	if !ok {
		t.Fatalf("ts must be a string, got %T", parsed["ts"])
	}
	if _, err := time.Parse(time.RFC3339Nano, tsStr); err != nil {
		t.Fatalf("ts %q is not RFC3339Nano: %v", tsStr, err)
	}
	if parsed["level"] != "error" {
		t.Fatalf("level = %v, want lowercase \"error\"", parsed["level"])
	}
	if parsed["service"] != obs.ServiceName {
		t.Fatalf("service = %v, want %s", parsed["service"], obs.ServiceName)
	}
}

func TestOpsServer_HealthzAndReadyz(t *testing.T) {
	redisSecret := "top-secret-redis-password"
	sandboxSecret := "top-secret-sandbox-token"
	redactor := obs.NewRedactor(redisSecret, sandboxSecret)

	var redisErr, sandboxErr error
	hb := time.Now()
	recHB := time.Now()

	srv := obs.NewServer(":0", obs.ReadinessDeps{
		RedisPing:               func(context.Context) error { return redisErr },
		SandboxPing:             func(context.Context) error { return sandboxErr },
		LastHeartbeat:           func() time.Time { return hb },
		HeartbeatMaxAge:         5 * time.Second,
		LastRecoveryHeartbeat:   func() time.Time { return recHB },
		RecoveryHeartbeatMaxAge: 10 * time.Second,
		Redactor:                redactor,
	})

	decodeReady := func(t *testing.T, rec *httptest.ResponseRecorder) obs.ReadyResponse {
		t.Helper()
		var out obs.ReadyResponse
		if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
			t.Fatalf("decode /readyz body %q: %v", rec.Body.String(), err)
		}
		return out
	}

	// /healthz always returns 200.
	rec := httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("/healthz status = %d, want 200", rec.Code)
	}

	// /readyz returns 200 with structured latency_ms and heartbeat age diagnostics when healthy.
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("/readyz healthy status = %d, want 200 (body=%s)", rec.Code, rec.Body.String())
	}
	rz := decodeReady(t, rec)
	if rz.Status != "ready" {
		t.Fatalf("status = %q, want ready", rz.Status)
	}
	if dep := rz.Dependencies["redis_mq"]; dep.Status != "ok" || dep.LatencyMS == nil || *dep.LatencyMS < 0 {
		t.Fatalf("redis_mq dep unexpected: %+v", dep)
	}
	if dep := rz.Dependencies["judge_sandbox"]; dep.Status != "ok" || dep.LatencyMS == nil || *dep.LatencyMS < 0 {
		t.Fatalf("judge_sandbox dep unexpected: %+v", dep)
	}
	if dep := rz.Dependencies["consumer"]; dep.Status != "ok" ||
		dep.AgeMS == nil || dep.MaxAgeMS == nil || *dep.MaxAgeMS != 5000 ||
		dep.RecoveryAgeMS == nil || dep.RecoveryMaxAgeMS == nil || *dep.RecoveryMaxAgeMS != 10000 {
		t.Fatalf("consumer dep unexpected: %+v", dep)
	}

	// /readyz returns 503 and redacts secret if Redis ping fails.
	redisErr = errors.New("WRONGPASS " + redisSecret)
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz redis failure status = %d, want 503", rec.Code)
	}
	if strings.Contains(rec.Body.String(), redisSecret) {
		t.Fatalf("/readyz leaked redis secret: %s", rec.Body.String())
	}
	rz = decodeReady(t, rec)
	if rz.Status != "not_ready" || rz.Dependencies["redis_mq"].Status != "error" || rz.Dependencies["redis_mq"].LatencyMS == nil {
		t.Fatalf("unexpected redis failure response: %+v", rz)
	}
	redisErr = nil

	// /readyz returns 503 and redacts token if sandbox ping fails.
	sandboxErr = errors.New("Unauthenticated Bearer " + sandboxSecret)
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz sandbox failure status = %d, want 503", rec.Code)
	}
	if strings.Contains(rec.Body.String(), sandboxSecret) {
		t.Fatalf("/readyz leaked sandbox secret: %s", rec.Body.String())
	}
	rz = decodeReady(t, rec)
	if rz.Status != "not_ready" || rz.Dependencies["judge_sandbox"].Status != "error" || rz.Dependencies["judge_sandbox"].LatencyMS == nil {
		t.Fatalf("unexpected sandbox failure response: %+v", rz)
	}
	sandboxErr = nil

	// /readyz returns 503 if consumer heartbeat has not started.
	hb = time.Time{}
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz zero heartbeat status = %d, want 503", rec.Code)
	}
	rz = decodeReady(t, rec)
	if rz.Dependencies["consumer"].Status != "error" || !strings.Contains(rz.Dependencies["consumer"].Error, "not started") {
		t.Fatalf("unexpected zero heartbeat response: %+v", rz.Dependencies["consumer"])
	}

	// /readyz returns 503 if consumer heartbeat is stale.
	hb = time.Now().Add(-10 * time.Second)
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz stale heartbeat status = %d, want 503", rec.Code)
	}
	rz = decodeReady(t, rec)
	if dep := rz.Dependencies["consumer"]; dep.Status != "error" || dep.AgeMS == nil || *dep.AgeMS < 9000 || !strings.Contains(dep.Error, "stale") {
		t.Fatalf("unexpected stale consumer heartbeat response: %+v", dep)
	}
	hb = time.Now()

	// /readyz returns 503 if recovery loop heartbeat has not started.
	recHB = time.Time{}
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz zero recovery heartbeat status = %d, want 503", rec.Code)
	}
	rz = decodeReady(t, rec)
	if dep := rz.Dependencies["consumer"]; dep.Status != "error" || !strings.Contains(dep.Error, "recovery loop has not started") {
		t.Fatalf("unexpected zero recovery heartbeat response: %+v", dep)
	}

	// /readyz returns 503 if recovery loop heartbeat is stale.
	recHB = time.Now().Add(-15 * time.Second)
	rec = httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/readyz", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("/readyz stale recovery heartbeat status = %d, want 503", rec.Code)
	}
	rz = decodeReady(t, rec)
	if dep := rz.Dependencies["consumer"]; dep.Status != "error" || dep.RecoveryAgeMS == nil || *dep.RecoveryAgeMS < 14000 || !strings.Contains(dep.Error, "recovery heartbeat stale") {
		t.Fatalf("unexpected stale recovery heartbeat response: %+v", dep)
	}
}
