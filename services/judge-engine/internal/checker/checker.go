package checker

import (
	"context"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type CheckRequest struct {
	BundleID      string
	BundleVersion string
	Spec          contract.CheckerSpec
	InputPath     string
	ExpectedPath  string
	ActualOutput  []byte
	SPJSourcePath string
}

type CheckResult struct {
	Verdict    contract.Verdict
	ScoreRatio float64
	Message    string
}

type Checker interface {
	Check(ctx context.Context, req CheckRequest) (CheckResult, error)
}
