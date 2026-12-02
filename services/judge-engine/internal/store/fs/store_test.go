package fs_test

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	fsstore "github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store/fs"
)

func sha256Hex(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

func writeFile(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatalf("mkdir %s: %v", filepath.Dir(path), err)
	}
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatalf("write %s: %v", path, err)
	}
}

func TestStore_LoadBundle_ValidFlatAndChecksums(t *testing.T) {
	root := t.TempDir()
	bDir := filepath.Join(root, "prob-ab", "v1")
	in1 := []byte("1 2\n")
	out1 := []byte("3\n")
	in2 := []byte("10 20\n")
	out2 := []byte("30\n")

	writeFile(t, filepath.Join(bDir, "cases", "001.in"), in1)
	writeFile(t, filepath.Join(bDir, "cases", "001.out"), out1)
	writeFile(t, filepath.Join(bDir, "cases", "002.in"), in2)
	writeFile(t, filepath.Join(bDir, "cases", "002.out"), out2)

	manifest := `{
		"schema_version": "1.0",
		"cases": [
			{
				"case_id": "001",
				"input_file": "cases/001.in",
				"output_file": "cases/001.out",
				"input_sha256": "` + strings.ToUpper(sha256Hex(in1)) + `",
				"output_sha256": "` + sha256Hex(out1) + `"
			},
			{
				"case_id": "002",
				"input_file": "cases/002.in",
				"output_file": "cases/002.out",
				"weight": 2.5
			}
		]
	}`
	writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(manifest))

	st, err := fsstore.New(root)
	if err != nil {
		t.Fatalf("New: %v", err)
	}

	bundle, err := st.LoadBundle(context.Background(), contract.TestBundleRef{
		BundleID: "prob-ab",
		Version:  "v1",
	})
	if err != nil {
		t.Fatalf("LoadBundle: %v", err)
	}
	if bundle.BundleID != "prob-ab" || bundle.Version != "v1" {
		t.Fatalf("unexpected bundle identity: %+v", bundle)
	}
	if len(bundle.Cases) != 2 {
		t.Fatalf("len(Cases) = %d, want 2", len(bundle.Cases))
	}
	if bundle.Cases[0].Weight != 1.0 {
		t.Fatalf("default weight = %v, want 1.0", bundle.Cases[0].Weight)
	}
	if bundle.Cases[1].Weight != 2.5 {
		t.Fatalf("case 002 weight = %v, want 2.5", bundle.Cases[1].Weight)
	}
	wantIn1 := filepath.Join(root, "prob-ab", "v1", "cases", "001.in")
	if bundle.Cases[0].InputPath != wantIn1 {
		t.Fatalf("InputPath = %q, want %q", bundle.Cases[0].InputPath, wantIn1)
	}
	if bundle.Cases[0].InputSHA256 != sha256Hex(in1) {
		t.Fatalf("InputSHA256 not normalized lowercase: %q", bundle.Cases[0].InputSHA256)
	}
}

func TestStore_LoadBundle_SubtasksCheckerAndInBundleSymlink(t *testing.T) {
	root := t.TempDir()
	bDir := filepath.Join(root, "prob-oi", "v2")
	writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1.000000\n"))
	writeFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte("int main(){}\n"))
	// Valid symlink staying strictly inside the bundle root.
	if err := os.Symlink("001.in", filepath.Join(bDir, "cases", "002.in")); err != nil {
		t.Fatalf("symlink: %v", err)
	}
	writeFile(t, filepath.Join(bDir, "cases", "002.out"), []byte("1.0\n"))

	manifest := `{
		"schema_version": "1.0",
		"checker": {"mode": "float_tolerance", "eps": 1e-6, "spj_source": "spj/checker.cpp"},
		"subtasks": [
			{"subtask_id": "st1", "max_score": 40},
			{"subtask_id": "st2", "max_score": 60}
		],
		"cases": [
			{"case_id": "001", "subtask_id": "st1", "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "subtask_id": "st2", "input_file": "cases/002.in", "output_file": "cases/002.out"}
		]
	}`
	writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(manifest))

	st, err := fsstore.New(root)
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	bundle, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "prob-oi", Version: "v2"})
	if err != nil {
		t.Fatalf("LoadBundle: %v", err)
	}
	if len(bundle.Subtasks) != 2 || bundle.Checker == nil || bundle.Checker.Mode != contract.CheckerModeFloatTolerance {
		t.Fatalf("unexpected bundle: %+v", bundle)
	}
	if bundle.Cases[1].InputPath != filepath.Join(root, "prob-oi", "v2", "cases", "001.in") {
		t.Fatalf("in-bundle symlink did not canonicalize: %q", bundle.Cases[1].InputPath)
	}
	if bundle.SPJSourcePath != filepath.Join(root, "prob-oi", "v2", "spj", "checker.cpp") {
		t.Fatalf("SPJSourcePath = %q", bundle.SPJSourcePath)
	}
}

