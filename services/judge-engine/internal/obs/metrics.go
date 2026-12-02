package obs

import (
	"net/http"
	"strings"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

const metricLabelUnknown = "unknown"

var (
	jobDurationBuckets     = []float64{0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300}
	compileDurationBuckets = []float64{0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20}

	knownLanes = []contract.Priority{
		contract.PriorityHigh,
		contract.PriorityNormal,
		contract.PriorityLow,
	}
	knownJobTypes = []contract.JobType{
		contract.JobTypeCustomRun,
		contract.JobTypeSubmission,
		contract.JobTypeBatchRun,
	}
	knownLanguages = []contract.LanguageID{
		contract.LangCPP17,
		contract.LangCPP20,
		contract.LangPython3,
		contract.LangJava21,
		contract.LangGo,
	}
)

// Metrics owns an isolated Prometheus registry for Judge Engine observability
// and implements scheduler.Hooks and executor.Hooks without circular imports.
type Metrics struct {
	registry *prometheus.Registry

	activeSlots         *prometheus.GaugeVec
	jobDuration         *prometheus.HistogramVec
	compileDuration     *prometheus.HistogramVec
	jobsTotal           *prometheus.CounterVec
	casesTotal          *prometheus.CounterVec
	sandboxGRPCErrors   *prometheus.CounterVec
	leaseRenewals       *prometheus.CounterVec
	autoClaimRecoveries *prometheus.CounterVec
	dlqMoves            *prometheus.CounterVec
	spjCacheHits        prometheus.Counter
	spjCacheMisses      prometheus.Counter
}

func NewMetrics() *Metrics {
	reg := prometheus.NewRegistry()

	m := &Metrics{
		registry: reg,
		activeSlots: prometheus.NewGaugeVec(prometheus.GaugeOpts{
			Name: "judge_engine_active_slots",
			Help: "Current number of active worker slots by priority lane.",
		}, []string{"lane"}),
		jobDuration: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name:    "judge_engine_job_duration_seconds",
			Help:    "End-to-end judge job duration in seconds.",
			Buckets: jobDurationBuckets,
		}, []string{"job_type", "language"}),
		compileDuration: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name:    "judge_engine_compile_duration_seconds",
			Help:    "Compilation duration in seconds.",
			Buckets: compileDurationBuckets,
		}, []string{"job_type", "language"}),
		jobsTotal: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "judge_engine_jobs_total",
			Help: "Total completed judge jobs by job type, language, and verdict.",
		}, []string{"job_type", "language", "verdict"}),
		casesTotal: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "judge_engine_cases_total",
			Help: "Total executed test cases by job type, language, and verdict.",
		}, []string{"job_type", "language", "verdict"}),
		sandboxGRPCErrors: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "judge_engine_sandbox_grpc_errors_total",
			Help: "Total judge-sandbox gRPC errors by operation and status code.",
		}, []string{"op", "code"}),
		leaseRenewals: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "judge_engine_lease_renewals_total",
			Help: "Total Redis Streams pending message lease renewals by priority lane.",
		}, []string{"lane"}),
		autoClaimRecoveries: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "judge_engine_autoclaim_recoveries_total",
			Help: "Total idle jobs reclaimed via XAUTOCLAIM by priority lane.",
		}, []string{"lane"}),
		dlqMoves: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "judge_engine_dlq_moves_total",
			Help: "Total poison jobs moved to the dead-letter queue by priority lane.",
		}, []string{"lane"}),
		spjCacheHits: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "judge_engine_spj_cache_hits_total",
			Help: "Total Special Judge compiled binary cache hits.",
		}),
		spjCacheMisses: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "judge_engine_spj_cache_misses_total",
			Help: "Total Special Judge compiled binary cache misses.",
		}),
	}

	reg.MustRegister(
		m.activeSlots,
		m.jobDuration,
		m.compileDuration,
		m.jobsTotal,
		m.casesTotal,
		m.sandboxGRPCErrors,
		m.leaseRenewals,
		m.autoClaimRecoveries,
		m.dlqMoves,
		m.spjCacheHits,
		m.spjCacheMisses,
	)

	// Pre-initialize zero-valued series for lanes, SE-rate alerting, and common
	// sandbox RPC failure modes so rate()/increase() queries observe the first transition.
	for _, lane := range knownLanes {
		l := string(lane)
		m.activeSlots.WithLabelValues(l).Set(0)
		m.leaseRenewals.WithLabelValues(l)
		m.autoClaimRecoveries.WithLabelValues(l)
		m.dlqMoves.WithLabelValues(l)
	}
	for _, jt := range knownJobTypes {
		for _, langID := range knownLanguages {
			m.jobsTotal.WithLabelValues(string(jt), string(langID), string(contract.VerdictSE))
		}
	}
	m.sandboxGRPCErrors.WithLabelValues("ping", "Unavailable")
	m.sandboxGRPCErrors.WithLabelValues("exec", "Unavailable")

	return m
}

