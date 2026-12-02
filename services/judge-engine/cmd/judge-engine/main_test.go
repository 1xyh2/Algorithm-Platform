package main

import (
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/scheduler"
)

func setRequiredEnv(t *testing.T) {
	t.Helper()
	t.Setenv("REDIS_MQ_PASSWORD", "secret-redis")
	t.Setenv("JUDGE_SANDBOX_AUTH_TOKEN", "secret-sandbox")
	t.Setenv("JUDGE_SLOTS", "")
	t.Setenv("JUDGE_CUSTOM_RUN_TIMEOUT", "")
	t.Setenv("JUDGE_SUBMISSION_TIMEOUT", "")
	t.Setenv("JUDGE_BATCH_RUN_TIMEOUT", "")
	t.Setenv("JUDGE_LEASE_RENEW_INTERVAL", "")
	t.Setenv("JUDGE_RECOVERY_INTERVAL", "")
	t.Setenv("JUDGE_RECOVERY_MIN_IDLE", "")
	t.Setenv("JUDGE_SHUTDOWN_DRAIN_TIMEOUT", "")
}

func TestLoadConfig_DefaultsAndSlotValidation(t *testing.T) {
	setRequiredEnv(t)

	cfg, err := loadConfig()
	if err != nil {
		t.Fatalf("loadConfig defaults failed: %v", err)
	}
	if cfg.slots != scheduler.DefaultSlots {
		t.Fatalf("slots = %d, want %d", cfg.slots, scheduler.DefaultSlots)
	}
	if cfg.customRunTimeout != contract.CustomRunHardTimeout ||
		cfg.submissionTimeout != contract.SubmissionHardTimeout ||
		cfg.batchRunTimeout != contract.BatchRunHardTimeout ||
		cfg.leaseRenewInterval != scheduler.DefaultLeaseRenewInterval ||
		cfg.recoveryInterval != scheduler.DefaultRecoveryInterval ||
		cfg.recoveryMinIdle != scheduler.DefaultRecoveryMinIdle ||
		cfg.shutdownDrainTimeout != scheduler.DefaultShutdownDrainTimeout {
		t.Fatalf("unexpected default timeouts: %+v", cfg)
	}

	for _, bad := range []string{"0", "1", "-2", "abc"} {
		setRequiredEnv(t)
		t.Setenv("JUDGE_SLOTS", bad)
		if _, err := loadConfig(); err == nil {
			t.Fatalf("expected loadConfig to reject JUDGE_SLOTS=%q", bad)
		}
	}

	setRequiredEnv(t)
	t.Setenv("JUDGE_SLOTS", "2")
	t.Setenv("JUDGE_CUSTOM_RUN_TIMEOUT", "10s")
	t.Setenv("JUDGE_SUBMISSION_TIMEOUT", "45s")
	t.Setenv("JUDGE_BATCH_RUN_TIMEOUT", "90s")
	t.Setenv("JUDGE_LEASE_RENEW_INTERVAL", "1s")
	t.Setenv("JUDGE_RECOVERY_INTERVAL", "1s")
	t.Setenv("JUDGE_RECOVERY_MIN_IDLE", "3s")
	t.Setenv("JUDGE_SHUTDOWN_DRAIN_TIMEOUT", "5s")

	cfg, err = loadConfig()
	if err != nil {
		t.Fatalf("loadConfig custom values failed: %v", err)
	}
	if cfg.slots != 2 ||
		cfg.customRunTimeout != 10*time.Second ||
		cfg.submissionTimeout != 45*time.Second ||
		cfg.batchRunTimeout != 90*time.Second ||
		cfg.leaseRenewInterval != time.Second ||
		cfg.recoveryInterval != time.Second ||
		cfg.recoveryMinIdle != 3*time.Second ||
		cfg.shutdownDrainTimeout != 5*time.Second {
		t.Fatalf("unexpected parsed config: %+v", cfg)
	}

	setRequiredEnv(t)
	t.Setenv("JUDGE_RECOVERY_MIN_IDLE", "0s")
	if _, err := loadConfig(); err == nil {
		t.Fatalf("expected loadConfig to reject non-positive duration")
	}
}