func TestStore_LoadBundle_RejectsPathTraversalAndBadSegments(t *testing.T) {
	root := t.TempDir()
	bDir := filepath.Join(root, "good", "v1")
	writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))

	st, err := fsstore.New(root)
	if err != nil {
		t.Fatalf("New: %v", err)
	}

	badRefs := []struct {
		name string
		ref  contract.TestBundleRef
	}{
		{name: "empty bundle_id", ref: contract.TestBundleRef{BundleID: "", Version: "v1"}},
		{name: "dotdot bundle_id", ref: contract.TestBundleRef{BundleID: "..", Version: "v1"}},
		{name: "slash bundle_id", ref: contract.TestBundleRef{BundleID: "../etc", Version: "v1"}},
		{name: "leading slash bundle_id", ref: contract.TestBundleRef{BundleID: "/etc", Version: "v1"}},
		{name: "backslash bundle_id", ref: contract.TestBundleRef{BundleID: `a\b`, Version: "v1"}},
		{name: "null byte bundle_id", ref: contract.TestBundleRef{BundleID: "good\x00", Version: "v1"}},
		{name: "dot version", ref: contract.TestBundleRef{BundleID: "good", Version: "."}},
		{name: "dotdot version", ref: contract.TestBundleRef{BundleID: "good", Version: ".."}},
		{name: "slash version", ref: contract.TestBundleRef{BundleID: "good", Version: "v1/.."}},
		{name: "backslash version", ref: contract.TestBundleRef{BundleID: "good", Version: `v1\x`}},
		{name: "null byte version", ref: contract.TestBundleRef{BundleID: "good", Version: "v1\x00"}},
	}
	for _, tc := range badRefs {
		t.Run(tc.name, func(t *testing.T) {
			_, err := st.LoadBundle(context.Background(), tc.ref)
			if !errors.Is(err, fsstore.ErrInvalidPath) {
				t.Fatalf("expected ErrInvalidPath for %s, got %v", tc.name, err)
			}
		})
	}

	badManifests := []struct {
		name     string
		manifest string
	}{
		{
			name:     "case_id traversal",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"../001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "case_id backslash",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"a\\b","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "case_id null",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001\u0000","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "input_file dotdot",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/../cases/001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "input_file leading slash",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"/etc/passwd","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "input_file backslash",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases\\001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "input_file empty segment",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases//001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "output_file dotdot",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"../v1/cases/001.out"}]}`,
		},
		{
			name:     "output_file null byte",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out\u0000"}]}`,
		},
		{
			name:     "spj_source traversal",
			manifest: `{"schema_version":"1.0","checker":{"mode":"custom_spj","spj_source":"../../outside.cpp"},"cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
		},
		{
			name:     "spj_source leading slash",
			manifest: `{"schema_version":"1.0","checker":{"mode":"custom_spj","spj_source":"/etc/passwd"},"cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
		},
	}

	for _, tc := range badManifests {
		t.Run(tc.name, func(t *testing.T) {
			writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(tc.manifest))
			_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "good", Version: "v1"})
			if !errors.Is(err, fsstore.ErrInvalidPath) {
				t.Fatalf("expected ErrInvalidPath for %s, got %v", tc.name, err)
			}
		})
	}
}

