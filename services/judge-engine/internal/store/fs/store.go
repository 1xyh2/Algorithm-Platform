package fs

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"strings"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store"
)

const (
	DefaultRootDir   = "/data/testcases"
	maxManifestBytes = 16 << 20 // 16 MiB
	defaultSPJRel    = "spj/checker.cpp"
)

type ErrorKind string

const (
	ErrKindInvalidPath      ErrorKind = "invalid_path"
	ErrKindNotFound         ErrorKind = "not_found"
	ErrKindInvalidManifest  ErrorKind = "invalid_manifest"
	ErrKindChecksumMismatch ErrorKind = "checksum_mismatch"
	ErrKindIO               ErrorKind = "io_error"
)

var (
	ErrInvalidPath      = errors.New("invalid bundle path")
	ErrNotFound         = errors.New("test bundle or file not found")
	ErrInvalidManifest  = errors.New("invalid test bundle manifest")
	ErrChecksumMismatch = errors.New("test bundle checksum mismatch")
	ErrIO               = errors.New("test bundle I/O error")
)

type BundleError struct {
	Kind    ErrorKind
	Field   string
	Message string
	Err     error
}

func (e *BundleError) Error() string {
	var b strings.Builder
	b.WriteString(string(e.Kind))
	if e.Field != "" {
		b.WriteString(" (")
		b.WriteString(e.Field)
		b.WriteString(")")
	}
	if e.Message != "" {
		b.WriteString(": ")
		b.WriteString(e.Message)
	}
	if e.Err != nil {
		b.WriteString(": ")
		b.WriteString(e.Err.Error())
	}
	return b.String()
}

func (e *BundleError) Unwrap() error {
	return e.Err
}

func (e *BundleError) Is(target error) bool {
	switch e.Kind {
	case ErrKindInvalidPath:
		return target == ErrInvalidPath
	case ErrKindNotFound:
		return target == ErrNotFound
	case ErrKindInvalidManifest:
		return target == ErrInvalidManifest
	case ErrKindChecksumMismatch:
		return target == ErrChecksumMismatch
	case ErrKindIO:
		return target == ErrIO
	default:
		return false
	}
}

type Store struct {
	rootDir string
}

var _ store.TestCaseStore = (*Store)(nil)

func New(rootDir string) (*Store, error) {
	if strings.TrimSpace(rootDir) == "" {
		rootDir = DefaultRootDir
	}
	if strings.ContainsRune(rootDir, 0) {
		return nil, &BundleError{
			Kind:    ErrKindInvalidPath,
			Field:   "root_dir",
			Message: "contains null byte",
		}
	}
	absRoot, err := filepath.Abs(rootDir)
	if err != nil {
		return nil, &BundleError{
			Kind:    ErrKindInvalidPath,
			Field:   "root_dir",
			Message: "cannot resolve absolute root path",
			Err:     err,
		}
	}
	return &Store{rootDir: filepath.Clean(absRoot)}, nil
}

type manifestJSON struct {
	SchemaVersion string                `json:"schema_version"`
	Cases         []manifestCaseJSON    `json:"cases"`
	Subtasks      []manifestSubtaskJSON `json:"subtasks,omitempty"`
	Checker       *contract.CheckerSpec `json:"checker,omitempty"`
}

type manifestCaseJSON struct {
	CaseID       string   `json:"case_id"`
	SubtaskID    string   `json:"subtask_id,omitempty"`
	InputFile    string   `json:"input_file"`
	OutputFile   string   `json:"output_file"`
	Weight       *float64 `json:"weight,omitempty"`
	InputSHA256  string   `json:"input_sha256,omitempty"`
	OutputSHA256 string   `json:"output_sha256,omitempty"`
}

type manifestSubtaskJSON struct {
	SubtaskID string  `json:"subtask_id"`
	MaxScore  float64 `json:"max_score"`
}

