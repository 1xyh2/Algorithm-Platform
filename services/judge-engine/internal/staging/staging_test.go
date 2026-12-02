package staging_test

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/staging"
)

func TestStore_ResolveInputPath(t *testing.T) {
	root := t.TempDir()
	outside := t.TempDir()

	inSub := filepath.Join(root, "inputs")
	if err := os.MkdirAll(inSub, 0o755); err != nil {
		t.Fatalf("mkdir inputs: %v", err)
	}
	validFile := filepath.Join(inSub, "001.in")
	if err := os.WriteFile(validFile, []byte("1 2\n"), 0o644); err != nil {
		t.Fatalf("write valid input: %v", err)
	}
	outsideFile := filepath.Join(outside, "secret.txt")
	if err := os.WriteFile(outsideFile, []byte("top-secret\n"), 0o644); err != nil {
		t.Fatalf("write outside file: %v", err)
	}

	if err := os.Symlink(validFile, filepath.Join(root, "internal_link.in")); err != nil {
		t.Fatalf("symlink internal: %v", err)
	}
	if err := os.Symlink(outsideFile, filepath.Join(root, "escape_file.in")); err != nil {
		t.Fatalf("symlink escape file: %v", err)
	}
	if err := os.Symlink(outside, filepath.Join(root, "escape_dir")); err != nil {
		t.Fatalf("symlink escape dir: %v", err)
	}
	if err := os.Symlink(filepath.Join(outside, "does-not-exist"), filepath.Join(root, "broken_link.in")); err != nil {
		t.Fatalf("symlink broken: %v", err)
	}

	store, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}

	got, err := store.ResolveInputPath("inputs/001.in")
	if err != nil {
		t.Fatalf("ResolveInputPath valid: %v", err)
	}
	data, err := store.ReadInputFile("inputs/001.in", 1024)
	if err != nil || string(data) != "1 2\n" {
		t.Fatalf("ReadInputFile = (%q, %v), want (%q, nil)", string(data), err, "1 2\n")
	}

	gotInternal, err := store.ResolveInputPath("internal_link.in")
	if err != nil {
		t.Fatalf("ResolveInputPath internal symlink: %v", err)
	}
	if gotInternal != got {
		t.Fatalf("internal symlink resolved to %q, want %q", gotInternal, got)
	}

	rejected := []struct {
		name string
		path string
	}{
		{name: "empty", path: ""},
		{name: "dot", path: "."},
		{name: "dotdot", path: ".."},
		{name: "parent traversal", path: "../secret.txt"},
		{name: "mid traversal", path: "inputs/../inputs/001.in"},
		{name: "leading slash", path: "/etc/passwd"},
		{name: "absolute inside root", path: validFile},
		{name: "backslash", path: `inputs\001.in`},
		{name: "null byte", path: "inputs/001.in\x00.txt"},
		{name: "trailing slash", path: "inputs/"},
		{name: "double slash", path: "inputs//001.in"},
		{name: "directory target", path: "inputs"},
		{name: "missing file", path: "inputs/missing.in"},
		{name: "escaping file symlink", path: "escape_file.in"},
		{name: "escaping dir symlink", path: "escape_dir/secret.txt"},
		{name: "broken symlink", path: "broken_link.in"},
	}

	for _, tc := range rejected {
		t.Run(tc.name, func(t *testing.T) {
			if resolved, err := store.ResolveInputPath(tc.path); err == nil {
				t.Fatalf("ResolveInputPath(%q) succeeded (%q), want error", tc.path, resolved)
			}
		})
	}
}

