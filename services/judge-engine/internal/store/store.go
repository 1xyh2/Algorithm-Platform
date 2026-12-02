package store

import (
	"context"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type TestCase struct {
	CaseID       string
	SubtaskID    string
	InputPath    string
	OutputPath   string
	Weight       float64
	InputSHA256  string
	OutputSHA256 string
}

type Subtask struct {
	SubtaskID string
	MaxScore  float64
}

type TestBundle struct {
	BundleID      string
	Version       string
	RootDir       string
	Cases         []TestCase
	Subtasks      []Subtask
	Checker       *contract.CheckerSpec
	SPJSourcePath string
}

type TestCaseStore interface {
	LoadBundle(ctx context.Context, ref contract.TestBundleRef) (*TestBundle, error)
}
