package obs_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	dto "github.com/prometheus/client_model/go"
	"github.com/prometheus/common/expfmt"
	"github.com/prometheus/common/model"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/scheduler"
)

var (
	_ scheduler.Hooks = (*obs.Metrics)(nil)
	_ executor.Hooks  = (*obs.Metrics)(nil)
)

func scrapeMetrics(t *testing.T, handler http.Handler) map[string]*dto.MetricFamily {
	t.Helper()
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /metrics status = %d, want 200 (body=%s)", rec.Code, rec.Body.String())
	}
	if ct := rec.Header().Get("Content-Type"); !strings.Contains(ct, "text/plain") && !strings.Contains(ct, "openmetrics") {
		t.Fatalf("unexpected /metrics Content-Type: %q", ct)
	}
	parser := expfmt.NewTextParser(model.UTF8Validation)
	fams, err := parser.TextToMetricFamilies(rec.Body)
	if err != nil {
		t.Fatalf("parse Prometheus exposition format: %v", err)
	}
	return fams
}

func findMetric(t *testing.T, fams map[string]*dto.MetricFamily, name string, labels map[string]string) *dto.Metric {
	t.Helper()
	mf, ok := fams[name]
	if !ok {
		t.Fatalf("metric family %q not found in /metrics output", name)
	}
	for _, m := range mf.GetMetric() {
		if labelsMatch(m.GetLabel(), labels) {
			return m
		}
	}
	t.Fatalf("metric %s with labels %v not found", name, labels)
	return nil
}

func labelsMatch(got []*dto.LabelPair, want map[string]string) bool {
	if len(got) != len(want) {
		return false
	}
	for _, lp := range got {
		v, ok := want[lp.GetName()]
		if !ok || v != lp.GetValue() {
			return false
		}
	}
	return true
}

