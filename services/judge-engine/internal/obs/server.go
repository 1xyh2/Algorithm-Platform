package obs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"strings"
	"time"
)

const (
	defaultReadinessTimeout        = 2 * time.Second
	defaultHeartbeatMaxAge         = 15 * time.Second
	defaultRecoveryHeartbeatMaxAge = 45 * time.Second
)

type ReadinessDeps struct {
	RedisPing               func(ctx context.Context) error
	SandboxPing             func(ctx context.Context) error
	LastHeartbeat           func() time.Time
	HeartbeatMaxAge         time.Duration
	LastRecoveryHeartbeat   func() time.Time
	RecoveryHeartbeatMaxAge time.Duration
	Redactor                *Redactor
	Logger                  *slog.Logger
}

type DepStatus struct {
	Status           string `json:"status"`
	LatencyMS        *int64 `json:"latency_ms,omitempty"`
	AgeMS            *int64 `json:"age_ms,omitempty"`
	MaxAgeMS         *int64 `json:"max_age_ms,omitempty"`
	RecoveryAgeMS    *int64 `json:"recovery_age_ms,omitempty"`
	RecoveryMaxAgeMS *int64 `json:"recovery_max_age_ms,omitempty"`
	Error            string `json:"error,omitempty"`
}

type ReadyResponse struct {
	Status       string               `json:"status"`
	Dependencies map[string]DepStatus `json:"dependencies"`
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
	if deps.RecoveryHeartbeatMaxAge <= 0 {
		deps.RecoveryHeartbeatMaxAge = defaultRecoveryHeartbeatMaxAge
	}
	mux := http.NewServeMux()
	httpSrv := &http.Server{
		Addr:              addr,
		Handler:           mux,
		ReadHeaderTimeout: 5 * time.Second,
	}
	if deps.Logger != nil {
		httpSrv.ErrorLog = slog.NewLogLogger(deps.Logger.Handler(), slog.LevelWarn)
	}
	s := &Server{
		mux:        mux,
		deps:       deps,
		httpServer: httpSrv,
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

	deps := make(map[string]DepStatus, 3)
	ready := true

	if s.deps.RedisPing == nil {
		ready = false
		deps["redis_mq"] = DepStatus{Status: "error", Error: "redis_mq check not configured"}
	} else {
		start := time.Now()
		err := s.deps.RedisPing(ctx)
		latencyMS := time.Since(start).Milliseconds()
		if err != nil {
			ready = false
			deps["redis_mq"] = DepStatus{
				Status:    "error",
				LatencyMS: &latencyMS,
				Error:     s.deps.Redactor.Redact(err.Error()),
			}
		} else {
			deps["redis_mq"] = DepStatus{Status: "ok", LatencyMS: &latencyMS}
		}
	}

	if s.deps.SandboxPing == nil {
		ready = false
		deps["judge_sandbox"] = DepStatus{Status: "error", Error: "judge_sandbox check not configured"}
	} else {
		start := time.Now()
		err := s.deps.SandboxPing(ctx)
		latencyMS := time.Since(start).Milliseconds()
		if err != nil {
			ready = false
			deps["judge_sandbox"] = DepStatus{
				Status:    "error",
				LatencyMS: &latencyMS,
				Error:     s.deps.Redactor.Redact(err.Error()),
			}
		} else {
			deps["judge_sandbox"] = DepStatus{Status: "ok", LatencyMS: &latencyMS}
		}
	}

	maxAgeMS := s.deps.HeartbeatMaxAge.Milliseconds()
	consumerDep := DepStatus{
		Status:   "ok",
		MaxAgeMS: &maxAgeMS,
	}
	var consumerErrs []string

	if s.deps.LastHeartbeat == nil {
		consumerErrs = append(consumerErrs, "consumer heartbeat not configured")
	} else {
		hb := s.deps.LastHeartbeat()
		if hb.IsZero() {
			consumerErrs = append(consumerErrs, "consumer loop has not started")
		} else {
			age := time.Since(hb)
			if age < 0 {
				age = 0
			}
			ageMS := age.Milliseconds()
			consumerDep.AgeMS = &ageMS
			if age > s.deps.HeartbeatMaxAge {
				consumerErrs = append(consumerErrs, fmt.Sprintf("consumer heartbeat stale (%s > %s)", age.Round(time.Millisecond), s.deps.HeartbeatMaxAge))
			}
		}
	}

	if s.deps.LastRecoveryHeartbeat != nil {
		recMaxAgeMS := s.deps.RecoveryHeartbeatMaxAge.Milliseconds()
		consumerDep.RecoveryMaxAgeMS = &recMaxAgeMS
		recHB := s.deps.LastRecoveryHeartbeat()
		if recHB.IsZero() {
			consumerErrs = append(consumerErrs, "recovery loop has not started")
		} else {
			recAge := time.Since(recHB)
			if recAge < 0 {
				recAge = 0
			}
			recAgeMS := recAge.Milliseconds()
			consumerDep.RecoveryAgeMS = &recAgeMS
			if recAge > s.deps.RecoveryHeartbeatMaxAge {
				consumerErrs = append(consumerErrs, fmt.Sprintf("recovery heartbeat stale (%s > %s)", recAge.Round(time.Millisecond), s.deps.RecoveryHeartbeatMaxAge))
			}
		}
	}

	if len(consumerErrs) > 0 {
		ready = false
		consumerDep.Status = "error"
		consumerDep.Error = strings.Join(consumerErrs, "; ")
	}
	deps["consumer"] = consumerDep

	if ready {
		writeJSON(w, http.StatusOK, ReadyResponse{Status: "ready", Dependencies: deps})
		return
	}
	writeJSON(w, http.StatusServiceUnavailable, ReadyResponse{Status: "not_ready", Dependencies: deps})
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}
