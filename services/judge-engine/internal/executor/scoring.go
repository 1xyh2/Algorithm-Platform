package executor

import (
	"math"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store"
)

func BundleMaxScore(bundle *store.TestBundle) float64 {
	if bundle == nil {
		return 0
	}
	if len(bundle.Subtasks) > 0 {
		var total float64
		for _, st := range bundle.Subtasks {
			total += st.MaxScore
		}
		return total
	}
	var total float64
	for _, tc := range bundle.Cases {
		total += effectiveCaseWeight(tc.Weight)
	}
	return total
}

// AggregateSubmission computes the authoritative overall verdict and job summary
// from executed case results against a test bundle's flat weights or OI subtasks.
func AggregateSubmission(bundle *store.TestBundle, results []contract.CaseResult) (contract.Verdict, contract.JobSummary) {
	var maxTimeMS int64
	var maxMemKB int64
	for _, r := range results {
		if r.TimeMS > maxTimeMS {
			maxTimeMS = r.TimeMS
		}
		if r.MemoryKB > maxMemKB {
			maxMemKB = r.MemoryKB
		}
	}

	maxScore := BundleMaxScore(bundle)
	rawScore := computeRawScore(bundle, results)

	summary := contract.JobSummary{
		TimeMS:   maxTimeMS,
		MemoryKB: maxMemKB,
		RawScore: &rawScore,
		MaxScore: &maxScore,
	}

	return aggregateVerdict(results), summary
}

func computeRawScore(bundle *store.TestBundle, results []contract.CaseResult) float64 {
	if bundle == nil || len(results) == 0 {
		return 0
	}

	byCaseID := make(map[string]contract.CaseResult, len(results))
	for _, r := range results {
		byCaseID[r.CaseID] = r
	}

	if len(bundle.Subtasks) > 0 {
		subtaskCases := make(map[string][]string, len(bundle.Subtasks))
		for _, tc := range bundle.Cases {
			subtaskCases[tc.SubtaskID] = append(subtaskCases[tc.SubtaskID], tc.CaseID)
		}

		var total float64
		for _, st := range bundle.Subtasks {
			caseIDs := subtaskCases[st.SubtaskID]
			if len(caseIDs) == 0 {
				continue
			}
			minRatio := 1.0
			for _, cid := range caseIDs {
				res, executed := byCaseID[cid]
				if !executed {
					minRatio = 0.0
					break
				}
				ratio := clampScoreRatio(res.ScoreRatio)
				if ratio < minRatio {
					minRatio = ratio
				}
			}
			total += st.MaxScore * minRatio
		}
		return total
	}

	var total float64
	for _, tc := range bundle.Cases {
		res, executed := byCaseID[tc.CaseID]
		if !executed {
			continue
		}
		total += effectiveCaseWeight(tc.Weight) * clampScoreRatio(res.ScoreRatio)
	}
	return total
}

func aggregateVerdict(results []contract.CaseResult) contract.Verdict {
	if len(results) == 0 {
		return contract.VerdictSE
	}
	var firstNonAC contract.Verdict
	for _, r := range results {
		if r.Verdict == contract.VerdictSE {
			return contract.VerdictSE
		}
		if r.Verdict != contract.VerdictAC && firstNonAC == "" {
			firstNonAC = r.Verdict
		}
	}
	if firstNonAC != "" {
		return firstNonAC
	}
	return contract.VerdictAC
}

func effectiveCaseWeight(w float64) float64 {
	if math.IsNaN(w) || math.IsInf(w, 0) || w <= 0 {
		return 1.0
	}
	return w
}

func clampScoreRatio(r float64) float64 {
	if math.IsNaN(r) || r <= 0 {
		return 0.0
	}
	if r >= 1.0 {
		return 1.0
	}
	return r
}