func (s *Store) LoadBundle(ctx context.Context, ref contract.TestBundleRef) (*store.TestBundle, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if err := validateSegment("bundle_id", ref.BundleID); err != nil {
		return nil, err
	}
	if err := validateSegment("version", ref.Version); err != nil {
		return nil, err
	}

	realRoot, err := filepath.EvalSymlinks(s.rootDir)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, &BundleError{Kind: ErrKindNotFound, Field: "root_dir", Message: "testcases root does not exist", Err: err}
		}
		return nil, &BundleError{Kind: ErrKindIO, Field: "root_dir", Message: "resolve testcases root", Err: err}
	}
	rootInfo, err := os.Stat(realRoot)
	if err != nil {
		return nil, &BundleError{Kind: ErrKindIO, Field: "root_dir", Message: "stat testcases root", Err: err}
	}
	if !rootInfo.IsDir() {
		return nil, &BundleError{Kind: ErrKindInvalidPath, Field: "root_dir", Message: "testcases root is not a directory"}
	}

	expectedBundleParent := filepath.Join(realRoot, ref.BundleID)
	realBundleParent, err := resolveDirectDir(expectedBundleParent, "bundle_id")
	if err != nil {
		return nil, err
	}

	expectedBundleDir := filepath.Join(realBundleParent, ref.Version)
	realBundleDir, err := resolveDirectDir(expectedBundleDir, "version")
	if err != nil {
		return nil, err
	}

	realManifest, _, err := resolveBundleFile(realBundleDir, "manifest", "manifest.json")
	if err != nil {
		return nil, err
	}
	manifestBytes, err := readBoundedFile(realManifest, maxManifestBytes)
	if err != nil {
		return nil, err
	}

	var manifest manifestJSON
	if err := json.Unmarshal(manifestBytes, &manifest); err != nil {
		return nil, &BundleError{
			Kind:    ErrKindInvalidManifest,
			Field:   "manifest.json",
			Message: "invalid JSON",
			Err:     err,
		}
	}

	if manifest.SchemaVersion != "" && manifest.SchemaVersion != contract.SchemaVersionV1 {
		return nil, &BundleError{
			Kind:    ErrKindInvalidManifest,
			Field:   "schema_version",
			Message: fmt.Sprintf("unsupported manifest schema_version %q (want %q)", manifest.SchemaVersion, contract.SchemaVersionV1),
		}
	}
	if len(manifest.Cases) == 0 {
		return nil, &BundleError{
			Kind:    ErrKindInvalidManifest,
			Field:   "cases",
			Message: "manifest must declare at least one test case",
		}
	}

	subtasks := make([]store.Subtask, 0, len(manifest.Subtasks))
	subtaskCounts := make(map[string]int, len(manifest.Subtasks))
	for _, st := range manifest.Subtasks {
		if err := validateSegment("subtask_id", st.SubtaskID); err != nil {
			return nil, err
		}
		if _, dup := subtaskCounts[st.SubtaskID]; dup {
			return nil, &BundleError{
				Kind:    ErrKindInvalidManifest,
				Field:   "subtasks",
				Message: fmt.Sprintf("duplicate subtask_id %q", st.SubtaskID),
			}
		}
		if math.IsNaN(st.MaxScore) || math.IsInf(st.MaxScore, 0) || st.MaxScore < 0 {
			return nil, &BundleError{
				Kind:    ErrKindInvalidManifest,
				Field:   "subtasks",
				Message: fmt.Sprintf("invalid max_score %v for subtask %q", st.MaxScore, st.SubtaskID),
			}
		}
		subtaskCounts[st.SubtaskID] = 0
		subtasks = append(subtasks, store.Subtask{
			SubtaskID: st.SubtaskID,
			MaxScore:  st.MaxScore,
		})
	}

	containerBundleRoot := filepath.Join(s.rootDir, ref.BundleID, ref.Version)
	seenCases := make(map[string]struct{}, len(manifest.Cases))
	cases := make([]store.TestCase, 0, len(manifest.Cases))

	for _, mc := range manifest.Cases {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		if err := validateSegment("case_id", mc.CaseID); err != nil {
			return nil, err
		}
		if _, dup := seenCases[mc.CaseID]; dup {
			return nil, &BundleError{
				Kind:    ErrKindInvalidManifest,
				Field:   "cases",
				Message: fmt.Sprintf("duplicate case_id %q", mc.CaseID),
			}
		}
		seenCases[mc.CaseID] = struct{}{}

		if len(subtasks) > 0 {
			if mc.SubtaskID == "" {
				return nil, &BundleError{
					Kind:    ErrKindInvalidManifest,
					Field:   "subtask_id",
					Message: fmt.Sprintf("case %q missing subtask_id when subtasks are declared", mc.CaseID),
				}
			}
			if _, exists := subtaskCounts[mc.SubtaskID]; !exists {
				return nil, &BundleError{
					Kind:    ErrKindInvalidManifest,
					Field:   "subtask_id",
					Message: fmt.Sprintf("case %q references unknown subtask_id %q", mc.CaseID, mc.SubtaskID),
				}
			}
			subtaskCounts[mc.SubtaskID]++
		}

		weight := 1.0
		if mc.Weight != nil {
			w := *mc.Weight
			if math.IsNaN(w) || math.IsInf(w, 0) || w < 0 || (len(subtasks) == 0 && w == 0) {
				return nil, &BundleError{
					Kind:    ErrKindInvalidManifest,
					Field:   "weight",
					Message: fmt.Sprintf("invalid weight %v for case %q", w, mc.CaseID),
				}
			}
			if w > 0 {
				weight = w
			}
		}

		realIn, relIn, err := resolveBundleFile(realBundleDir, "input_file", mc.InputFile)
		if err != nil {
			return nil, err
		}
		if mc.InputSHA256 != "" {
			if err := verifyFileSHA256(realIn, "input_sha256", mc.CaseID, mc.InputSHA256); err != nil {
				return nil, err
			}
		}

		realOut, relOut, err := resolveBundleFile(realBundleDir, "output_file", mc.OutputFile)
		if err != nil {
			return nil, err
		}
		if mc.OutputSHA256 != "" {
			if err := verifyFileSHA256(realOut, "output_sha256", mc.CaseID, mc.OutputSHA256); err != nil {
				return nil, err
			}
		}

		cases = append(cases, store.TestCase{
			CaseID:       mc.CaseID,
			SubtaskID:    mc.SubtaskID,
			InputPath:    filepath.Join(containerBundleRoot, relIn),
			OutputPath:   filepath.Join(containerBundleRoot, relOut),
			Weight:       weight,
			InputSHA256:  strings.ToLower(mc.InputSHA256),
			OutputSHA256: strings.ToLower(mc.OutputSHA256),
		})
	}

	for _, st := range subtasks {
		if subtaskCounts[st.SubtaskID] == 0 {
			return nil, &BundleError{
				Kind:    ErrKindInvalidManifest,
				Field:   "subtasks",
				Message: fmt.Sprintf("subtask %q has no test cases", st.SubtaskID),
			}
		}
	}

	var checkerCopy *contract.CheckerSpec
	var spjPath string
	if manifest.Checker != nil {
		spec := *manifest.Checker
		if spec.Mode != "" && !spec.Mode.Valid() {
			return nil, &BundleError{
				Kind:    ErrKindInvalidManifest,
				Field:   "checker.mode",
				Message: fmt.Sprintf("invalid checker mode %q", spec.Mode),
			}
		}
		if spec.Mode == contract.CheckerModeFloatTolerance {
			if math.IsNaN(spec.Eps) || math.IsInf(spec.Eps, 0) || spec.Eps <= 0 {
				return nil, &BundleError{
					Kind:    ErrKindInvalidManifest,
					Field:   "checker.eps",
					Message: fmt.Sprintf("float_tolerance eps must be finite and > 0 (got %v)", spec.Eps),
				}
			}
		}
		spjRel := spec.SPJSource
		if spjRel == "" && spec.Mode == contract.CheckerModeCustomSPJ {
			spjRel = defaultSPJRel
		}
		if spjRel != "" {
			_, relSPJ, err := resolveBundleFile(realBundleDir, "spj_source", spjRel)
			if err != nil {
				return nil, err
			}
			spjPath = filepath.Join(containerBundleRoot, relSPJ)
		}
		checkerCopy = &spec
	}

	if spjPath == "" {
		defaultSPJCandidate := filepath.Join(realBundleDir, filepath.FromSlash(defaultSPJRel))
		if _, lerr := os.Lstat(defaultSPJCandidate); lerr == nil {
			_, relSPJ, err := resolveBundleFile(realBundleDir, "spj_source", defaultSPJRel)
			if err != nil {
				return nil, err
			}
			spjPath = filepath.Join(containerBundleRoot, relSPJ)
		}
	}

	return &store.TestBundle{
		BundleID:      ref.BundleID,
		Version:       ref.Version,
		RootDir:       containerBundleRoot,
		Cases:         cases,
		Subtasks:      subtasks,
		Checker:       checkerCopy,
		SPJSourcePath: spjPath,
	}, nil
}

