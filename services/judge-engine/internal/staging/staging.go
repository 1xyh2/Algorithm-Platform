package staging

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"strings"
)

type Store struct {
	root string
}

func NewStore(root string) (*Store, error) {
	if strings.TrimSpace(root) == "" {
		return nil, errors.New("staging root is required")
	}
	if strings.ContainsRune(root, 0) {
		return nil, errors.New("staging root contains null byte")
	}
	absRoot, err := filepath.Abs(filepath.Clean(root))
	if err != nil {
		return nil, fmt.Errorf("resolve staging root: %w", err)
	}
	return &Store{root: absRoot}, nil
}

func (s *Store) Root() string {
	return s.root
}

func ValidateSegment(name string) error {
	if strings.TrimSpace(name) == "" {
		return errors.New("path segment cannot be empty")
	}
	if strings.TrimSpace(name) != name {
		return fmt.Errorf("path segment %q cannot have leading or trailing whitespace", name)
	}
	if name == "." || name == ".." || strings.Contains(name, "..") {
		return fmt.Errorf("path segment %q contains forbidden traversal", name)
	}
	if strings.ContainsAny(name, "/\\\x00") {
		return fmt.Errorf("path segment %q contains forbidden separator or null byte", name)
	}
	return nil
}

func splitRelativePath(raw string, allowTrailingSlash bool) ([]string, error) {
	if raw == "" {
		return nil, errors.New("path cannot be empty")
	}
	if strings.ContainsRune(raw, 0) {
		return nil, errors.New("path contains null byte")
	}
	if strings.ContainsRune(raw, '\\') {
		return nil, errors.New("path contains backslash")
	}
	if strings.HasPrefix(raw, "/") || filepath.IsAbs(raw) {
		return nil, fmt.Errorf("absolute path %q is not allowed", raw)
	}

	normalized := raw
	if allowTrailingSlash {
		normalized = strings.TrimRight(normalized, "/")
		if normalized == "" {
			return nil, fmt.Errorf("invalid relative path %q", raw)
		}
	}

	parts := strings.Split(normalized, "/")
	for _, seg := range parts {
		if seg == "" {
			return nil, fmt.Errorf("path %q contains empty segment", raw)
		}
		if seg == "." || seg == ".." {
			return nil, fmt.Errorf("path %q contains forbidden segment %q", raw, seg)
		}
	}
	return parts, nil
}

func (s *Store) canonicalRoot() (string, error) {
	info, err := os.Stat(s.root)
	if err != nil {
		return "", fmt.Errorf("staging root unavailable: %w", err)
	}
	if !info.IsDir() {
		return "", fmt.Errorf("staging root %q is not a directory", s.root)
	}
	canon, err := filepath.EvalSymlinks(s.root)
	if err != nil {
		return "", fmt.Errorf("resolve staging root symlinks: %w", err)
	}
	return filepath.Clean(canon), nil
}

func isWithinDir(base, target string, allowEqual bool) bool {
	rel, err := filepath.Rel(base, target)
	if err != nil {
		return false
	}
	if rel == "." {
		return allowEqual
	}
	if rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) || filepath.IsAbs(rel) {
		return false
	}
	return true
}

func (s *Store) ResolveInputPath(stagingPath string) (string, error) {
	parts, err := splitRelativePath(stagingPath, false)
	if err != nil {
		return "", fmt.Errorf("invalid staging_path: %w", err)
	}

	canonRoot, err := s.canonicalRoot()
	if err != nil {
		return "", err
	}

	candidate := filepath.Join(append([]string{canonRoot}, parts...)...)
	if !isWithinDir(canonRoot, candidate, false) {
		return "", fmt.Errorf("staging_path %q escapes staging root", stagingPath)
	}

	resolved, err := filepath.EvalSymlinks(candidate)
	if err != nil {
		return "", fmt.Errorf("resolve staging_path %q: %w", stagingPath, err)
	}
	resolved = filepath.Clean(resolved)
	if !isWithinDir(canonRoot, resolved, false) {
		return "", fmt.Errorf("staging_path %q escapes staging root via symlink", stagingPath)
	}

	info, err := os.Stat(resolved)
	if err != nil {
		return "", fmt.Errorf("stat staging_path %q: %w", stagingPath, err)
	}
	if !info.Mode().IsRegular() {
		return "", fmt.Errorf("staging_path %q is not a regular file", stagingPath)
	}
	return resolved, nil
}

