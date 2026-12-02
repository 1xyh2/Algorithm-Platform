package staging

import (
	"crypto/rand"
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

	root, err := os.OpenRoot(canonRoot)
	if err != nil {
		return "", fmt.Errorf("open staging root: %w", err)
	}
	defer root.Close()

	relPath := filepath.Join(parts...)
	info, err := root.Stat(relPath)
	if err != nil {
		return "", fmt.Errorf("resolve staging_path %q: %w", stagingPath, err)
	}
	if !info.Mode().IsRegular() {
		return "", fmt.Errorf("staging_path %q is not a regular file", stagingPath)
	}

	resolved, err := filepath.EvalSymlinks(filepath.Join(canonRoot, relPath))
	if err != nil {
		return "", fmt.Errorf("resolve staging_path %q: %w", stagingPath, err)
	}
	resolved = filepath.Clean(resolved)
	if !isWithinDir(canonRoot, resolved, false) {
		return "", fmt.Errorf("staging_path %q escapes staging root via symlink", stagingPath)
	}
	return resolved, nil
}

func (s *Store) ReadInputFile(stagingPath string, maxBytes int64) ([]byte, error) {
	parts, err := splitRelativePath(stagingPath, false)
	if err != nil {
		return nil, fmt.Errorf("invalid staging_path: %w", err)
	}

	canonRoot, err := s.canonicalRoot()
	if err != nil {
		return nil, err
	}

	root, err := os.OpenRoot(canonRoot)
	if err != nil {
		return nil, fmt.Errorf("open staging root: %w", err)
	}
	defer root.Close()

	relPath := filepath.Join(parts...)
	f, err := root.Open(relPath)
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
			if i == 0 {
				return "", "", fmt.Errorf("job staging directory %q cannot be a symlink", jobID)
			}
			linkTarget, readErr := os.Readlink(cur)
			if readErr != nil {
				return "", "", fmt.Errorf("read output_dir symlink %q: %w", seg, readErr)
			}
			if filepath.IsAbs(linkTarget) {
				return "", "", fmt.Errorf("output_dir %q cannot contain absolute symlink %q", outputDir, seg)
			}
			resolved, evalErr := filepath.EvalSymlinks(cur)
			if evalErr != nil {
				return "", "", fmt.Errorf("output_dir contains unresolvable symlink %q: %w", seg, evalErr)
			}
			resolved = filepath.Clean(resolved)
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
	jobID := relParts[0]
	if err := ValidateSegment(jobID); err != nil {
		return "", 0, "", fmt.Errorf("invalid output job_id: %w", err)
	}

	canonRoot, err := s.canonicalRoot()
	if err != nil {
		return "", 0, "", err
	}

	cleanAbs := filepath.Clean(absDir)
	expectedCanonAbs := filepath.Join(append([]string{canonRoot}, relParts...)...)
	expectedRawAbs := filepath.Join(append([]string{s.root}, relParts...)...)
	if cleanAbs != expectedCanonAbs && cleanAbs != expectedRawAbs {
		return "", 0, "", fmt.Errorf("output directory %q does not match staging path %q", absDir, relDir)
	}
	canonJobDir := filepath.Join(canonRoot, jobID)
	if !isWithinDir(canonJobDir, expectedCanonAbs, true) {
		return "", 0, "", fmt.Errorf("output directory %q is outside job staging directory %q", absDir, jobID)
	}

	stagingRoot, err := os.OpenRoot(canonRoot)
	if err != nil {
		return "", 0, "", fmt.Errorf("open staging root: %w", err)
	}
	defer stagingRoot.Close()

	jobRoot, err := openOrCreateJobRoot(stagingRoot, jobID)
	if err != nil {
		return "", 0, "", err
	}
	defer jobRoot.Close()

	targetRoot := jobRoot
	if len(relParts) > 1 {
		subRel := filepath.Join(relParts[1:]...)
		if err := jobRoot.MkdirAll(subRel, 0o755); err != nil {
			return "", 0, "", fmt.Errorf("create staging output directory: %w", err)
		}
		subRoot, err := jobRoot.OpenRoot(subRel)
		if err != nil {
			return "", 0, "", fmt.Errorf("open staging output directory: %w", err)
		}
		defer subRoot.Close()
		targetRoot = subRoot
	}

	if err := rejectSymlinkOrNonRegular(targetRoot, filename); err != nil {
		return "", 0, "", err
	}

	tmp, tmpName, err := createTempInRoot(targetRoot, ".tmp-")
	if err != nil {
		return "", 0, "", fmt.Errorf("create temp staging file: %w", err)
	}
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = targetRoot.Remove(tmpName)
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

	// Re-check target immediately before rename so an existing symlink at
	// <case_id>.out is rejected rather than silently overwritten.
	if err := rejectSymlinkOrNonRegular(targetRoot, filename); err != nil {
		return "", 0, "", err
	}

	if err := targetRoot.Rename(tmpName, filename); err != nil {
		return "", 0, "", fmt.Errorf("rename staging file into place: %w", err)
	}
	cleanupTmp = false

	relPath = path.Join(append(relParts, filename)...)
	return relPath, int64(len(data)), hex.EncodeToString(sum[:]), nil
}