func validateSegment(field, seg string) error {
	if seg == "" {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not be empty"}
	}
	if strings.ContainsRune(seg, 0) {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not contain null byte"}
	}
	if strings.ContainsAny(seg, `/\`) {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not contain path separators"}
	}
	if seg == "." || seg == ".." {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not be dot segment"}
	}
	return nil
}

func validateRelativePath(field, relPath string) error {
	if relPath == "" {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not be empty"}
	}
	if strings.ContainsRune(relPath, 0) {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not contain null byte"}
	}
	if strings.ContainsRune(relPath, '\\') {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not contain backslashes"}
	}
	if strings.HasPrefix(relPath, "/") {
		return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must be relative (leading slash forbidden)"}
	}
	for _, seg := range strings.Split(relPath, "/") {
		if seg == "" {
			return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not contain empty path segments"}
		}
		if seg == "." || seg == ".." {
			return &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "must not contain dot or parent traversal segments"}
		}
	}
	return nil
}

func resolveDirectDir(expectedPath, field string) (string, error) {
	linfo, err := os.Lstat(expectedPath)
	if err != nil {
		if os.IsNotExist(err) {
			return "", &BundleError{Kind: ErrKindNotFound, Field: field, Message: "directory not found", Err: err}
		}
		return "", &BundleError{Kind: ErrKindIO, Field: field, Message: "lstat directory", Err: err}
	}
	if linfo.Mode()&os.ModeSymlink != 0 {
		return "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "symlink is not permitted for bundle directory"}
	}
	if !linfo.IsDir() {
		return "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "expected directory"}
	}
	realDir, err := filepath.EvalSymlinks(expectedPath)
	if err != nil {
		return "", &BundleError{Kind: ErrKindIO, Field: field, Message: "resolve directory", Err: err}
	}
	if realDir != expectedPath {
		return "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "directory escapes bundle root"}
	}
	return realDir, nil
}

func resolveBundleFile(realBundleDir, field, relPath string) (string, string, error) {
	if err := validateRelativePath(field, relPath); err != nil {
		return "", "", err
	}

	// Verify intermediate directories do not escape the bundle root even if the
	// target file is missing.
	parts := strings.Split(relPath, "/")
	cur := realBundleDir
	for i := 0; i < len(parts)-1; i++ {
		cur = filepath.Join(cur, parts[i])
		resolvedCur, err := filepath.EvalSymlinks(cur)
		if err != nil {
			if os.IsNotExist(err) {
				if _, lerr := os.Lstat(cur); lerr == nil {
					return "", "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "dangling symlink in path"}
				}
				return "", "", &BundleError{Kind: ErrKindNotFound, Field: field, Message: fmt.Sprintf("missing directory for %q", relPath), Err: err}
			}
			return "", "", &BundleError{Kind: ErrKindIO, Field: field, Message: fmt.Sprintf("resolve directory for %q", relPath), Err: err}
		}
		if !isStrictlyWithinDir(realBundleDir, resolvedCur) {
			return "", "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: fmt.Sprintf("path %q escapes test bundle root via symlink", relPath)}
		}
		cur = resolvedCur
	}

	candidate := filepath.Join(cur, parts[len(parts)-1])
	linfo, lerr := os.Lstat(candidate)
	if lerr != nil {
		if os.IsNotExist(lerr) {
			return "", "", &BundleError{Kind: ErrKindNotFound, Field: field, Message: fmt.Sprintf("file %q not found", relPath), Err: lerr}
		}
		return "", "", &BundleError{Kind: ErrKindIO, Field: field, Message: fmt.Sprintf("lstat %q", relPath), Err: lerr}
	}

	resolved, err := filepath.EvalSymlinks(candidate)
	if err != nil {
		if linfo.Mode()&os.ModeSymlink != 0 {
			return "", "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: fmt.Sprintf("broken or escaping symlink %q", relPath), Err: err}
		}
		if os.IsNotExist(err) {
			return "", "", &BundleError{Kind: ErrKindNotFound, Field: field, Message: fmt.Sprintf("file %q not found", relPath), Err: err}
		}
		return "", "", &BundleError{Kind: ErrKindIO, Field: field, Message: fmt.Sprintf("resolve %q", relPath), Err: err}
	}

	if !isStrictlyWithinDir(realBundleDir, resolved) {
		return "", "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: fmt.Sprintf("path %q escapes test bundle root via symlink", relPath)}
	}

	info, err := os.Stat(resolved)
	if err != nil {
		return "", "", &BundleError{Kind: ErrKindIO, Field: field, Message: fmt.Sprintf("stat %q", relPath), Err: err}
	}
	if !info.Mode().IsRegular() {
		return "", "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: fmt.Sprintf("path %q is not a regular file", relPath)}
	}

	canonicalRel, err := filepath.Rel(realBundleDir, resolved)
	if err != nil {
		return "", "", &BundleError{Kind: ErrKindInvalidPath, Field: field, Message: "compute bundle-relative path", Err: err}
	}
	return resolved, canonicalRel, nil
}

func isStrictlyWithinDir(baseDir, targetPath string) bool {
	rel, err := filepath.Rel(baseDir, targetPath)
	if err != nil {
		return false
	}
	if rel == "." || rel == ".." || filepath.IsAbs(rel) {
		return false
	}
	prefix := ".." + string(filepath.Separator)
	return !strings.HasPrefix(rel, prefix)
}

func readBoundedFile(path string, maxBytes int64) ([]byte, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, &BundleError{Kind: ErrKindIO, Field: "manifest.json", Message: "open manifest", Err: err}
	}
	defer f.Close()

	data, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if err != nil {
		return nil, &BundleError{Kind: ErrKindIO, Field: "manifest.json", Message: "read manifest", Err: err}
	}
	if int64(len(data)) > maxBytes {
		return nil, &BundleError{
			Kind:    ErrKindInvalidManifest,
			Field:   "manifest.json",
			Message: fmt.Sprintf("manifest exceeds %d bytes limit", maxBytes),
		}
	}
	return data, nil
}

func verifyFileSHA256(path, field, caseID, wantHex string) error {
	rawWant, err := hex.DecodeString(wantHex)
	if err != nil || len(rawWant) != sha256.Size {
		return &BundleError{
			Kind:    ErrKindInvalidManifest,
			Field:   field,
			Message: fmt.Sprintf("invalid sha256 hex %q for case %q", wantHex, caseID),
		}
	}

	f, err := os.Open(path)
	if err != nil {
		return &BundleError{Kind: ErrKindIO, Field: field, Message: fmt.Sprintf("open file for case %q checksum", caseID), Err: err}
	}
	defer f.Close()

	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return &BundleError{Kind: ErrKindIO, Field: field, Message: fmt.Sprintf("hash file for case %q", caseID), Err: err}
	}
	gotHex := hex.EncodeToString(h.Sum(nil))
	if gotHex != strings.ToLower(wantHex) {
		return &BundleError{
			Kind:    ErrKindChecksumMismatch,
			Field:   field,
			Message: fmt.Sprintf("case %q checksum mismatch (got %s, want %s)", caseID, gotHex, strings.ToLower(wantHex)),
		}
	}
	return nil
}
