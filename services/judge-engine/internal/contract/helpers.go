package contract

import (
	"time"
	"unicode/utf8"
)

// TruncateUTF8 truncates s so its byte length is at most maxBytes without
// splitting a multi-byte UTF-8 rune. Returns the truncated string and whether
// any bytes were dropped.
func TruncateUTF8(s string, maxBytes int) (string, bool) {
	if maxBytes <= 0 {
		return "", len(s) > 0
	}
	if len(s) <= maxBytes {
		return s, false
	}

	cut := maxBytes
	for cut > 0 && (maxBytes-cut) < utf8.UTFMax && !utf8.RuneStart(s[cut]) {
		cut--
	}

	if cut < maxBytes {
		r, size := utf8.DecodeRuneInString(s[cut:])
		if (r != utf8.RuneError || size > 1) && cut+size > maxBytes {
			return s[:cut], true
		}
		return s[:maxBytes], true
	}
	return s[:cut], true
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