func TestStore_ResolveOutputDir(t *testing.T) {
	root := t.TempDir()
	outside := t.TempDir()

	store, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}

	// Valid normalizations under /data/staging/<job_id>/
	validCases := []struct {
		name      string
		jobID     string
		outputDir string
		wantRel   string
	}{
		{name: "empty outputDir defaults to jobID", jobID: "job-1", outputDir: "", wantRel: "job-1"},
		{name: "exact jobID", jobID: "job-1", outputDir: "job-1", wantRel: "job-1"},
		{name: "jobID prefixed subpath", jobID: "job-1", outputDir: "job-1/out", wantRel: "job-1/out"},
		{name: "jobID prefixed with trailing slash", jobID: "job-1", outputDir: "job-1/out/", wantRel: "job-1/out"},
		{name: "relative subpath nested under jobID", jobID: "job-1", outputDir: "out/run1", wantRel: "job-1/out/run1"},
	}

	for _, tc := range validCases {
		t.Run(tc.name, func(t *testing.T) {
			absDir, relDir, err := store.ResolveOutputDir(tc.jobID, tc.outputDir)
			if err != nil {
				t.Fatalf("ResolveOutputDir(%q, %q) error: %v", tc.jobID, tc.outputDir, err)
			}
			if relDir != tc.wantRel {
				t.Fatalf("relDir = %q, want %q", relDir, tc.wantRel)
			}
			if !strings.HasSuffix(filepath.ToSlash(absDir), "/"+tc.wantRel) {
				t.Fatalf("absDir = %q does not end with /%s", absDir, tc.wantRel)
			}
		})
	}

	// Setup symlinks and non-directory collisions for rejection tests.
	if err := os.MkdirAll(filepath.Join(root, "job-sym"), 0o755); err != nil {
		t.Fatalf("mkdir job-sym: %v", err)
	}
	if err := os.MkdirAll(filepath.Join(root, "other-job"), 0o755); err != nil {
		t.Fatalf("mkdir other-job: %v", err)
	}
	if err := os.Symlink(outside, filepath.Join(root, "job-root-link")); err != nil {
		t.Fatalf("symlink job root: %v", err)
	}
	if err := os.Symlink(outside, filepath.Join(root, "job-sym", "escape-out")); err != nil {
		t.Fatalf("symlink escape-out: %v", err)
	}
	if err := os.Symlink(filepath.Join(root, "other-job"), filepath.Join(root, "job-sym", "cross-job")); err != nil {
		t.Fatalf("symlink cross-job: %v", err)
	}
	if err := os.Symlink(filepath.Join(outside, "missing"), filepath.Join(root, "job-sym", "broken")); err != nil {
		t.Fatalf("symlink broken: %v", err)
	}
	if err := os.WriteFile(filepath.Join(root, "job-sym", "plain-file"), []byte("x"), 0o644); err != nil {
		t.Fatalf("write plain-file: %v", err)
	}

	rejected := []struct {
		name      string
		jobID     string
		outputDir string
	}{
		{name: "empty jobID", jobID: "", outputDir: "out"},
		{name: "jobID traversal", jobID: "../evil", outputDir: "out"},
		{name: "jobID slash", jobID: "a/b", outputDir: "out"},
		{name: "jobID backslash", jobID: `a\b`, outputDir: "out"},
		{name: "jobID null byte", jobID: "a\x00b", outputDir: "out"},
		{name: "outputDir traversal", jobID: "job-1", outputDir: "../other-job"},
		{name: "outputDir mid traversal", jobID: "job-1", outputDir: "job-1/../other-job"},
		{name: "outputDir dot", jobID: "job-1", outputDir: "."},
		{name: "outputDir dot segment", jobID: "job-1", outputDir: "job-1/./out"},
		{name: "outputDir absolute", jobID: "job-1", outputDir: "/tmp/out"},
		{name: "outputDir root slash", jobID: "job-1", outputDir: "/"},
		{name: "outputDir backslash", jobID: "job-1", outputDir: `out\sub`},
		{name: "outputDir null byte", jobID: "job-1", outputDir: "out\x00sub"},
		{name: "outputDir double slash", jobID: "job-1", outputDir: "job-1//out"},
		{name: "job dir is symlink", jobID: "job-root-link", outputDir: ""},
		{name: "symlink escapes staging root", jobID: "job-sym", outputDir: "escape-out"},
		{name: "nested under escaping symlink", jobID: "job-sym", outputDir: "job-sym/escape-out/deep"},
		{name: "symlink escapes job dir to sibling job", jobID: "job-sym", outputDir: "cross-job"},
		{name: "broken symlink", jobID: "job-sym", outputDir: "broken"},
		{name: "regular file component", jobID: "job-sym", outputDir: "plain-file/sub"},
	}

	for _, tc := range rejected {
		t.Run(tc.name, func(t *testing.T) {
			if absDir, relDir, err := store.ResolveOutputDir(tc.jobID, tc.outputDir); err == nil {
				t.Fatalf("ResolveOutputDir(%q, %q) succeeded (%q, %q), want error", tc.jobID, tc.outputDir, absDir, relDir)
			}
		})
	}
}

