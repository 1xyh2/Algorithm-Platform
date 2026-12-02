package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker/spj"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox/gojudge"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/scheduler"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/staging"
	fsstore "github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store/fs"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport/redismq"
)

type config struct {
	redisAddr        string
	redisPassword    string
	sandboxGRPCAddr  string
	sandboxAuthToken string
	stagingRoot      string
	httpAddr         string
	logLevel         string
	testcasesRoot    string
	slots            int
}

func main() {
	healthcheck := flag.Bool("healthcheck", false, "probe local /healthz endpoint and exit")
	flag.Parse()

	if *healthcheck {
		if err := runHealthcheck(envOrDefault("JUDGE_HTTP_ADDR", ":8080")); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		os.Exit(0)
	}

	cfg, err := loadConfig()
	if err != nil {
		fmt.Fprintf(os.Stderr, "invalid configuration: %v\n", err)
		os.Exit(1)
	}

	redactor := obs.NewRedactor(cfg.redisPassword, cfg.sandboxAuthToken)
	logger := obs.NewLogger(os.Stdout, obs.ParseLogLevel(cfg.logLevel), redactor)

	mqClient, err := redismq.New(cfg.redisAddr, cfg.redisPassword)
	if err != nil {
		logger.Error("failed to initialize redis-mq client", "error", err)
		os.Exit(1)
	}
	defer func() { _ = mqClient.Close() }()

	sbClient, err := gojudge.New(cfg.sandboxGRPCAddr, cfg.sandboxAuthToken)
	if err != nil {
		logger.Error("failed to initialize judge-sandbox client", "error", err)
		os.Exit(1)
	}
	defer func() { _ = sbClient.Close() }()

	tcStore, err := fsstore.New(cfg.testcasesRoot)
	if err != nil {
		logger.Error("failed to initialize test case store", "error", err)
		os.Exit(1)
	}
	checkerRouter := checker.NewRouter()
	spjChecker := spj.New(sbClient, spj.Config{})
	checkerRouter.Register(contract.CheckerModeCustomSPJ, spjChecker)

	stagingStore, err := staging.NewStore(cfg.stagingRoot)
	if err != nil {
		logger.Error("failed to initialize staging store", "error", err)
		os.Exit(1)
	}

	langReg := lang.NewDefaultRegistry()
	execReg := executor.NewRegistry()
	execReg.Register(contract.JobTypeCustomRun, executor.NewCustomRunExecutor(sbClient, langReg, logger))
	execReg.Register(contract.JobTypeSubmission, executor.NewSubmissionExecutor(sbClient, langReg, tcStore, checkerRouter, logger))
	execReg.Register(contract.JobTypeBatchRun, executor.NewBatchRunExecutor(sbClient, langReg, stagingStore, logger))

	hostname, _ := os.Hostname()
	if hostname == "" {
		hostname = "judge-engine"
	}
	consumerName := fmt.Sprintf("%s-%d", hostname, os.Getpid())

	runner := scheduler.NewRunner(mqClient, execReg, logger, scheduler.Config{
		ConsumerName:      consumerName,
		Group:             contract.ConsumerGroupWorkers,
		CustomRunTimeout:  contract.CustomRunHardTimeout,
		SubmissionTimeout: contract.SubmissionHardTimeout,
		BatchRunTimeout:   contract.BatchRunHardTimeout,
	})

	opsServer := obs.NewServer(cfg.httpAddr, obs.ReadinessDeps{
		RedisPing:     mqClient.Ping,
		SandboxPing:   sbClient.Ping,
		LastHeartbeat: runner.LastHeartbeat,
		Redactor:      redactor,
	})
	opsServer.Mux().Handle("GET /v1/languages", obs.NewLanguagesHandler(langReg))

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	httpErrCh := make(chan error, 1)
	go func() {
		logger.Info("ops HTTP server listening", "addr", cfg.httpAddr, "slots", cfg.slots)
		httpErrCh <- opsServer.ListenAndServe()
	}()

	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- runner.Run(ctx)
	}()

	var exitErr error
	runnerDone := false
	select {
	case <-ctx.Done():
		logger.Info("shutdown signal received")
	case err := <-httpErrCh:
		if err != nil {
			exitErr = fmt.Errorf("ops HTTP server failed: %w", err)
			stop()
		}
	case err := <-runErrCh:
		runnerDone = true
		if err != nil {
			exitErr = fmt.Errorf("worker runner failed: %w", err)
			stop()
		}
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := opsServer.Shutdown(shutdownCtx); err != nil {
		logger.Warn("ops HTTP server shutdown error", "error", err)
	}

	if !runnerDone {
		select {
		case err := <-runErrCh:
			if err != nil && exitErr == nil {
				exitErr = err
			}
		case <-time.After(10 * time.Second):
			logger.Warn("timed out waiting for worker loop to stop")
		}
	}

	cleanupCtx, cleanupCancel := context.WithTimeout(context.Background(), 5*time.Second)
	spjChecker.Close(cleanupCtx)
	cleanupCancel()

	if exitErr != nil {
		logger.Error("judge-engine exiting with error", "error", exitErr)
		os.Exit(1)
	}
	logger.Info("judge-engine stopped cleanly")
}

func loadConfig() (config, error) {
	cfg := config{
		redisAddr:        envOrDefault("JUDGE_REDIS_MQ_ADDR", "redis-mq:6379"),
		redisPassword:    os.Getenv("REDIS_MQ_PASSWORD"),
		sandboxGRPCAddr:  envOrDefault("JUDGE_SANDBOX_GRPC_ADDR", "judge-sandbox:5051"),
		sandboxAuthToken: os.Getenv("JUDGE_SANDBOX_AUTH_TOKEN"),
		stagingRoot:      envOrDefault("JUDGE_STAGING_ROOT", "/data/staging"),
		httpAddr:         envOrDefault("JUDGE_HTTP_ADDR", ":8080"),
		logLevel:         envOrDefault("JUDGE_LOG_LEVEL", "info"),
		testcasesRoot:    envOrDefault("JUDGE_TESTCASES_ROOT", fsstore.DefaultRootDir),
		slots:            4,
	}

	if strings.TrimSpace(cfg.redisPassword) == "" {
		return config{}, errors.New("REDIS_MQ_PASSWORD is required")
	}
	if strings.TrimSpace(cfg.sandboxAuthToken) == "" {
		return config{}, errors.New("JUDGE_SANDBOX_AUTH_TOKEN is required")
	}
	if rawSlots := strings.TrimSpace(os.Getenv("JUDGE_SLOTS")); rawSlots != "" {
		n, err := strconv.Atoi(rawSlots)
		if err != nil || n < 1 {
			return config{}, fmt.Errorf("JUDGE_SLOTS must be an integer >= 1 (got %q)", rawSlots)
		}
		cfg.slots = n
	}

	return cfg, nil
}

func envOrDefault(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func runHealthcheck(httpAddr string) error {
	host, port, err := net.SplitHostPort(httpAddr)
	if err != nil {
		return fmt.Errorf("invalid JUDGE_HTTP_ADDR %q: %w", httpAddr, err)
	}
	if host == "" || host == "0.0.0.0" || host == "::" {
		host = "127.0.0.1"
	}
	url := fmt.Sprintf("http://%s/healthz", net.JoinHostPort(host, port))
	client := &http.Client{Timeout: 2 * time.Second}
	resp, err := client.Get(url)
	if err != nil {
		return fmt.Errorf("healthcheck GET %s failed: %w", url, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("healthcheck GET %s returned HTTP %d", url, resp.StatusCode)
	}
	return nil
}
