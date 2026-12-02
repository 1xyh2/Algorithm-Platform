package executor_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/staging"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store"
)

type recordingExecHooks struct {
	compiles []struct {
		jobType contract.JobType
		lang    contract.LanguageID
		dur     time.Duration
	}
	cases []struct {
		jobType contract.JobType
		lang    contract.LanguageID
		verdict contract.Verdict
	}
}

func (h *recordingExecHooks) OnCompileCompleted(jobType contract.JobType, language contract.LanguageID, duration time.Duration) {
	h.compiles = append(h.compiles, struct {
		jobType contract.JobType
		lang    contract.LanguageID
		dur     time.Duration
	}{jobType: jobType, lang: language, dur: duration})
}

func (h *recordingExecHooks) OnCaseCompleted(jobType contract.JobType, language contract.LanguageID, verdict contract.Verdict) {
	h.cases = append(h.cases, struct {
		jobType contract.JobType
		lang    contract.LanguageID
		verdict contract.Verdict
	}{jobType: jobType, lang: language, verdict: verdict})
}

func TestExecutors_HooksRecordCompileAndCaseMetricsWithoutLoggingSourceCode(t *testing.T) {
	const canary = "UNIQUE_SOURCE_CODE_CANARY_DO_NOT_LOG"
	var logBuf bytes.Buffer
	logger := obs.NewLogger(&logBuf, obs.ParseLogLevel("debug"), obs.NewRedactor("redis-pass", "sandbox-tok"))
	langReg := lang.NewDefaultRegistry()

	t.Run("custom_run", func(t *testing.T) {
		hooks := &recordingExecHooks{}
		sb := &fakeSandbox{
			results: []sandbox.RunResult{
				{Status: sandbox.StatusAccepted, WallTime: 120 * time.Millisecond, FileIDs: map[string]string{"main": "fid-1"}},
				{Status: sandbox.StatusAccepted, CPUTime: 10 * time.Millisecond, MemoryBytes: 2 << 20, Files: map[string][]byte{"stdout": []byte("42\n")}},
			},
		}
		exec := executor.NewCustomRunExecutor(sb, langReg, logger).WithHooks(hooks)
		rawPayload, _ := json.Marshal(contract.CustomRunPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "// " + canary + "\nint main(){return 0;}\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
		})
		out, err := exec.Execute(context.Background(), contract.JobEnvelope{
			JobID:   "cr-hook-1",
			JobType: contract.JobTypeCustomRun,
			Payload: rawPayload,
		}, func(context.Context, contract.ResultEvent) error { return nil })
		if err != nil || out.Verdict != contract.VerdictAC {
			t.Fatalf("custom_run outcome=(%+v, %v), want AC", out, err)
		}
		if len(hooks.compiles) != 1 || hooks.compiles[0].jobType != contract.JobTypeCustomRun || hooks.compiles[0].lang != contract.LangCPP17 || hooks.compiles[0].dur != 120*time.Millisecond {
			t.Fatalf("unexpected compile hooks: %+v", hooks.compiles)
		}
		if len(hooks.cases) != 1 || hooks.cases[0].jobType != contract.JobTypeCustomRun || hooks.cases[0].verdict != contract.VerdictAC {
			t.Fatalf("unexpected case hooks: %+v", hooks.cases)
		}
	})

	t.Run("submission", func(t *testing.T) {
		dir := t.TempDir()
		in1 := filepath.Join(dir, "1.in")
		out1 := filepath.Join(dir, "1.out")
		in2 := filepath.Join(dir, "2.in")
		out2 := filepath.Join(dir, "2.out")
		_ = os.WriteFile(in1, []byte("1\n"), 0o644)
		_ = os.WriteFile(out1, []byte("1\n"), 0o644)
		_ = os.WriteFile(in2, []byte("2\n"), 0o644)
		_ = os.WriteFile(out2, []byte("2\n"), 0o644)

		bundle := &store.TestBundle{
			BundleID: "b1",
			Version:  "v1",
			Cases: []store.TestCase{
				{CaseID: "001", InputPath: in1, OutputPath: out1, Weight: 1},
				{CaseID: "002", InputPath: in2, OutputPath: out2, Weight: 1},
			},
		}
		hooks := &recordingExecHooks{}
		sb := &fakeSandbox{
			results: []sandbox.RunResult{
				{Status: sandbox.StatusAccepted, WallTime: 80 * time.Millisecond},
				{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("1\n")}},
				{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("wrong\n")}},
			},
		}
		exec := executor.NewSubmissionExecutor(sb, langReg, &stubStore{bundle: bundle}, checker.NewRouter(), logger).WithHooks(hooks)
		rawPayload, _ := json.Marshal(contract.SubmissionPayload{
			Language:      contract.LangPython3,
			SourceCode:    "# " + canary + "\nprint(input())\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "b1", Version: "v1"},
		})
		out, err := exec.Execute(context.Background(), contract.JobEnvelope{
			JobID:   "sub-hook-1",
			JobType: contract.JobTypeSubmission,
			Payload: rawPayload,
		}, func(context.Context, contract.ResultEvent) error { return nil })
		if err != nil || out.Verdict != contract.VerdictWA {
			t.Fatalf("submission outcome=(%+v, %v), want WA", out, err)
		}
		if len(hooks.compiles) != 1 || hooks.compiles[0].jobType != contract.JobTypeSubmission || hooks.compiles[0].lang != contract.LangPython3 {
			t.Fatalf("unexpected compile hooks: %+v", hooks.compiles)
		}
		if len(hooks.cases) != 2 || hooks.cases[0].verdict != contract.VerdictAC || hooks.cases[1].verdict != contract.VerdictWA {
			t.Fatalf("unexpected case hooks: %+v", hooks.cases)
		}
	})

	t.Run("batch_run", func(t *testing.T) {
		st, err := staging.NewStore(t.TempDir())
		if err != nil {
			t.Fatalf("NewStore: %v", err)
		}
		hooks := &recordingExecHooks{}
		sb := &fakeSandbox{
			results: []sandbox.RunResult{
				{Status: sandbox.StatusAccepted, WallTime: 200 * time.Millisecond, FileIDs: map[string]string{"main": "fid-b1"}},
				{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("ok\n")}},
				{Status: sandbox.StatusTimeLimitExceeded},
			},
		}
		exec := executor.NewBatchRunExecutor(sb, langReg, st, logger).WithHooks(hooks)
		in1, in2 := "a", "b"
		rawPayload, _ := json.Marshal(contract.BatchRunPayload{
			Language:      contract.LangGo,
			SourceCode:    "// " + canary + "\npackage main\nfunc main(){}\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			Inputs: []contract.BatchInputItem{
				{CaseID: "c1", Inline: &in1},
				{CaseID: "c2", Inline: &in2},
			},
		})
		out, err := exec.Execute(context.Background(), contract.JobEnvelope{
			JobID:   "batch-hook-1",
			JobType: contract.JobTypeBatchRun,
			Payload: rawPayload,
		}, func(context.Context, contract.ResultEvent) error { return nil })
		if err != nil || out.Verdict != contract.VerdictTLE {
			t.Fatalf("batch_run outcome=(%+v, %v), want TLE", out, err)
		}
		if len(hooks.compiles) != 1 || hooks.compiles[0].jobType != contract.JobTypeBatchRun || hooks.compiles[0].lang != contract.LangGo {
			t.Fatalf("unexpected compile hooks: %+v", hooks.compiles)
		}
		if len(hooks.cases) != 2 || hooks.cases[0].verdict != contract.VerdictAC || hooks.cases[1].verdict != contract.VerdictTLE {
			t.Fatalf("unexpected case hooks: %+v", hooks.cases)
		}
	})

	if strings.Contains(logBuf.String(), canary) {
		t.Fatalf("user source_code canary leaked in executor logs: %s", logBuf.String())
	}
}