func (s *Store) ReadInputFile(stagingPath string, maxBytes int64) ([]byte, error) {
	resolved, err := s.ResolveInputPath(stagingPath)
	if err != nil {
		return nil, err
	}

	f, err := os.Open(resolved)
	if err != nil {
		return nil, fmt.Errorf("open staging_path %q: %w", stagingPath, err)
	}
	defer f.Close()

	info, err := f.Stat()
	if err != nil {
		return nil, fmt.Errorf("stat open staging_path %q: %w", stagingPath, err)
	}
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("staging_path %q is not a regular file", stagingPath)
	}
	if maxBytes > 0 && info.Size() > maxBytes {
		return nil, fmt.Errorf("staging_path %q exceeds max size (%d > %d bytes)", stagingPath, info.Size(), maxBytes)
	}

	if maxBytes > 0 {
		data, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
		if err != nil {
			return nil, fmt.Errorf("read staging_path %q: %w", stagingPath, err)
		}
		if int64(len(data)) > maxBytes {
			return nil, fmt.Errorf("staging_path %q exceeds max size (%d bytes)", stagingPath, maxBytes)
		}
		return data, nil
	}

	data, err := io.ReadAll(f)
	if err != nil {
		return nil, fmt.Errorf("read staging_path %q: %w", stagingPath, err)
	}
	return data, nil
}

func (s *Store) ResolveOutputDir(jobID, outputDir string) (absDir string, relDir string, err error) {
	if err := ValidateSegment(jobID); err != nil {
		return "", "", fmt.Errorf("invalid job_id: %w", err)
	}

	canonRoot, err := s.canonicalRoot()
	if err != nil {
		return "", "", err
	}

	var relParts []string
	if outputDir == "" {
		relParts = []string{jobID}
	} else {
		parts, err := splitRelativePath(outputDir, true)
		if err != nil {
			return "", "", fmt.Errorf("invalid output_dir: %w", err)
		}
		if parts[0] == jobID {
			relParts = parts
		} else {
			relParts = append([]string{jobID}, parts...)
		}
	}

	canonJobDir := filepath.Join(canonRoot, jobID)
	cur := canonRoot
	for i, seg := range relParts {
		cur = filepath.Join(cur, seg)
		fi, lstatErr := os.Lstat(cur)
		if errors.Is(lstatErr, os.ErrNotExist) {
			break
		}
		if lstatErr != nil {
			return "", "", fmt.Errorf("inspect output_dir component %q: %w", seg, lstatErr)
		}

		if fi.Mode()&os.ModeSymlink != 0 {
			resolved, evalErr := filepath.EvalSymlinks(cur)
			if evalErr != nil {
				return "", "", fmt.Errorf("output_dir contains unresolvable symlink %q: %w", seg, evalErr)
			}
			resolved = filepath.Clean(resolved)
			if i == 0 {
				return "", "", fmt.Errorf("job staging directory %q cannot be a symlink", jobID)
			}
			if !isWithinDir(canonJobDir, resolved, true) {
				return "", "", fmt.Errorf("output_dir %q escapes job staging directory via symlink", outputDir)
			}
			targetInfo, statErr := os.Stat(resolved)
			if statErr != nil || !targetInfo.IsDir() {
				return "", "", fmt.Errorf("output_dir symlink %q does not target a directory", seg)
			}
			continue
		}

		if !fi.IsDir() {
			return "", "", fmt.Errorf("output_dir component %q is not a directory", seg)
		}
	}

	relDir = path.Join(relParts...)
	absDir = filepath.Join(append([]string{canonRoot}, relParts...)...)
	if !isWithinDir(canonJobDir, absDir, true) {
		return "", "", fmt.Errorf("output_dir %q escapes job staging directory", outputDir)
	}
	return absDir, relDir, nil
}