func TestStore_WriteAtomic_AndSHA256(t *testing.T) {
	root := t.TempDir()
	outside := t.TempDir()

	store, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}

	absDir, relDir, err := store.ResolveOutputDir("job-atomic", "job-atomic/outputs")
	if err != nil {
		t.Fatalf("ResolveOutputDir: %v", err)
	}

	payload := bytes.Repeat([]byte("batch-output-line-0123456789\n"), 4096)
	relPath, sizeBytes, gotHash, err := store.WriteAtomic(absDir, relDir, "case01.out", payload)
	if err != nil {
		t.Fatalf("WriteAtomic: %v", err)
	}
	if relPath != "job-atomic/outputs/case01.out" {
		t.Fatalf("relPath = %q, want job-atomic/outputs/case01.out", relPath)
	}
	if sizeBytes != int64(len(payload)) {
		t.Fatalf("sizeBytes = %d, want %d", sizeBytes, len(payload))
	}
	wantSum := sha256.Sum256(payload)
	wantHash := hex.EncodeToString(wantSum[:])
	if gotHash != wantHash {
		t.Fatalf("sha256 = %q, want %q", gotHash, wantHash)
	}

	// Verify exact file content and no leftover .tmp-* files.
	readBack, err := os.ReadFile(filepath.Join(absDir, "case01.out"))
	if err != nil {
		t.Fatalf("ReadFile: %v", err)
	}
	if !bytes.Equal(readBack, payload) {
		t.Fatalf("file content mismatch")
	}
	entries, err := os.ReadDir(absDir)
	if err != nil {
		t.Fatalf("ReadDir: %v", err)
	}
	if len(entries) != 1 || entries[0].Name() != "case01.out" {
		t.Fatalf("unexpected files in output dir (expected only case01.out): %+v", entries)
	}

	// Overwriting atomically replaces existing file cleanly.
	updated := []byte("updated-output\n")
	_, size2, hash2, err := store.WriteAtomic(absDir, relDir, "case01.out", updated)
	if err != nil {
		t.Fatalf("WriteAtomic overwrite: %v", err)
	}
	wantSum2 := sha256.Sum256(updated)
	if size2 != int64(len(updated)) || hash2 != hex.EncodeToString(wantSum2[:]) {
		t.Fatalf("overwrite metadata mismatch: size=%d hash=%s", size2, hash2)
	}

	// Bad filenames & escaping absDir must be rejected.
	for _, badName := range []string{"", ".", "..", "../escape.out", "sub/file.out", `sub\file.out`, "a\x00b.out"} {
		if _, _, _, err := store.WriteAtomic(absDir, relDir, badName, []byte("x")); err == nil {
			t.Fatalf("WriteAtomic accepted bad filename %q", badName)
		}
	}
	if _, _, _, err := store.WriteAtomic(outside, "job-atomic", "case02.out", []byte("x")); err == nil {
		t.Fatalf("WriteAtomic accepted absDir outside staging root")
	}
}