func TestMetrics_IsolatedRegistryAndExposition(t *testing.T) {
	m := obs.NewMetrics()

	// Must use an isolated registry, never polluting prometheus.DefaultGatherer.
	defaultFams, err := prometheus.DefaultGatherer.Gather()
	if err != nil {
		t.Fatalf("gather default registry: %v", err)
	}
	for _, mf := range defaultFams {
		if strings.HasPrefix(mf.GetName(), "judge_engine_") {
			t.Fatalf("judge_engine metric %q leaked into global default registry", mf.GetName())
		}
	}

	srv := obs.NewServer(":0", obs.ReadinessDeps{
		RedisPing:     func(context.Context) error { return nil },
		SandboxPing:   func(context.Context) error { return nil },
		LastHeartbeat: time.Now,
	})
	srv.Mux().Handle("GET /metrics", m.Handler())

	// Pre-initialized series must appear even before any job executes.
	initial := scrapeMetrics(t, srv.Mux())
	for _, lane := range []string{"high", "normal", "low"} {
		if v := findMetric(t, initial, "judge_engine_active_slots", map[string]string{"lane": lane}).GetGauge().GetValue(); v != 0 {
			t.Fatalf("initial active_slots{lane=%s} = %v, want 0", lane, v)
		}
		findMetric(t, initial, "judge_engine_lease_renewals_total", map[string]string{"lane": lane})
		findMetric(t, initial, "judge_engine_autoclaim_recoveries_total", map[string]string{"lane": lane})
		findMetric(t, initial, "judge_engine_dlq_moves_total", map[string]string{"lane": lane})
	}
	findMetric(t, initial, "judge_engine_jobs_total", map[string]string{
		"job_type": "submission", "language": "cpp17", "verdict": "SE",
	})
	findMetric(t, initial, "judge_engine_spj_cache_hits_total", map[string]string{})
	findMetric(t, initial, "judge_engine_spj_cache_misses_total", map[string]string{})

	// Exercise every metric callback and confirm deterministic advancement.
	m.OnSlotActive(contract.PriorityHigh, 1)
	m.OnSlotActive(contract.PriorityHigh, 1)
	m.OnSlotActive(contract.PriorityHigh, -1)
	m.OnSlotActive(contract.PriorityNormal, 1)

	m.OnCompileCompleted(contract.JobTypeSubmission, contract.LangCPP17, 250*time.Millisecond)
	m.OnCaseCompleted(contract.JobTypeSubmission, contract.LangCPP17, contract.VerdictAC)
	m.OnCaseCompleted(contract.JobTypeSubmission, contract.LangCPP17, contract.VerdictAC)
	m.OnCaseCompleted(contract.JobTypeSubmission, contract.LangCPP17, contract.VerdictWA)
	m.OnJobCompleted(contract.PriorityNormal, contract.JobTypeSubmission, contract.LangCPP17, contract.VerdictWA, 1200*time.Millisecond)
	m.OnJobCompleted(contract.PriorityHigh, contract.JobTypeCustomRun, contract.LangPython3, contract.VerdictSE, 80*time.Millisecond)
	// Untrusted/invalid labels must normalize to "unknown" to prevent unbounded cardinality.
	m.OnJobCompleted(contract.Priority("bogus"), contract.JobType("evil_type"), contract.LanguageID("rust99"), contract.Verdict("BAD"), 10*time.Millisecond)

	m.RecordSandboxGRPCError("exec", "Unavailable")
	m.RecordSandboxGRPCError("ping", "DeadlineExceeded")
	m.OnLeaseRenewed(contract.PriorityNormal)
	m.OnLeaseRenewed(contract.PriorityNormal)
	m.OnRecovered(contract.PriorityLow)
	m.OnDLQ(contract.PriorityNormal)
	m.OnSPJCacheMiss()
	m.OnSPJCacheHit()
	m.OnSPJCacheHit()

	fams := scrapeMetrics(t, srv.Mux())

	if v := findMetric(t, fams, "judge_engine_active_slots", map[string]string{"lane": "high"}).GetGauge().GetValue(); v != 1 {
		t.Fatalf("active_slots{lane=high} = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_active_slots", map[string]string{"lane": "normal"}).GetGauge().GetValue(); v != 1 {
		t.Fatalf("active_slots{lane=normal} = %v, want 1", v)
	}
	if h := findMetric(t, fams, "judge_engine_compile_duration_seconds", map[string]string{"job_type": "submission", "language": "cpp17"}).GetHistogram(); h.GetSampleCount() != 1 || h.GetSampleSum() < 0.24 {
		t.Fatalf("compile_duration unexpected: count=%d sum=%v", h.GetSampleCount(), h.GetSampleSum())
	}
	if h := findMetric(t, fams, "judge_engine_job_duration_seconds", map[string]string{"job_type": "submission", "language": "cpp17"}).GetHistogram(); h.GetSampleCount() != 1 || h.GetSampleSum() < 1.19 {
		t.Fatalf("job_duration unexpected: count=%d sum=%v", h.GetSampleCount(), h.GetSampleSum())
	}
	if v := findMetric(t, fams, "judge_engine_jobs_total", map[string]string{"job_type": "submission", "language": "cpp17", "verdict": "WA"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("jobs_total submission/cpp17/WA = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_jobs_total", map[string]string{"job_type": "custom_run", "language": "python3", "verdict": "SE"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("jobs_total custom_run/python3/SE = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_jobs_total", map[string]string{"job_type": "unknown", "language": "unknown", "verdict": "unknown"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("jobs_total unknown fallback = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_cases_total", map[string]string{"job_type": "submission", "language": "cpp17", "verdict": "AC"}).GetCounter().GetValue(); v != 2 {
		t.Fatalf("cases_total submission/cpp17/AC = %v, want 2", v)
	}
	if v := findMetric(t, fams, "judge_engine_cases_total", map[string]string{"job_type": "submission", "language": "cpp17", "verdict": "WA"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("cases_total submission/cpp17/WA = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_sandbox_grpc_errors_total", map[string]string{"op": "exec", "code": "Unavailable"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("sandbox_grpc_errors exec/Unavailable = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_sandbox_grpc_errors_total", map[string]string{"op": "ping", "code": "DeadlineExceeded"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("sandbox_grpc_errors ping/DeadlineExceeded = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_lease_renewals_total", map[string]string{"lane": "normal"}).GetCounter().GetValue(); v != 2 {
		t.Fatalf("lease_renewals normal = %v, want 2", v)
	}
	if v := findMetric(t, fams, "judge_engine_autoclaim_recoveries_total", map[string]string{"lane": "low"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("autoclaim_recoveries low = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_dlq_moves_total", map[string]string{"lane": "normal"}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("dlq_moves normal = %v, want 1", v)
	}
	if v := findMetric(t, fams, "judge_engine_spj_cache_hits_total", map[string]string{}).GetCounter().GetValue(); v != 2 {
		t.Fatalf("spj_cache_hits = %v, want 2", v)
	}
	if v := findMetric(t, fams, "judge_engine_spj_cache_misses_total", map[string]string{}).GetCounter().GetValue(); v != 1 {
		t.Fatalf("spj_cache_misses = %v, want 1", v)
	}
}