func TestStore_LoadBundle_RejectsEscapingSymlinks(t *testing.T) {
	outerDir := t.TempDir()
	secretFile := filepath.Join(outerDir, "secret.txt")
	writeFile(t, secretFile, []byte("top-secret\n"))

	root := filepath.Join(outerDir, "testcases")
	if err := os.MkdirAll(root, 0o755); err != nil {
		t.Fatalf("mkdir root: %v", err)
	}
	st, err := fsstore.New(root)
	if err != nil {
		t.Fatalf("New: %v", err)
	}

	t.Run("escaping input symlink", func(t *testing.T) {
		bDir := filepath.Join(root, "sym-in", "v1")
		writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("ok\n"))
		if err := os.Symlink(secretFile, filepath.Join(bDir, "cases", "001.in")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`))
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "sym-in", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})

	t.Run("escaping output symlink", func(t *testing.T) {
		bDir := filepath.Join(root, "sym-out", "v1")
		writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		if err := os.Symlink(secretFile, filepath.Join(bDir, "cases", "001.out")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`))
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "sym-out", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})

	t.Run("escaping spj_source symlink", func(t *testing.T) {
		bDir := filepath.Join(root, "sym-spj", "v1")
		writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		if err := os.MkdirAll(filepath.Join(bDir, "spj"), 0o755); err != nil {
			t.Fatalf("mkdir spj: %v", err)
		}
		if err := os.Symlink(secretFile, filepath.Join(bDir, "spj", "checker.cpp")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{"schema_version":"1.0","checker":{"mode":"custom_spj","spj_source":"spj/checker.cpp"},"cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`))
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "sym-spj", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})

	t.Run("escaping manifest symlink", func(t *testing.T) {
		bDir := filepath.Join(root, "sym-manifest", "v1")
		if err := os.MkdirAll(bDir, 0o755); err != nil {
			t.Fatalf("mkdir: %v", err)
		}
		if err := os.Symlink(secretFile, filepath.Join(bDir, "manifest.json")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "sym-manifest", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})

	t.Run("escaping bundle directory symlink", func(t *testing.T) {
		if err := os.Symlink(outerDir, filepath.Join(root, "sym-bundle")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "sym-bundle", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})

	t.Run("escaping intermediate dir symlink to missing file", func(t *testing.T) {
		bDir := filepath.Join(root, "sym-dir", "v1")
		if err := os.MkdirAll(bDir, 0o755); err != nil {
			t.Fatalf("mkdir: %v", err)
		}
		if err := os.Symlink(outerDir, filepath.Join(bDir, "cases")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/missing.in","output_file":"cases/missing.out"}]}`))
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "sym-dir", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})
}

func TestStore_LoadBundle_ManifestAndChecksumValidation(t *testing.T) {
	root := t.TempDir()
	bDir := filepath.Join(root, "prob", "v1")
	writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1 2\n"))
	writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("3\n"))
	writeFile(t, filepath.Join(bDir, "cases", "002.in"), []byte("4 5\n"))
	writeFile(t, filepath.Join(bDir, "cases", "002.out"), []byte("9\n"))

	st, err := fsstore.New(root)
	if err != nil {
		t.Fatalf("New: %v", err)
	}

	tests := []struct {
		name     string
		manifest string
		wantErr  error
	}{
		{
			name:     "bad json",
			manifest: "{broken",
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "unsupported schema_version",
			manifest: `{"schema_version":"2.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "empty cases",
			manifest: `{"schema_version":"1.0","cases":[]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "duplicate case_id",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"},{"case_id":"001","input_file":"cases/002.in","output_file":"cases/002.out"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "unknown subtask ref",
			manifest: `{"schema_version":"1.0","subtasks":[{"subtask_id":"st1","max_score":100}],"cases":[{"case_id":"001","subtask_id":"st9","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "missing subtask_id when subtasks declared",
			manifest: `{"schema_version":"1.0","subtasks":[{"subtask_id":"st1","max_score":100}],"cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "unused empty subtask",
			manifest: `{"schema_version":"1.0","subtasks":[{"subtask_id":"st1","max_score":50},{"subtask_id":"st2","max_score":50}],"cases":[{"case_id":"001","subtask_id":"st1","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "bad input_sha256 mismatch",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out","input_sha256":"0000000000000000000000000000000000000000000000000000000000000000"}]}`,
			wantErr:  fsstore.ErrChecksumMismatch,
		},
		{
			name:     "bad output_sha256 mismatch",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out","output_sha256":"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"}]}`,
			wantErr:  fsstore.ErrChecksumMismatch,
		},
		{
			name:     "malformed sha256 hex",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out","input_sha256":"not-hex"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "float_tolerance with non-positive eps",
			manifest: `{"schema_version":"1.0","checker":{"mode":"float_tolerance","eps":0},"cases":[{"case_id":"001","input_file":"cases/001.in","output_file":"cases/001.out"}]}`,
			wantErr:  fsstore.ErrInvalidManifest,
		},
		{
			name:     "missing input file",
			manifest: `{"schema_version":"1.0","cases":[{"case_id":"001","input_file":"cases/missing.in","output_file":"cases/001.out"}]}`,
			wantErr:  fsstore.ErrNotFound,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(tc.manifest))
			_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "prob", Version: "v1"})
			if !errors.Is(err, tc.wantErr) {
				t.Fatalf("got err %v, want %v", err, tc.wantErr)
			}
			var be *fsstore.BundleError
			if !errors.As(err, &be) {
				t.Fatalf("expected *fsstore.BundleError, got %T", err)
			}
		})
	}

	t.Run("missing bundle returns ErrNotFound", func(t *testing.T) {
		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "no-such", Version: "v1"})
		if !errors.Is(err, fsstore.ErrNotFound) {
			t.Fatalf("expected ErrNotFound, got %v", err)
		}
	})
}

