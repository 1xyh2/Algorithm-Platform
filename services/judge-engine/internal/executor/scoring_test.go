package executor_test

import (
	"math"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store"
)

func almostEqual(a, b float64) bool {
	return math.Abs(a-b) <= 1e-9
}

func TestAggregateSubmission_FlatWeightedCases(t *testing.T) {
	bundle := &store.TestBundle{
		Cases: []store.TestCase{
			{CaseID: "001"}, // omitted weight -> defaults to 1.0
			{CaseID: "002", Weight: 2.0},
			{CaseID: "003", Weight: 3.0},
		},
	}

	results := []contract.CaseResult{
		{CaseID: "001", Verdict: contract.VerdictAC, TimeMS: 12, MemoryKB: 4096, ScoreRatio: 1.0},
		{CaseID: "002", Verdict: contract.VerdictWA, TimeMS: 35, MemoryKB: 8192, ScoreRatio: 0.5},
		{CaseID: "003", Verdict: contract.VerdictTLE, TimeMS: 1000, MemoryKB: 2048, ScoreRatio: 0.0},
	}

	verdict, summary := executor.AggregateSubmission(bundle, results)
	if verdict != contract.VerdictWA {
		t.Fatalf("verdict = %s, want WA (first non-AC)", verdict)
	}
	if summary.TimeMS != 1000 || summary.MemoryKB != 8192 {
		t.Fatalf("summary time/mem = (%d, %d), want (1000, 8192)", summary.TimeMS, summary.MemoryKB)
	}
	if summary.RawScore == nil || !almostEqual(*summary.RawScore, 2.0) {
		t.Fatalf("raw_score = %v, want 2.0", summary.RawScore)
	}
	if summary.MaxScore == nil || !almostEqual(*summary.MaxScore, 6.0) {
		t.Fatalf("max_score = %v, want 6.0", summary.MaxScore)
	}
}

func TestAggregateSubmission_OISubtasksBundledMinAndSkippedCases(t *testing.T) {
	bundle := &store.TestBundle{
		Subtasks: []store.Subtask{
			{SubtaskID: "st1", MaxScore: 30},
			{SubtaskID: "st2", MaxScore: 40},
			{SubtaskID: "st3", MaxScore: 30},
		},
		Cases: []store.TestCase{
			{CaseID: "001", SubtaskID: "st1"},
			{CaseID: "002", SubtaskID: "st1"},
			{CaseID: "003", SubtaskID: "st2"},
			{CaseID: "004", SubtaskID: "st2"},
			{CaseID: "005", SubtaskID: "st3"},
			{CaseID: "006", SubtaskID: "st3"},
		},
	}

	t.Run("bundled min across subtasks with partial score", func(t *testing.T) {
		results := []contract.CaseResult{
			{CaseID: "001", SubtaskID: "st1", Verdict: contract.VerdictAC, TimeMS: 10, MemoryKB: 1000, ScoreRatio: 1.0},
			{CaseID: "002", SubtaskID: "st1", Verdict: contract.VerdictAC, TimeMS: 20, MemoryKB: 2000, ScoreRatio: 1.0},
			{CaseID: "003", SubtaskID: "st2", Verdict: contract.VerdictAC, TimeMS: 30, MemoryKB: 3000, ScoreRatio: 1.0},
			{CaseID: "004", SubtaskID: "st2", Verdict: contract.VerdictWA, TimeMS: 25, MemoryKB: 1500, ScoreRatio: 0.25},
			{CaseID: "005", SubtaskID: "st3", Verdict: contract.VerdictAC, TimeMS: 5, MemoryKB: 500, ScoreRatio: 1.0},
			{CaseID: "006", SubtaskID: "st3", Verdict: contract.VerdictRE, TimeMS: 15, MemoryKB: 4000, ScoreRatio: 0.0},
		}
		verdict, summary := executor.AggregateSubmission(bundle, results)
		if verdict != contract.VerdictWA {
			t.Fatalf("verdict = %s, want WA", verdict)
		}
		// st1: 30 * min(1, 1) = 30; st2: 40 * min(1, 0.25) = 10; st3: 30 * min(1, 0) = 0 -> 40
		if !almostEqual(*summary.RawScore, 40.0) || !almostEqual(*summary.MaxScore, 100.0) {
			t.Fatalf("score = %v / %v, want 40 / 100", *summary.RawScore, *summary.MaxScore)
		}
		if summary.TimeMS != 30 || summary.MemoryKB != 4000 {
			t.Fatalf("max time/mem = (%d, %d), want (30, 4000)", summary.TimeMS, summary.MemoryKB)
		}
	})

	t.Run("stop_on_first_failure counts unexecuted cases as zero", func(t *testing.T) {
		// st1 passed both cases; st2 executed 003=AC and stopped on 004=WA; st3 skipped completely.
		results := []contract.CaseResult{
			{CaseID: "001", SubtaskID: "st1", Verdict: contract.VerdictAC, ScoreRatio: 1.0},
			{CaseID: "002", SubtaskID: "st1", Verdict: contract.VerdictAC, ScoreRatio: 1.0},
			{CaseID: "003", SubtaskID: "st2", Verdict: contract.VerdictAC, ScoreRatio: 1.0},
		}
		// Notice 004 in st2 was NOT executed -> must yield 0 for st2 and 0 for st3!
		verdict, summary := executor.AggregateSubmission(bundle, results)
		if verdict != contract.VerdictAC {
			t.Fatalf("verdict = %s, want AC (of executed)", verdict)
		}
		if !almostEqual(*summary.RawScore, 30.0) || !almostEqual(*summary.MaxScore, 100.0) {
			t.Fatalf("score = %v / %v, want 30 / 100", *summary.RawScore, *summary.MaxScore)
		}
	})
}

func TestAggregateSubmission_VerdictPrecedence(t *testing.T) {
	bundle := &store.TestBundle{
		Cases: []store.TestCase{{CaseID: "001"}, {CaseID: "002"}},
	}

	// SE outranks earlier WA.
	v, _ := executor.AggregateSubmission(bundle, []contract.CaseResult{
		{CaseID: "001", Verdict: contract.VerdictWA, ScoreRatio: 0},
		{CaseID: "002", Verdict: contract.VerdictSE, ScoreRatio: 0},
	})
	if v != contract.VerdictSE {
		t.Fatalf("verdict = %s, want SE", v)
	}

	// All AC -> AC.
	v, _ = executor.AggregateSubmission(bundle, []contract.CaseResult{
		{CaseID: "001", Verdict: contract.VerdictAC, ScoreRatio: 1},
		{CaseID: "002", Verdict: contract.VerdictAC, ScoreRatio: 1},
	})
	if v != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC", v)
	}
}
