//go:build integration

package integration

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	dto "github.com/prometheus/client_model/go"
	"github.com/prometheus/common/expfmt"
	"github.com/prometheus/common/model"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func logCanary() string {
	return envOr("JUDGE_LOG_CANARY", "DOD_SOURCE_CANARY_9f3c7a1b")
}

type langSource struct {
	id  contract.LanguageID
	src string
}

func allLanguageABSources(canary string) []langSource {
	return []langSource{
		{
			id: contract.LangCPP17,
			src: fmt.Sprintf(`// %s
#include <iostream>
int main() {
  long long a, b;
  if (!(std::cin >> a >> b)) return 1;
  std::cout << (a + b) << '\n';
  return 0;
}
`, canary),
		},
		{
			id: contract.LangCPP20,
			src: fmt.Sprintf(`// %s
#include <algorithm>
#include <array>
#include <iostream>
#include <ranges>
int main() {
  long long a, b;
  if (!(std::cin >> a >> b)) return 1;
  std::array<long long, 2> v{b, a};
  std::ranges::sort(v);
  std::cout << (v[0] + v[1]) << '\n';
  return 0;
}
`, canary),
		},
		{
			id: contract.LangPython3,
			src: fmt.Sprintf(`# %s
import sys
a, b = map(int, sys.stdin.read().split())
print(a + b)
`, canary),
		},
		{
			id: contract.LangJava21,
			src: fmt.Sprintf(`// %s
import java.util.Scanner;
public class Main {
  public static void main(String[] args) {
    Scanner sc = new Scanner(System.in);
    long a = sc.nextLong();
    long b = sc.nextLong();
    System.out.println(a + b);
  }
}
`, canary),
		},
		{
			id: contract.LangGo,
			src: fmt.Sprintf(`// %s
package main
import "fmt"
func main() {
	var a, b int64
	if _, err := fmt.Scan(&a, &b); err != nil {
		panic(err)
	}
	fmt.Println(a + b)
}
`, canary),
		},
	}
}