func TestExecutors_CompileDurationRecordedOnErrorAndInternalError(t *testing.T) {
	langReg := lang.NewDefaultRegistry()
	logger := obs.NewLogger(&bytes.Buffer{}, obs.ParseLogLevel("info"), nil)

	dir := t.TempDir()
	in1 := filepath.Join(dir, "1.in")
	out1 := filepath.Join(dir, "1.out")
	_ = os.WriteFile(in1, []byte("1\n"), 0o644)
	_ = os.WriteFile(out1, []byte("1\n"), 0o644)
	bundle := &store.TestBundle{
		BundleID: "b-err",
		Version:  "v1",
		Cases: []store.TestCase{
			{CaseID: "001", InputPath: in1, OutputPath: out1, Weight: 1},
		},
	}

	cases := []struct {
		name        string
		sb          func() *fakeSandbox
		wantWallDur time.Duration
	}{
		{
			name: "compile_rpc_error",
			sb: func() *fakeSandbox {
				return &fakeSandbox{
					errs: []error{errors.New("sandbox rpc unavailable")},
				}
			},
		},
		{
			name: "compile_internal_error",
			sb: func() *fakeSandbox {
				return &fakeSandbox{
					results: []sandbox.RunResult{
						{
							Status:   sandbox.StatusInternalError,
							WallTime: 45 * time.Millisecond,
							Error:    "cgroup init failed",
						},
					},
				}
			},
			wantWallDur: 45 * time.Millisecond,
		},
	}

	for _, tc := range cases {
		t.Run("custom_run/"+tc.name, func(t *testing.T) {
			hooks := &recordingExecHooks{}
			exec := executor.NewCustomRunExecutor(tc.sb(), langReg, logger).WithHooks(hooks)
			rawPayload, _ := json.Marshal(contract.CustomRunPayload{
				Language:      contract.LangCPP17,
				SourceCode:    "int main(){return 0;}\n",
				TimeLimitMS:   1000,
				MemoryLimitKB: 65536,
			})
			out, err := exec.Execute(context.Background(), contract.JobEnvelope{
				JobID:   "cr-compile-err",
				JobType: contract.JobTypeCustomRun,
				Payload: rawPayload,
			}, func(context.Context, contract.ResultEvent) error { return nil })
			if err != nil || out.Verdict != contract.VerdictSE {
				t.Fatalf("custom_run outcome=(%+v, %v), want SE", out, err)
			}
			if len(hooks.compiles) != 1 || hooks.compiles[0].jobType != contract.JobTypeCustomRun || hooks.compiles[0].lang != contract.LangCPP17 {
				t.Fatalf("unexpected compile hooks: %+v", hooks.compiles)
			}
			if tc.wantWallDur > 0 && hooks.compiles[0].dur != tc.wantWallDur {
				t.Fatalf("compile duration = %v, want %v", hooks.compiles[0].dur, tc.wantWallDur)
			}
		})

		t.Run("submission/"+tc.name, func(t *testing.T) {
			hooks := &recordingExecHooks{}
			exec := executor.NewSubmissionExecutor(tc.sb(), langReg, &stubStore{bundle: bundle}, checker.NewRouter(), logger).WithHooks(hooks)
			rawPayload, _ := json.Marshal(contract.SubmissionPayload{
				Language:      contract.LangPython3,
				SourceCode:    "print(1)\n",
				TimeLimitMS:   1000,
				MemoryLimitKB: 65536,
				TestBundle:    contract.TestBundleRef{BundleID: "b-err", Version: "v1"},
			})
			out, err := exec.Execute(context.Background(), contract.JobEnvelope{
				JobID:   "sub-compile-err",
				JobType: contract.JobTypeSubmission,
				Payload: rawPayload,
			}, func(context.Context, contract.ResultEvent) error { return nil })
			if err != nil || out.Verdict != contract.VerdictSE {
				t.Fatalf("submission outcome=(%+v, %v), want SE", out, err)
			}
			if len(hooks.compiles) != 1 || hooks.compiles[0].jobType != contract.JobTypeSubmission || hooks.compiles[0].lang != contract.LangPython3 {
				t.Fatalf("unexpected compile hooks: %+v", hooks.compiles)
			}
			if tc.wantWallDur > 0 && hooks.compiles[0].dur != tc.wantWallDur {
				t.Fatalf("compile duration = %v, want %v", hooks.compiles[0].dur, tc.wantWallDur)
			}
		})

		t.Run("batch_run/"+tc.name, func(t *testing.T) {
			st, err := staging.NewStore(t.TempDir())
			if err != nil {
				t.Fatalf("NewStore: %v", err)
			}
			hooks := &recordingExecHooks{}
			exec := executor.NewBatchRunExecutor(tc.sb(), langReg, st, logger).WithHooks(hooks)
			in := "1\n"
			rawPayload, _ := json.Marshal(contract.BatchRunPayload{
				Language:      contract.LangGo,
				SourceCode:    "package main\nfunc main(){}\n",
				TimeLimitMS:   1000,
				MemoryLimitKB: 65536,
				Inputs:        []contract.BatchInputItem{{CaseID: "c1", Inline: &in}},
			})
			out, err := exec.Execute(context.Background(), contract.JobEnvelope{
				JobID:   "batch-compile-err",
				JobType: contract.JobTypeBatchRun,
				Payload: rawPayload,
			}, func(context.Context, contract.ResultEvent) error { return nil })
			if err != nil || out.Verdict != contract.VerdictSE {
				t.Fatalf("batch_run outcome=(%+v, %v), want SE", out, err)
			}
			if len(hooks.compiles) != 1 || hooks.compiles[0].jobType != contract.JobTypeBatchRun || hooks.compiles[0].lang != contract.LangGo {
				t.Fatalf("unexpected compile hooks: %+v", hooks.compiles)
			}
			if tc.wantWallDur > 0 && hooks.compiles[0].dur != tc.wantWallDur {
				t.Fatalf("compile duration = %v, want %v", hooks.compiles[0].dur, tc.wantWallDur)
			}
		})
	}
}
