package obs_test

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
)

func TestLanguagesEndpoint_ReturnsAllFiveProfilesAndGuardrails(t *testing.T) {
	srv := obs.NewServer(":0", obs.ReadinessDeps{})
	srv.Mux().Handle("GET /v1/languages", obs.NewLanguagesHandler(lang.NewDefaultRegistry()))

	rec := httptest.NewRecorder()
	srv.Mux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/v1/languages", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("GET /v1/languages status = %d, want 200", rec.Code)
	}
	if ct := rec.Header().Get("Content-Type"); ct != "application/json" {
		t.Fatalf("Content-Type = %q, want application/json", ct)
	}

	var resp obs.LanguagesResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("unmarshal /v1/languages response: %v (body=%s)", err, rec.Body.String())
	}

	if resp.SchemaVersion != contract.SchemaVersionV1 {
		t.Fatalf("schema_version = %q, want %q", resp.SchemaVersion, contract.SchemaVersionV1)
	}
	if resp.Guardrails.MaxSourceBytes != contract.MaxSourceCodeBytes ||
		resp.Guardrails.MaxStdinBytes != contract.MaxCustomRunStdinBytes ||
		resp.Guardrails.MaxStdoutBytes != contract.MaxCustomRunStdoutBytes ||
		resp.Guardrails.MaxStderrBytes != contract.MaxCustomRunStderrBytes ||
		resp.Guardrails.MaxCompileOutputBytes != contract.MaxCompileMessageBytes ||
		resp.Guardrails.MaxOutputLimitBytes != contract.MaxOutputLimitBytes ||
		resp.Guardrails.MaxCompileArtifactBytes != contract.MaxCompileArtifactBytes ||
		resp.Guardrails.MaxRunWallLimitMS != contract.MaxRunWallLimit.Milliseconds() {
		t.Fatalf("unexpected top-level guardrails: %+v", resp.Guardrails)
	}

	want := []struct {
		id         contract.LanguageID
		compileCPU int64
		compilePid uint64
		runPid     uint64
	}{
		{id: contract.LangCPP17, compileCPU: 10000, compilePid: 32, runPid: 16},
		{id: contract.LangCPP20, compileCPU: 10000, compilePid: 32, runPid: 16},
		{id: contract.LangPython3, compileCPU: 10000, compilePid: 16, runPid: 16},
		{id: contract.LangJava21, compileCPU: 15000, compilePid: 64, runPid: 64},
		{id: contract.LangGo, compileCPU: 15000, compilePid: 64, runPid: 32},
	}
	if len(resp.Languages) != len(want) {
		t.Fatalf("languages len = %d, want %d", len(resp.Languages), len(want))
	}

	for i, w := range want {
		got := resp.Languages[i]
		if got.ID != w.id {
			t.Fatalf("languages[%d].id = %q, want %q", i, got.ID, w.id)
		}
		if got.Name == "" || got.Compiler == "" || got.Runtime == "" || got.SourceFile == "" {
			t.Fatalf("languages[%d] missing toolchain metadata: %+v", i, got)
		}
		if got.CompileCPULimitMS != w.compileCPU ||
			got.CompileWallLimitMS != 20000 ||
			got.CompileMemoryLimitKB != 1024*1024 ||
			got.CompilePidsLimit != w.compilePid ||
			got.RunPidsLimit != w.runPid {
			t.Fatalf("languages[%d] (%s) unexpected compile/run limits: %+v", i, got.ID, got)
		}
		if got.MaxSourceBytes != contract.MaxSourceCodeBytes ||
			got.MaxStdinBytes != contract.MaxCustomRunStdinBytes ||
			got.MaxStdoutBytes != contract.MaxCustomRunStdoutBytes ||
			got.MaxStderrBytes != contract.MaxCustomRunStderrBytes ||
			got.MaxCompileOutputBytes != contract.MaxCompileMessageBytes ||
			got.MaxOutputLimitBytes != contract.MaxOutputLimitBytes {
			t.Fatalf("languages[%d] (%s) unexpected guardrails: %+v", i, got.ID, got)
		}
	}

	// Non-GET methods must be rejected with 405.
	postRec := httptest.NewRecorder()
	srv.Mux().ServeHTTP(postRec, httptest.NewRequest(http.MethodPost, "/v1/languages", nil))
	if postRec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("POST /v1/languages status = %d, want 405", postRec.Code)
	}
}

func TestLanguagesEndpoint_NilListerReturnsEmptyArray(t *testing.T) {
	rec := httptest.NewRecorder()
	obs.NewLanguagesHandler(nil).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/v1/languages", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", rec.Code)
	}
	var raw map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &raw); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	langs, ok := raw["languages"].([]any)
	if !ok || len(langs) != 0 {
		t.Fatalf("expected non-null empty languages array, got %#v", raw["languages"])
	}
}