func openOrCreateJobRoot(stagingRoot *os.Root, jobID string) (*os.Root, error) {
	fi, err := stagingRoot.Lstat(jobID)
	if errors.Is(err, os.ErrNotExist) {
		if mkErr := stagingRoot.Mkdir(jobID, 0o755); mkErr != nil && !errors.Is(mkErr, os.ErrExist) {
			return nil, fmt.Errorf("create job staging directory %q: %w", jobID, mkErr)
		}
		fi, err = stagingRoot.Lstat(jobID)
	}
	if err != nil {
		return nil, fmt.Errorf("inspect job staging directory %q: %w", jobID, err)
	}
	if fi.Mode()&os.ModeSymlink != 0 {
		return nil, fmt.Errorf("job staging directory %q cannot be a symlink", jobID)
	}
	if !fi.IsDir() {
		return nil, fmt.Errorf("job staging directory %q is not a directory", jobID)
	}

	jobRoot, err := stagingRoot.OpenRoot(jobID)
	if err != nil {
		return nil, fmt.Errorf("open job staging directory %q: %w", jobID, err)
	}
	openedInfo, err := jobRoot.Stat(".")
	if err != nil {
		_ = jobRoot.Close()
		return nil, fmt.Errorf("stat opened job staging directory %q: %w", jobID, err)
	}
	if !os.SameFile(fi, openedInfo) {
		_ = jobRoot.Close()
		return nil, fmt.Errorf("job staging directory %q changed concurrently during open", jobID)
	}
	return jobRoot, nil
}

func rejectSymlinkOrNonRegular(dirRoot *os.Root, filename string) error {
	fi, err := dirRoot.Lstat(filename)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("inspect output target %q: %w", filename, err)
	}
	if fi.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("output target %q cannot be a symlink", filename)
	}
	if !fi.Mode().IsRegular() {
		return fmt.Errorf("output target %q is not a regular file", filename)
	}
	return nil
}

func createTempInRoot(dirRoot *os.Root, prefix string) (*os.File, string, error) {
	var buf [8]byte
	for i := 0; i < 16; i++ {
		if _, err := rand.Read(buf[:]); err != nil {
			return nil, "", err
		}
		name := prefix + hex.EncodeToString(buf[:])
		f, err := dirRoot.OpenFile(name, os.O_RDWR|os.O_CREATE|os.O_EXCL, 0o600)
		if err == nil {
			return f, name, nil
		}
		if !errors.Is(err, os.ErrExist) {
			return nil, "", err
		}
	}
	return nil, "", errors.New("exhausted attempts to create unique temp staging file")
}