func (s *Store) WriteAtomic(absDir, relDir, filename string, data []byte) (relPath string, sizeBytes int64, sha256Hex string, err error) {
	if err := ValidateSegment(filename); err != nil {
		return "", 0, "", fmt.Errorf("invalid output filename: %w", err)
	}
	relParts, err := splitRelativePath(relDir, false)
	if err != nil {
		return "", 0, "", fmt.Errorf("invalid output relDir: %w", err)
	}

	canonRoot, err := s.canonicalRoot()
	if err != nil {
		return "", 0, "", err
	}

	cleanAbs := filepath.Clean(absDir)
	if !isWithinDir(canonRoot, cleanAbs, false) {
		return "", 0, "", fmt.Errorf("output directory %q is outside staging root", absDir)
	}

	// Re-verify no ancestor symlink escapes canonRoot before MkdirAll.
	relToRoot, err := filepath.Rel(canonRoot, cleanAbs)
	if err != nil {
		return "", 0, "", fmt.Errorf("invalid output directory: %w", err)
	}
	cur := canonRoot
	for _, seg := range strings.Split(filepath.ToSlash(relToRoot), "/") {
		cur = filepath.Join(cur, seg)
		fi, lstatErr := os.Lstat(cur)
		if errors.Is(lstatErr, os.ErrNotExist) {
			break
		}
		if lstatErr != nil {
			return "", 0, "", fmt.Errorf("inspect output directory: %w", lstatErr)
		}
		if fi.Mode()&os.ModeSymlink != 0 {
			resolved, evalErr := filepath.EvalSymlinks(cur)
			if evalErr != nil {
				return "", 0, "", fmt.Errorf("unresolvable symlink in output directory: %w", evalErr)
			}
			if !isWithinDir(canonRoot, filepath.Clean(resolved), false) {
				return "", 0, "", fmt.Errorf("output directory escapes staging root via symlink")
			}
		} else if !fi.IsDir() {
			return "", 0, "", fmt.Errorf("output directory ancestor %q is not a directory", seg)
		}
	}

	if err := os.MkdirAll(cleanAbs, 0o755); err != nil {
		return "", 0, "", fmt.Errorf("create staging output directory: %w", err)
	}

	resolvedDir, err := filepath.EvalSymlinks(cleanAbs)
	if err != nil {
		return "", 0, "", fmt.Errorf("verify staging output directory: %w", err)
	}
	resolvedDir = filepath.Clean(resolvedDir)
	if !isWithinDir(canonRoot, resolvedDir, false) {
		return "", 0, "", fmt.Errorf("resolved output directory escapes staging root")
	}

	tmp, err := os.CreateTemp(resolvedDir, ".tmp-*")
	if err != nil {
		return "", 0, "", fmt.Errorf("create temp staging file: %w", err)
	}
	tmpPath := tmp.Name()
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.Remove(tmpPath)
		}
	}()

	sum := sha256.Sum256(data)
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return "", 0, "", fmt.Errorf("write staging temp file: %w", err)
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		return "", 0, "", fmt.Errorf("sync staging temp file: %w", err)
	}
	if err := tmp.Chmod(0o644); err != nil {
		_ = tmp.Close()
		return "", 0, "", fmt.Errorf("chmod staging temp file: %w", err)
	}
	if err := tmp.Close(); err != nil {
		return "", 0, "", fmt.Errorf("close staging temp file: %w", err)
	}

	finalPath := filepath.Join(resolvedDir, filename)
	if err := os.Rename(tmpPath, finalPath); err != nil {
		return "", 0, "", fmt.Errorf("rename staging file into place: %w", err)
	}
	cleanupTmp = false

	relPath = path.Join(append(relParts, filename)...)
	return relPath, int64(len(data)), hex.EncodeToString(sum[:]), nil
}