func TestDoD_AllLanguages_Submission(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-dod-all-langs"
	createStandardABBundle(t, tcRoot, bundleID, "v1")
	canary := logCanary()

	for _, langCase := range allLanguageABSources(canary) {
		t.Run(string(langCase.id), func(t *testing.T) {
			events := env.enqueueSubmission(t, "dod-sub-"+string(langCase.id), contract.SubmissionPayload{
				Language:      langCase.id,
				SourceCode:    langCase.src,
				TimeLimitMS:   3000,
				MemoryLimitKB: 131072,
				TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
			}, 45*time.Second)

			if len(events) != 5 {
				t.Fatalf("%s: expected 5 events (compiling + 3 progress + finished), got %d: %+v", langCase.id, len(events), events)
			}
			fin := events[len(events)-1]
			if fin.Verdict != contract.VerdictAC {
				t.Fatalf("%s: submission verdict = %s, want AC (compile=%+v cases=%+v)", langCase.id, fin.Verdict, fin.Compile, fin.Cases)
			}
			if fin.Compile == nil || !fin.Compile.OK {
				t.Fatalf("%s: expected compile.ok=true, got %+v", langCase.id, fin.Compile)
			}
			if fin.Summary == nil || fin.Summary.RawScore == nil || fin.Summary.MaxScore == nil ||
				!approxEq(*fin.Summary.RawScore, 100) || !approxEq(*fin.Summary.MaxScore, 100) {
				t.Fatalf("%s: summary = %+v, want 100/100", langCase.id, fin.Summary)
			}
			if len(fin.Cases) != 3 {
				t.Fatalf("%s: len(cases) = %d, want 3", langCase.id, len(fin.Cases))
			}
		})
	}

	// Trigger a CE whose compiler diagnostic quotes the source line with the canary,
	// proving compiler diagnostics never leak user source_code to container logs.
	t.Run("python3_ce_canary", func(t *testing.T) {
		ev := env.enqueueSubmission(t, "dod-sub-ce-canary", contract.SubmissionPayload{
			Language:      contract.LangPython3,
			SourceCode:    fmt.Sprintf("def broken_%s(:\n    pass\n", canary),
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 30*time.Second)
		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictCE || fin.Compile == nil || fin.Compile.OK {
			t.Fatalf("expected CE for broken python3 submission, got %+v", fin)
		}
	})

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestDoD_AllLanguages_BatchRun(t *testing.T) {
	env := setupBatchEnv(t)
	canary := logCanary()

	inRelDir := filepath.Join(env.runPrefix, "dod-inputs")
	inAbsDir := filepath.Join(env.stagingRoot, inRelDir)
	if err := os.MkdirAll(inAbsDir, 0o755); err != nil {
		t.Fatalf("mkdir staging inputs: %v", err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(filepath.Join(env.stagingRoot, env.runPrefix)) })

	if err := os.WriteFile(filepath.Join(inAbsDir, "pair.in"), []byte("123 456\n"), 0o644); err != nil {
		t.Fatalf("write staged input: %v", err)
	}
	stagedPath := filepath.ToSlash(filepath.Join(inRelDir, "pair.in"))

	for _, langCase := range allLanguageABSources(canary) {
		t.Run(string(langCase.id), func(t *testing.T) {
			jobID := fmt.Sprintf("%s-dod-batch-%s", env.runPrefix, langCase.id)
			t.Cleanup(func() { _ = os.RemoveAll(filepath.Join(env.stagingRoot, jobID)) })

			ev, _ := env.enqueueBatchRun(t, jobID, contract.BatchRunPayload{
				Language:      langCase.id,
				SourceCode:    langCase.src,
				TimeLimitMS:   3000,
				MemoryLimitKB: 131072,
				OutputDir:     jobID + "/out",
				Inputs: []contract.BatchInputItem{
					{CaseID: "001", Inline: batchStrPtr("19 23\n")},
					{CaseID: "002", StagingPath: batchStrPtr(stagedPath)},
				},
			}, 45*time.Second)

			if ev.Verdict != contract.VerdictAC {
				t.Fatalf("%s: batch_run verdict = %s, want AC (compile=%+v cases=%+v)", langCase.id, ev.Verdict, ev.Compile, ev.Cases)
			}
			if ev.Compile == nil || !ev.Compile.OK || len(ev.Cases) != 2 {
				t.Fatalf("%s: unexpected batch_run event: %+v", langCase.id, ev)
			}
			if ev.Cases[0].Stdout != "42\n" || ev.Cases[1].Stdout != "579\n" {
				t.Fatalf("%s: unexpected outputs: c0=%q c1=%q", langCase.id, ev.Cases[0].Stdout, ev.Cases[1].Stdout)
			}
			verifyStagedFile(t, env.stagingRoot, ev.Cases[0], []byte("42\n"))
			verifyStagedFile(t, env.stagingRoot, ev.Cases[1], []byte("579\n"))
		})
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingLow(t)
}

func TestDoD_SourceCodeCanaryRedactionPaths(t *testing.T) {
	env := setupEnv(t)
	canary := logCanary()

	// 1. CustomRun CE quoting canary directly in compiler diagnostic.
	evCE := env.enqueueCustomRun(t, "dod-cr-ce-canary", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    fmt.Sprintf("static_assert(false, %q);\nint main() { return %s; }\n", canary, canary),
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
	})
	if evCE.Verdict != contract.VerdictCE {
		t.Fatalf("expected CE, got %s", evCE.Verdict)
	}

	// 2. Oversized source_code validation SE containing canary.
	evBig := env.enqueueCustomRun(t, "dod-cr-se-canary", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    canary + strings.Repeat("x", contract.MaxSourceCodeBytes),
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
	})
	if evBig.Verdict != contract.VerdictSE {
		t.Fatalf("expected SE for oversized source, got %s", evBig.Verdict)
	}

	// 3. Malformed envelope containing source_code canary.
	malJobID := env.runPrefix + "-dod-mal-canary"
	malReplyTo := "judge:results:" + malJobID
	malRaw := []byte(fmt.Sprintf(`{"schema_version":"9.9","job_id":%q,"caller_id":"dod-canary","job_type":"custom_run","reply_to":%q,"payload":{"language":"cpp17","source_code":%q}}`, malJobID, malReplyTo, canary))
	evMal := env.enqueueRawAndWait(t, malJobID, malReplyTo, malRaw, 15*time.Second)
	if evMal.Verdict != contract.VerdictSE {
		t.Fatalf("expected SE for malformed envelope, got %s", evMal.Verdict)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func (e *testEnv) fetchMetricFamilies(t *testing.T) map[string]*dto.MetricFamily {
	t.Helper()
	resp, err := e.httpClient.Get(e.httpBase + "/metrics")
	if err != nil {
		t.Fatalf("GET /metrics failed: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /metrics status = %d, want 200", resp.StatusCode)
	}
	parser := expfmt.NewTextParser(model.UTF8Validation)
	fams, err := parser.TextToMetricFamilies(resp.Body)
	if err != nil {
		t.Fatalf("parse /metrics text format: %v", err)
	}
	return fams
}

func gaugeValueFor(fams map[string]*dto.MetricFamily, name string, want map[string]string) (float64, bool) {
	mf, ok := fams[name]
	if !ok {
		return 0, false
	}
	for _, m := range mf.GetMetric() {
		if metricHasLabels(m.GetLabel(), want) {
			return m.GetGauge().GetValue(), true
		}
	}
	return 0, false
}

func counterSumMatching(fams map[string]*dto.MetricFamily, name string, subset map[string]string) (float64, bool) {
	mf, ok := fams[name]
	if !ok {
		return 0, false
	}
	var sum float64
	found := false
	for _, m := range mf.GetMetric() {
		if metricMatchesSubset(m.GetLabel(), subset) {
			found = true
			sum += m.GetCounter().GetValue()
		}
	}
	return sum, found
}

func histogramCountMatching(fams map[string]*dto.MetricFamily, name string, subset map[string]string) (uint64, bool) {
	mf, ok := fams[name]
	if !ok {
		return 0, false
	}
	var total uint64
	found := false
	for _, m := range mf.GetMetric() {
		if metricMatchesSubset(m.GetLabel(), subset) {
			found = true
			total += m.GetHistogram().GetSampleCount()
		}
	}
	return total, found
}

func metricHasLabels(got []*dto.LabelPair, want map[string]string) bool {
	if len(got) != len(want) {
		return false
	}
	return metricMatchesSubset(got, want)
}

func metricMatchesSubset(got []*dto.LabelPair, subset map[string]string) bool {
	if len(subset) == 0 {
		return true
	}
	gotMap := make(map[string]string, len(got))
	for _, lp := range got {
		gotMap[lp.GetName()] = lp.GetValue()
	}
	for k, v := range subset {
		if gotMap[k] != v {
			return false
		}
	}
	return true
}

func TestDoD_ActiveSlotsGaugeLive(t *testing.T) {
	env := setupEnv(t)
	env.assertZeroPendingAllStreams(t)

	jobID := env.runPrefix + "-dod-active-slot"
	replyTo := "judge:results:" + jobID
	env.enqueueOnStream(t, contract.StreamJobsHigh, env.marshalCustomRunEnvelope(t, jobID, replyTo, contract.PriorityHigh, contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    slowSleepCPPSource,
		TimeLimitMS:   5000,
		MemoryLimitKB: 65536,
		Stdin:         "2\n",
	}))

	observedBusy := false
	deadline := time.Now().Add(6 * time.Second)
	for time.Now().Before(deadline) {
		fams := env.fetchMetricFamilies(t)
		if v, ok := gaugeValueFor(fams, "judge_engine_active_slots", map[string]string{"lane": "high"}); ok && v >= 1 {
			observedBusy = true
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	if !observedBusy {
		t.Fatalf("never observed judge_engine_active_slots{lane=\"high\"} >= 1 while high-lane job ran")
	}

	ev := env.waitForResultEvent(t, replyTo, jobID, 15*time.Second)
	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("active slot test job verdict = %s, want AC", ev.Verdict)
	}

	returnedZero := false
	zeroDeadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(zeroDeadline) {
		fams := env.fetchMetricFamilies(t)
		if v, ok := gaugeValueFor(fams, "judge_engine_active_slots", map[string]string{"lane": "high"}); ok && v == 0 {
			returnedZero = true
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	if !returnedZero {
		t.Fatalf("judge_engine_active_slots{lane=\"high\"} did not return to 0 after job completed")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllStreams(t)
}

func TestDoD_DLQMetricsMatchSECounter(t *testing.T) {
	env := setupEnv(t)
	_, recoveryInterval, minIdle := fastRecoveryConfig(t)
	env.assertZeroPendingAllStreams(t)

	before := env.fetchMetricFamilies(t)
	beforeDLQ, _ := counterSumMatching(before, "judge_engine_dlq_moves_total", map[string]string{"lane": "normal"})
	beforeSE, _ := counterSumMatching(before, "judge_engine_jobs_total", map[string]string{
		"job_type": "custom_run",
		"language": "cpp17",
		"verdict":  "SE",
	})

	jobID := env.runPrefix + "-dod-dlq-se-metric"
	replyTo := "judge:results:" + jobID
	rawEnv := env.marshalCustomRunEnvelope(t, jobID, replyTo, contract.PriorityNormal, contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    fastAddCPPSource,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "1 2\n",
	})

	msgID := env.createPendingForDeadConsumer(t, contract.StreamJobsNormal, "dead-dod-dlq-1", rawEnv)
	claimCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	err := env.rdb.Do(claimCtx, "XCLAIM", contract.StreamJobsNormal, contract.ConsumerGroupWorkers, "dead-dod-dlq-2", 0, msgID, "RETRYCOUNT", 3).Err()
	cancel()
	if err != nil {
		t.Fatalf("XCLAIM RETRYCOUNT 3 failed: %v", err)
	}

	ev := env.waitForResultEvent(t, replyTo, jobID, minIdle+recoveryInterval*4+5*time.Second)
	if ev.Verdict != contract.VerdictSE || !ev.IsFinal {
		t.Fatalf("expected terminal SE for DLQ poison job, got %+v", ev)
	}
	env.assertZeroPendingAllStreams(t)

	after := env.fetchMetricFamilies(t)
	afterDLQ, _ := counterSumMatching(after, "judge_engine_dlq_moves_total", map[string]string{"lane": "normal"})
	afterSE, _ := counterSumMatching(after, "judge_engine_jobs_total", map[string]string{
		"job_type": "custom_run",
		"language": "cpp17",
		"verdict":  "SE",
	})

	if gotDelta := afterDLQ - beforeDLQ; gotDelta != 1 {
		t.Fatalf("judge_engine_dlq_moves_total{lane=\"normal\"} delta = %v, want 1 (before=%v after=%v)", gotDelta, beforeDLQ, afterDLQ)
	}
	if gotDelta := afterSE - beforeSE; gotDelta != 1 {
		t.Fatalf("judge_engine_jobs_total{job_type=\"custom_run\",language=\"cpp17\",verdict=\"SE\"} delta = %v, want 1 (before=%v after=%v)", gotDelta, beforeSE, afterSE)
	}
}

// TestDoD_MetricsSnapshot is invoked by deploy/scripts/verify-spec1-dod.sh after
// all functional suites and live /readyz degradation checks have executed.
func TestDoD_MetricsSnapshot(t *testing.T) {
	if strings.TrimSpace(os.Getenv("JUDGE_DOD_METRICS_PHASE")) != "verify" {
		t.Skip("invoked explicitly by deploy/scripts/verify-spec1-dod.sh with JUDGE_DOD_METRICS_PHASE=verify")
	}

	env := setupEnv(t)
	fams := env.fetchMetricFamilies(t)

	// 1. Active slots gauge present for all 3 lanes and drained to 0.
	for _, lane := range []string{"high", "normal", "low"} {
		v, ok := gaugeValueFor(fams, "judge_engine_active_slots", map[string]string{"lane": lane})
		if !ok {
			t.Fatalf("missing judge_engine_active_slots{lane=%q}", lane)
		}
		if v != 0 {
			t.Fatalf("judge_engine_active_slots{lane=%q} = %v, want 0 when idle", lane, v)
		}
	}

	// 2. Full 3 job types x 5 language IDs matrix recorded across job/compile durations, jobs_total, and cases_total.
	allJobTypes := []string{"custom_run", "submission", "batch_run"}
	allLangs := []string{"cpp17", "cpp20", "python3", "java21", "go"}
	for _, jt := range allJobTypes {
		for _, langID := range allLangs {
			labels := map[string]string{"job_type": jt, "language": langID}
			if c, ok := histogramCountMatching(fams, "judge_engine_job_duration_seconds", labels); !ok || c < 1 {
				t.Fatalf("judge_engine_job_duration_seconds%v count = %d (ok=%v), want >= 1", labels, c, ok)
			}
			if c, ok := histogramCountMatching(fams, "judge_engine_compile_duration_seconds", labels); !ok || c < 1 {
				t.Fatalf("judge_engine_compile_duration_seconds%v count = %d (ok=%v), want >= 1", labels, c, ok)
			}
			if c, ok := counterSumMatching(fams, "judge_engine_jobs_total", map[string]string{"job_type": jt, "language": langID, "verdict": "AC"}); !ok || c < 1 {
				t.Fatalf("judge_engine_jobs_total{job_type=%s,language=%s,verdict=AC} = %v (ok=%v), want >= 1", jt, langID, c, ok)
			}
			if c, ok := counterSumMatching(fams, "judge_engine_cases_total", labels); !ok || c < 1 {
				t.Fatalf("judge_engine_cases_total%v = %v (ok=%v), want >= 1", labels, c, ok)
			}
		}
	}

	// 3. Verdict counters cover CE and SE (SE counter backs 5m >5% alerting).
	for _, verdict := range []string{"AC", "WA", "TLE", "MLE", "RE", "CE", "OLE", "PE", "SE"} {
		if c, ok := counterSumMatching(fams, "judge_engine_jobs_total", map[string]string{"verdict": verdict}); !ok || c < 1 {
			t.Fatalf("judge_engine_jobs_total{verdict=%q} = %v (ok=%v), want >= 1", verdict, c, ok)
		}
	}

	// 4. Sandbox gRPC error counter advanced (live sandbox degradation / SPJ eviction).
	if c, ok := counterSumMatching(fams, "judge_engine_sandbox_grpc_errors_total", nil); !ok || c < 1 {
		t.Fatalf("judge_engine_sandbox_grpc_errors_total = %v (ok=%v), want >= 1", c, ok)
	}

	// 5. Scheduler lifecycle counters advanced.
	if c, ok := counterSumMatching(fams, "judge_engine_lease_renewals_total", nil); !ok || c < 1 {
		t.Fatalf("judge_engine_lease_renewals_total = %v (ok=%v), want >= 1", c, ok)
	}
	if c, ok := counterSumMatching(fams, "judge_engine_autoclaim_recoveries_total", nil); !ok || c < 1 {
		t.Fatalf("judge_engine_autoclaim_recoveries_total = %v (ok=%v), want >= 1", c, ok)
	}
	if c, ok := counterSumMatching(fams, "judge_engine_dlq_moves_total", nil); !ok || c < 1 {
		t.Fatalf("judge_engine_dlq_moves_total = %v (ok=%v), want >= 1", c, ok)
	} else {
		seTotal, _ := counterSumMatching(fams, "judge_engine_jobs_total", map[string]string{"verdict": "SE"})
		if seTotal < c {
			t.Fatalf("judge_engine_jobs_total{verdict=\"SE\"} (%v) < judge_engine_dlq_moves_total (%v); DLQ terminal SEs must be counted", seTotal, c)
		}
	}

	// 6. SPJ cache hit and miss counters both advanced.
	if c, ok := counterSumMatching(fams, "judge_engine_spj_cache_hits_total", nil); !ok || c < 1 {
		t.Fatalf("judge_engine_spj_cache_hits_total = %v (ok=%v), want >= 1", c, ok)
	}
	if c, ok := counterSumMatching(fams, "judge_engine_spj_cache_misses_total", nil); !ok || c < 1 {
		t.Fatalf("judge_engine_spj_cache_misses_total = %v (ok=%v), want >= 1", c, ok)
	}
}
