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

	if err := os.Symlink("inputs/001.in", filepath.Join(root, "internal_link.in")); err != nil {
		t.Fatalf("symlink internal: %v", err)
	}
	if err := os.Symlink(validFile, filepath.Join(root, "abs_internal_link.in")); err != nil {
		t.Fatalf("symlink abs internal: %v", err)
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
		t.Fatalf("ResolveInputPath internal relative symlink: %v", err)
	}
	if gotInternal != got {
		t.Fatalf("internal symlink resolved to %q, want %q", gotInternal, got)
	}
	dataInternal, err := store.ReadInputFile("internal_link.in", 1024)
	if err != nil || string(dataInternal) != "1 2\n" {
		t.Fatalf("ReadInputFile internal relative symlink = (%q, %v), want (%q, nil)", string(dataInternal), err, "1 2\n")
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
		{name: "absolute internal symlink", path: "abs_internal_link.in"},
		{name: "escaping file symlink", path: "escape_file.in"},
		{name: "escaping dir symlink", path: "escape_dir/secret.txt"},
		{name: "broken symlink", path: "broken_link.in"},
	}

	for _, tc := range rejected {
		t.Run(tc.name, func(t *testing.T) {
			if resolved, err := store.ResolveInputPath(tc.path); err == nil {
				t.Fatalf("ResolveInputPath(%q) succeeded (%q), want error", tc.path, resolved)
			}
			if _, err := store.ReadInputFile(tc.path, 1024); err == nil {
				t.Fatalf("ReadInputFile(%q) succeeded, want error", tc.path)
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

func TestStore_WriteAtomic_RejectsTargetSymlinkAndCrossJobOutputDir(t *testing.T) {
	root := t.TempDir()
	outside := t.TempDir()

	store, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}

	jobDir := filepath.Join(root, "job-a")
	outDir := filepath.Join(jobDir, "out")
	otherJobDir := filepath.Join(root, "other-job")
	if err := os.MkdirAll(outDir, 0o755); err != nil {
		t.Fatalf("mkdir outDir: %v", err)
	}
	if err := os.MkdirAll(otherJobDir, 0o755); err != nil {
		t.Fatalf("mkdir otherJobDir: %v", err)
	}

	outsideVictim := filepath.Join(outside, "victim.txt")
	if err := os.WriteFile(outsideVictim, []byte("untouched-outside"), 0o644); err != nil {
		t.Fatalf("write outsideVictim: %v", err)
	}
	otherJobVictim := filepath.Join(otherJobDir, "victim.out")
	if err := os.WriteFile(otherJobVictim, []byte("untouched-other-job"), 0o644); err != nil {
		t.Fatalf("write otherJobVictim: %v", err)
	}
	sameJobFile := filepath.Join(outDir, "legit.out")
	if err := os.WriteFile(sameJobFile, []byte("untouched-same-job"), 0o644); err != nil {
		t.Fatalf("write sameJobFile: %v", err)
	}

	// (a) Target <case_id>.out already being a symlink must be rejected instead of overwritten by rename.
	symlinkTargets := []struct {
		name     string
		filename string
		target   string
	}{
		{name: "symlink to outside file", filename: "c_outside.out", target: outsideVictim},
		{name: "symlink to other job file", filename: "c_other_job.out", target: filepath.Join("..", "..", "other-job", "victim.out")},
		{name: "symlink to same job file", filename: "c_same_job.out", target: "legit.out"},
		{name: "dangling symlink", filename: "c_dangling.out", target: "does-not-exist.out"},
	}

	absOutDir, relOutDir, err := store.ResolveOutputDir("job-a", "job-a/out")
	if err != nil {
		t.Fatalf("ResolveOutputDir: %v", err)
	}
	for _, tc := range symlinkTargets {
		t.Run(tc.name, func(t *testing.T) {
			linkPath := filepath.Join(outDir, tc.filename)
			if err := os.Symlink(tc.target, linkPath); err != nil {
				t.Fatalf("create target symlink: %v", err)
			}
			if _, _, _, err := store.WriteAtomic(absOutDir, relOutDir, tc.filename, []byte("pwned")); err == nil {
				t.Fatalf("WriteAtomic(%q) succeeded on existing symlink, want error", tc.filename)
			}
			fi, lstatErr := os.Lstat(linkPath)
			if lstatErr != nil || fi.Mode()&os.ModeSymlink == 0 {
				t.Fatalf("existing symlink %q was modified or removed (err=%v mode=%v)", tc.filename, lstatErr, fi.Mode())
			}
		})
	}

	// Verify victims and directory cleanliness (no leftover .tmp-* files).
	if got, _ := os.ReadFile(outsideVictim); string(got) != "untouched-outside" {
		t.Fatalf("outside victim modified: %q", string(got))
	}
	if got, _ := os.ReadFile(otherJobVictim); string(got) != "untouched-other-job" {
		t.Fatalf("other-job victim modified: %q", string(got))
	}
	entries, err := os.ReadDir(outDir)
	if err != nil {
		t.Fatalf("ReadDir outDir: %v", err)
	}
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".tmp-") {
			t.Fatalf("found leaked temp file %q after rejected WriteAtomic", e.Name())
		}
	}

	// (b) output_dir symlink pointing to another <other_job_id> directory must be rejected
	// by both ResolveOutputDir and WriteAtomic (job-dir containment).
	crossRelLink := filepath.Join(jobDir, "cross-rel")
	if err := os.Symlink(filepath.Join("..", "other-job"), crossRelLink); err != nil {
		t.Fatalf("symlink cross-rel: %v", err)
	}
	crossAbsLink := filepath.Join(jobDir, "cross-abs")
	if err := os.Symlink(otherJobDir, crossAbsLink); err != nil {
		t.Fatalf("symlink cross-abs: %v", err)
	}
	jobRootCrossLink := filepath.Join(root, "job-alias")
	if err := os.Symlink("other-job", jobRootCrossLink); err != nil {
		t.Fatalf("symlink job-alias: %v", err)
	}

	crossCases := []struct {
		name      string
		jobID     string
		outputDir string
		absDir    string
		relDir    string
	}{
		{
			name:      "relative output_dir symlink to other job",
			jobID:     "job-a",
			outputDir: "job-a/cross-rel",
			absDir:    crossRelLink,
			relDir:    "job-a/cross-rel",
		},
		{
			name:      "nested under relative output_dir symlink to other job",
			jobID:     "job-a",
			outputDir: "job-a/cross-rel/nested",
			absDir:    filepath.Join(crossRelLink, "nested"),
			relDir:    "job-a/cross-rel/nested",
		},
		{
			name:      "absolute output_dir symlink to other job",
			jobID:     "job-a",
			outputDir: "job-a/cross-abs",
			absDir:    crossAbsLink,
			relDir:    "job-a/cross-abs",
		},
		{
			name:      "job dir itself is symlink to other job",
			jobID:     "job-alias",
			outputDir: "job-alias",
			absDir:    jobRootCrossLink,
			relDir:    "job-alias",
		},
	}

	for _, tc := range crossCases {
		t.Run(tc.name, func(t *testing.T) {
			if absDir, relDir, err := store.ResolveOutputDir(tc.jobID, tc.outputDir); err == nil {
				t.Fatalf("ResolveOutputDir(%q, %q) succeeded (%q, %q), want error", tc.jobID, tc.outputDir, absDir, relDir)
			}
			if _, _, _, err := store.WriteAtomic(tc.absDir, tc.relDir, "escape.out", []byte("cross-job-write")); err == nil {
				t.Fatalf("WriteAtomic(%q, %q) succeeded across job boundary, want error", tc.absDir, tc.relDir)
			}
			if _, err := os.Lstat(filepath.Join(otherJobDir, "escape.out")); err == nil {
				t.Fatalf("WriteAtomic wrote escape.out into other-job directory!")
			}
			if _, err := os.Lstat(filepath.Join(otherJobDir, "nested")); err == nil {
				t.Fatalf("WriteAtomic created nested directory inside other-job!")
			}
		})
	}
}
