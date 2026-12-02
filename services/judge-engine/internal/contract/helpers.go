package contract

import (
	"strings"
	"time"
	"unicode/utf8"
)

// TruncateUTF8 sanitizes invalid UTF-8 bytes into U+FFFD (matching Go's
// encoding/json behavior so JSON encoding cannot expand the string past
// maxBytes) and truncates the resulting valid UTF-8 string so its byte length
// is at most maxBytes without splitting a multi-byte rune. Returns the valid
// UTF-8 string and whether any bytes were dropped.
func TruncateUTF8(s string, maxBytes int) (string, bool) {
	if maxBytes <= 0 {
		return "", len(s) > 0
	}
	if utf8.ValidString(s) {
		if len(s) <= maxBytes {
			return s, false
		}
		cut := maxBytes
		for cut > 0 && !utf8.RuneStart(s[cut]) {
			cut--
		}
		return s[:cut], true
	}

	var b strings.Builder
	initCap := len(s)
	if initCap > maxBytes {
		initCap = maxBytes
	}
	b.Grow(initCap)

	const replLen = len("\uFFFD")
	for i := 0; i < len(s); {
		r, size := utf8.DecodeRuneInString(s[i:])
		if r == utf8.RuneError && size == 1 {
			if b.Len()+replLen > maxBytes {
				return b.String(), true
			}
			b.WriteRune(utf8.RuneError)
			i++
			continue
		}
		if b.Len()+size > maxBytes {
			return b.String(), true
		}
		b.WriteString(s[i : i+size])
		i += size
	}
	return b.String(), false
}

// ComputeRunWallLimit returns min(30s, max(2*cpu, cpu+2s)).
func ComputeRunWallLimit(cpuLimit time.Duration) time.Duration {
	if cpuLimit <= 0 {
		return 2 * time.Second
	}
	doubled := 2 * cpuLimit
	plusTwo := cpuLimit + 2*time.Second
	wall := doubled
	if plusTwo > wall {
		wall = plusTwo
	}
	if wall > MaxRunWallLimit {
		return MaxRunWallLimit
	}
	return wall
}

func NewSystemErrorEvent(jobID, errMsg string) ResultEvent {
	return ResultEvent{
		SchemaVersion: SchemaVersionV1,
		JobID:         jobID,
		Seq:           1,
		EventType:     EventTypeFinished,
		IsFinal:       true,
		Verdict:       VerdictSE,
		Error:         errMsg,
	}
}