func (m *Metrics) Registry() *prometheus.Registry {
	return m.registry
}

func (m *Metrics) Handler() http.Handler {
	return promhttp.HandlerFor(m.registry, promhttp.HandlerOpts{})
}

func (m *Metrics) OnSlotActive(lane contract.Priority, delta int) {
	m.activeSlots.WithLabelValues(metricLane(lane)).Add(float64(delta))
}

func (m *Metrics) OnLeaseRenewed(lane contract.Priority) {
	m.leaseRenewals.WithLabelValues(metricLane(lane)).Inc()
}

func (m *Metrics) OnRecovered(lane contract.Priority) {
	m.autoClaimRecoveries.WithLabelValues(metricLane(lane)).Inc()
}

func (m *Metrics) OnDLQ(lane contract.Priority) {
	m.dlqMoves.WithLabelValues(metricLane(lane)).Inc()
}

func (m *Metrics) OnJobCompleted(
	_ contract.Priority,
	jobType contract.JobType,
	language contract.LanguageID,
	verdict contract.Verdict,
	duration time.Duration,
) {
	jt := metricJobType(jobType)
	langID := metricLanguage(language)
	m.jobsTotal.WithLabelValues(jt, langID, metricVerdict(verdict)).Inc()
	m.jobDuration.WithLabelValues(jt, langID).Observe(nonNegativeSeconds(duration))
}

func (m *Metrics) OnCompileCompleted(jobType contract.JobType, language contract.LanguageID, duration time.Duration) {
	m.compileDuration.WithLabelValues(metricJobType(jobType), metricLanguage(language)).Observe(nonNegativeSeconds(duration))
}

func (m *Metrics) OnCaseCompleted(jobType contract.JobType, language contract.LanguageID, verdict contract.Verdict) {
	m.casesTotal.WithLabelValues(metricJobType(jobType), metricLanguage(language), metricVerdict(verdict)).Inc()
}

func (m *Metrics) OnSPJCacheHit() {
	m.spjCacheHits.Inc()
}

func (m *Metrics) OnSPJCacheMiss() {
	m.spjCacheMisses.Inc()
}

func (m *Metrics) RecordSandboxGRPCError(op, code string) {
	m.sandboxGRPCErrors.WithLabelValues(metricNonEmpty(op), metricNonEmpty(code)).Inc()
}

func metricLane(lane contract.Priority) string {
	if lane.Valid() {
		return string(lane)
	}
	return metricLabelUnknown
}

func metricJobType(jt contract.JobType) string {
	if jt.Valid() {
		return string(jt)
	}
	return metricLabelUnknown
}

func metricLanguage(langID contract.LanguageID) string {
	if langID.Valid() {
		return string(langID)
	}
	return metricLabelUnknown
}

func metricVerdict(v contract.Verdict) string {
	if v.Valid() {
		return string(v)
	}
	return metricLabelUnknown
}

func metricNonEmpty(s string) string {
	if trimmed := strings.TrimSpace(s); trimmed != "" {
		return trimmed
	}
	return metricLabelUnknown
}

func nonNegativeSeconds(d time.Duration) float64 {
	if d < 0 {
		return 0
	}
	return d.Seconds()
}
