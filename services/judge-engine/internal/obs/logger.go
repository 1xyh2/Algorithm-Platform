package obs

import (
	"fmt"
	"io"
	"log/slog"
	"strings"
	"time"
)

const ServiceName = "judge-engine"

type Redactor struct {
	secrets []string
}

func NewRedactor(secrets ...string) *Redactor {
	filtered := make([]string, 0, len(secrets))
	for _, s := range secrets {
		if s != "" {
			filtered = append(filtered, s)
		}
	}
	return &Redactor{secrets: filtered}
}

func (r *Redactor) Redact(s string) string {
	if r == nil || s == "" {
		return s
	}
	for _, sec := range r.secrets {
		if strings.Contains(s, sec) {
			s = strings.ReplaceAll(s, sec, "[REDACTED]")
		}
	}
	return s
}

func ParseLogLevel(raw string) slog.Level {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "debug":
		return slog.LevelDebug
	case "warn", "warning":
		return slog.LevelWarn
	case "error":
		return slog.LevelError
	default:
		return slog.LevelInfo
	}
}

func NewLogger(w io.Writer, level slog.Level, redactor *Redactor) *slog.Logger {
	handler := slog.NewJSONHandler(w, &slog.HandlerOptions{
		Level: level,
		ReplaceAttr: func(_ []string, a slog.Attr) slog.Attr {
			switch a.Key {
			case slog.TimeKey:
				t := a.Value.Time().UTC()
				return slog.String("ts", t.Format(time.RFC3339Nano))
			case slog.LevelKey:
				return slog.String("level", strings.ToLower(a.Value.String()))
			case "source_code":
				return slog.String("source_code", "[REDACTED]")
			}

			switch a.Value.Kind() {
			case slog.KindString:
				return slog.String(a.Key, redactor.Redact(a.Value.String()))
			case slog.KindAny:
				if err, ok := a.Value.Any().(error); ok {
					return slog.String(a.Key, redactor.Redact(err.Error()))
				}
				if s, ok := a.Value.Any().(fmt.Stringer); ok {
					return slog.String(a.Key, redactor.Redact(s.String()))
				}
			}
			return a
		},
	})
	return slog.New(handler).With("service", ServiceName)
}
