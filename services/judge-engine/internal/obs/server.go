package obs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"time"
)

const (
	defaultReadinessTimeout = 2 * time.Second
	defaultHeartbeatMaxAge  = 15 * time.Second
)

type ReadinessDeps struct {
	RedisPing       func(ctx context.Context) error
	SandboxPing     func(ctx context.Context) error
	LastHeartbeat   func() time.Time
	HeartbeatMaxAge time.Duration
	Redactor        *Redactor
}

type depStatus struct {
	Status string `json:"status"`
	Error  string `json:"error,omitempty"`
}

type readyResponse struct {
	Status       string               `json:"status"`
	Dependencies map[string]depStatus `json:"dependencies"`
}

type Server struct {
	httpServer *http.Server
	mux        *http.ServeMux
	deps       ReadinessDeps
}

func NewServer(addr string, deps ReadinessDeps) *Server {
	if deps.HeartbeatMaxAge <= 0 {
		deps.HeartbeatMaxAge = defaultHeartbeatMaxAge
	}
	mux := http.NewServeMux()
	s := &Server{
		mux:  mux,
		deps: deps,
		httpServer: &http.Server{
			Addr:              addr,
			Handler:           mux,
			ReadHeaderTimeout: 5 * time.Second,
		},
	}
	mux.HandleFunc("GET /healthz", s.handleHealthz)
	mux.HandleFunc("GET /readyz", s.handleReadyz)
	return s
}

func (s *Server) Mux() *http.ServeMux {
	return s.mux
}

func (s *Server) ListenAndServe() error {
	err := s.httpServer.ListenAndServe()
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}

func (s *Server) Shutdown(ctx context.Context) error {
	return s.httpServer.Shutdown(ctx)
}

func (s *Server) handleHealthz(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

func (s *Server) handleReadyz(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), defaultReadinessTimeout)
	defer cancel()

	deps := make(map[string]depStatus, 3)
	ready := true

	if s.deps.RedisPing == nil {
		ready = false
		deps["redis_mq"] = depStatus{Status: "error", Error: "redis_mq check not configured"}
	} else if err := s.deps.RedisPing(ctx); err != nil {
		ready = false
		deps["redis_mq"] = depStatus{Status: "error", Error: s.deps.Redactor.Redact(err.Error())}
	} else {
		deps["redis_mq"] = depStatus{Status: "ok"}
	}

	if s.deps.SandboxPing == nil {
		ready = false
		deps["judge_sandbox"] = depStatus{Status: "error", Error: "judge_sandbox check not configured"}
	} else if err := s.deps.SandboxPing(ctx); err != nil {
		ready = false
		deps["judge_sandbox"] = depStatus{Status: "error", Error: s.deps.Redactor.Redact(err.Error())}
	} else {
		deps["judge_sandbox"] = depStatus{Status: "ok"}
	}

	if s.deps.LastHeartbeat == nil {
		ready = false
		deps["consumer"] = depStatus{Status: "error", Error: "consumer heartbeat not configured"}
	} else {
		hb := s.deps.LastHeartbeat()
		if hb.IsZero() {
			ready = false
			deps["consumer"] = depStatus{Status: "error", Error: "consumer loop has not started"}
		} else if age := time.Since(hb); age > s.deps.HeartbeatMaxAge {
			ready = false
			deps["consumer"] = depStatus{
				Status: "error",
				Error:  fmt.Sprintf("consumer heartbeat stale (%s > %s)", age.Round(time.Millisecond), s.deps.HeartbeatMaxAge),
			}
		} else {
			deps["consumer"] = depStatus{Status: "ok"}
		}
	}

	if ready {
		writeJSON(w, http.StatusOK, readyResponse{Status: "ready", Dependencies: deps})
		return
	}
	writeJSON(w, http.StatusServiceUnavailable, readyResponse{Status: "not_ready", Dependencies: deps})
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}