func TestStore_LoadBundle_CustomSPJDefaultsAndValidation(t *testing.T) {
	outerDir := t.TempDir()
	secretFile := filepath.Join(outerDir, "outside.cpp")
	writeFile(t, secretFile, []byte("int main(){}\n"))

	root := filepath.Join(outerDir, "testcases")
	if err := os.MkdirAll(root, 0o755); err != nil {
		t.Fatalf("mkdir root: %v", err)
	}
	st, err := fsstore.New(root)
	if err != nil {
		t.Fatalf("New: %v", err)
	}

	t.Run("custom_spj omits spj_source and resolves default spj/checker.cpp", func(t *testing.T) {
		bDir := filepath.Join(root, "spj-default", "v1")
		writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		writeFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte("int main(){}\n"))
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"checker": {"mode": "custom_spj"},
			"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
		}`))

		bundle, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "spj-default", Version: "v1"})
		if err != nil {
			t.Fatalf("LoadBundle: %v", err)
		}
		want := filepath.Join(root, "spj-default", "v1", "spj", "checker.cpp")
		if bundle.SPJSourcePath != want {
			t.Fatalf("SPJSourcePath = %q, want %q", bundle.SPJSourcePath, want)
		}
	})

	t.Run("custom_spj omits spj_source and missing default spj/checker.cpp returns ErrNotFound", func(t *testing.T) {
		bDir := filepath.Join(root, "spj-missing", "v1")
		writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"checker": {"mode": "custom_spj"},
			"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
		}`))

		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "spj-missing", Version: "v1"})
		if !errors.Is(err, fsstore.ErrNotFound) {
			t.Fatalf("expected ErrNotFound, got %v", err)
		}
	})

	t.Run("custom_spj omits spj_source and escaping spj/checker.cpp symlink returns ErrInvalidPath", func(t *testing.T) {
		bDir := filepath.Join(root, "spj-escape", "v1")
		writeFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		if err := os.MkdirAll(filepath.Join(bDir, "spj"), 0o755); err != nil {
			t.Fatalf("mkdir spj: %v", err)
		}
		if err := os.Symlink(secretFile, filepath.Join(bDir, "spj", "checker.cpp")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		writeFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"checker": {"mode": "custom_spj"},
			"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
		}`))

		_, err := st.LoadBundle(context.Background(), contract.TestBundleRef{BundleID: "spj-escape", Version: "v1"})
		if !errors.Is(err, fsstore.ErrInvalidPath) {
			t.Fatalf("expected ErrInvalidPath, got %v", err)
		}
	})
}
