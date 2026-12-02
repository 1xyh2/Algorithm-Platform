//go:build integration

package integration

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport/redismq"
)

const slowSleepCPPSource = `#include <iostream>
#include <unistd.h>
int main() {
  unsigned int secs = 1;
  if (!(std::cin >> secs)) secs = 1;
  sleep(secs);
  std::cout << "SLEPT " << secs << '\n';
  return 0;
}
`

const fastAddCPPSource = `#include <iostream>
int main() {
  long long a, b;
  if (!(std::cin >> a >> b)) return 1;
  std::cout << (a + b) << '\n';
  return 0;
}
`

func fastRecoveryConfig(t *testing.T) (leaseRenew, recoveryInterval, minIdle time.Duration) {
	t.Helper()
	rawMinIdle := strings.TrimSpace(os.Getenv("JUDGE_RECOVERY_MIN_IDLE"))
	if rawMinIdle == "" {
		t.Skip("requires fast JUDGE_RECOVERY_MIN_IDLE (< 25s); run via deploy/scripts/test-s1-scheduler.sh")
	}
	var err error
	minIdle, err = time.ParseDuration(rawMinIdle)
	if err != nil || minIdle <= 0 || minIdle >= 25*time.Second {
		t.Skipf("requires fast JUDGE_RECOVERY_MIN_IDLE (< 25s), got %q", rawMinIdle)
	}
	leaseRenew = parseDurationOr(t, "JUDGE_LEASE_RENEW_INTERVAL", time.Second)
	recoveryInterval = parseDurationOr(t, "JUDGE_RECOVERY_INTERVAL", time.Second)
	return leaseRenew, recoveryInterval, minIdle
}

func parseDurationOr(t *testing.T, key string, fallback time.Duration) time.Duration {
	t.Helper()
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback
	}
	d, err := time.ParseDuration(raw)
	if err != nil || d <= 0 {
		t.Fatalf("invalid duration %s=%q: %v", key, raw, err)
	}
	return d
}

func (e *testEnv) marshalCustomRunEnvelope(t *testing.T, jobID, replyTo string, priority contract.Priority, payload contract.CustomRunPayload) []byte {
	t.Helper()
	rawPayload, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal custom_run payload: %v", err)
	}
	env := contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		ContentType:   contract.ContentTypeJSON,
		JobID:         jobID,
		CallerID:      "s1-scheduler-integration",
		JobType:       contract.JobTypeCustomRun,
		Priority:      priority,
		ReplyTo:       replyTo,
		CreatedAt:     time.Now().UTC().Format(time.RFC3339),
		Payload:       rawPayload,
	}
	rawEnv, err := json.Marshal(env)
	if err != nil {
		t.Fatalf("marshal job envelope: %v", err)
	}
	return rawEnv
}

func (e *testEnv) enqueueOnStream(t *testing.T, stream string, rawEnv []byte) string {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	id, err := e.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: stream,
		ID:     "*",
		Values: map[string]any{"payload": string(rawEnv)},
	}).Result()
	if err != nil {
		t.Fatalf("XADD %s failed: %v", stream, err)
	}
	return id
}

func (e *testEnv) waitForResultEvent(t *testing.T, replyTo, wantJobID string, timeout time.Duration) contract.ResultEvent {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		remaining := time.Until(deadline)
		block := 1 * time.Second
		if remaining < block {
			block = remaining
		}
		if block < 50*time.Millisecond {
			block = 50 * time.Millisecond
		}
		streams, err := e.rdb.XRead(ctx, &redis.XReadArgs{
			Streams: []string{replyTo, "0-0"},
			Count:   10,
			Block:   block,
		}).Result()
		if err == redis.Nil {
			continue
		}
		if err != nil {
			t.Fatalf("XREAD %s failed: %v", replyTo, err)
		}
		for _, s := range streams {
			if len(s.Messages) == 0 {
				continue
			}
			rawPayload, ok := s.Messages[0].Values["payload"].(string)
			if !ok {
				t.Fatalf("missing string payload in %s: %+v", replyTo, s.Messages[0].Values)
			}
			var ev contract.ResultEvent
			if err := json.Unmarshal([]byte(rawPayload), &ev); err != nil {
				t.Fatalf("unmarshal result event: %v (raw=%s)", err, rawPayload)
			}
			if ev.SchemaVersion != contract.SchemaVersionV1 || ev.JobID != wantJobID || !ev.IsFinal || ev.EventType != contract.EventTypeFinished {
				t.Fatalf("unexpected result event on %s: %+v", replyTo, ev)
			}
			return ev
		}
	}

	t.Fatalf("timed out waiting for result on %s (job_id=%s)", replyTo, wantJobID)
	return contract.ResultEvent{}
}

func (e *testEnv) pendingCount(t *testing.T, stream string) int64 {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	p, err := e.rdb.XPending(ctx, stream, contract.ConsumerGroupWorkers).Result()
	if err != nil {
		t.Fatalf("XPENDING %s failed: %v", stream, err)
	}
	return p.Count
}

func (e *testEnv) assertZeroPendingAllStreams(t *testing.T) {
	t.Helper()
	streams := []string{
		contract.StreamJobsHigh,
		contract.StreamJobsNormal,
		contract.StreamJobsLow,
	}
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		total := int64(0)
		for _, s := range streams {
			total += e.pendingCount(t, s)
		}
		if total == 0 {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	for _, s := range streams {
		if c := e.pendingCount(t, s); c != 0 {
			t.Fatalf("expected 0 pending messages in %s, got %d", s, c)
		}
	}
}

// createPendingForDeadConsumer atomically enqueues rawEnv on stream and claims
// it under deadConsumer via Redis MULTI/EXEC so the live judge-engine cannot
// race and steal the entry before the simulated dead consumer owns it.
func (e *testEnv) createPendingForDeadConsumer(t *testing.T, stream, deadConsumer string, rawEnv []byte) string {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	pipe := e.rdb.TxPipeline()
	addCmd := pipe.XAdd(ctx, &redis.XAddArgs{
		Stream: stream,
		ID:     "*",
		Values: map[string]any{"payload": string(rawEnv)},
	})
	readCmd := pipe.XReadGroup(ctx, &redis.XReadGroupArgs{
		Group:    contract.ConsumerGroupWorkers,
		Consumer: deadConsumer,
		Streams:  []string{stream, ">"},
		Count:    1,
		Block:    -1,
	})
	if _, err := pipe.Exec(ctx); err != nil {
		t.Fatalf("TxPipeline XADD+XREADGROUP on %s failed: %v", stream, err)
	}

	addedID := addCmd.Val()
	readRes := readCmd.Val()
	if len(readRes) != 1 || len(readRes[0].Messages) != 1 {
		t.Fatalf("expected dead consumer %q to claim 1 message from %s, got %+v", deadConsumer, stream, readRes)
	}
	claimedID := readRes[0].Messages[0].ID
	if claimedID != addedID {
		t.Fatalf("dead consumer claimed %q, want newly added %q", claimedID, addedID)
	}
	return addedID
}

func TestScheduler_RedisRenewLeaseResetsIdleWithoutIncrementingDeliveryCount(t *testing.T) {
	env := setupEnv(t)

	redisAddr := envOr("JUDGE_REDIS_MQ_ADDR", "redis-mq:6379")
	redisPass := os.Getenv("REDIS_MQ_PASSWORD")
	mq, err := redismq.New(redisAddr, redisPass)
	if err != nil {
		t.Fatalf("redismq.New: %v", err)
	}
	t.Cleanup(func() { _ = mq.Close() })

	stream := "judge:jobs:test-renew-" + env.runPrefix
	group := "test-renew-group"
	consumer := "test-renew-consumer"
	ctx := context.Background()

	t.Cleanup(func() {
		delCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		_ = env.rdb.Del(delCtx, stream).Err()
	})

	if err := mq.EnsureGroups(ctx, []string{stream}, group); err != nil {
		t.Fatalf("EnsureGroups: %v", err)
	}
	if err := env.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: stream,
		ID:     "*",
		Values: map[string]any{"payload": `{"ping":"pong"}`},
	}).Err(); err != nil {
		t.Fatalf("XADD: %v", err)
	}

	msg, err := mq.ReadLane(ctx, stream, group, consumer, 0)
	if err != nil || msg == nil {
		t.Fatalf("ReadLane(non-blocking) got msg=%v err=%v", msg, err)
	}

	for attempt := 1; attempt <= 3; attempt++ {
		time.Sleep(350 * time.Millisecond)

		before, err := env.rdb.XPendingExt(ctx, &redis.XPendingExtArgs{
			Stream: stream, Group: group, Start: msg.ID, End: msg.ID, Count: 1,
		}).Result()
		if err != nil || len(before) != 1 {
			t.Fatalf("attempt %d: XPendingExt before renew failed: entries=%+v err=%v", attempt, before, err)
		}
		if before[0].Idle < 250*time.Millisecond {
			t.Fatalf("attempt %d: expected idle >= 250ms before renew, got %s", attempt, before[0].Idle)
		}
		if before[0].RetryCount != 1 {
			t.Fatalf("attempt %d: expected delivery_count == 1 before renew, got %d", attempt, before[0].RetryCount)
		}

		if err := mq.RenewLease(ctx, stream, group, consumer, msg.ID); err != nil {
			t.Fatalf("attempt %d: RenewLease failed: %v", attempt, err)
		}

		after, err := env.rdb.XPendingExt(ctx, &redis.XPendingExtArgs{
			Stream: stream, Group: group, Start: msg.ID, End: msg.ID, Count: 1,
		}).Result()
		if err != nil || len(after) != 1 {
			t.Fatalf("attempt %d: XPendingExt after renew failed: entries=%+v err=%v", attempt, after, err)
		}
		if after[0].Idle >= 200*time.Millisecond {
			t.Fatalf("attempt %d: expected idle reset near 0 after RenewLease, got %s", attempt, after[0].Idle)
		}
		if after[0].RetryCount != 1 {
			t.Fatalf("attempt %d: RenewLease MUST NOT increment delivery_count (got %d, want 1)", attempt, after[0].RetryCount)
		}
	}

	count, err := mq.PendingDeliveryCount(ctx, stream, group, msg.ID)
	if err != nil || count != 1 {
		t.Fatalf("PendingDeliveryCount = (%d, %v), want (1, nil)", count, err)
	}

	if err := mq.Ack(ctx, stream, group, msg.ID); err != nil {
		t.Fatalf("Ack: %v", err)
	}
}

func TestScheduler_ReservedFastSlotIsolationUnderSaturation(t *testing.T) {
	env := setupEnv(t)
	env.assertZeroPendingAllStreams(t)

	slots := 4
	if raw := strings.TrimSpace(os.Getenv("JUDGE_SLOTS")); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 2 {
			t.Fatalf("invalid JUDGE_SLOTS=%q", raw)
		}
		slots = n
	}
	generalSlots := slots - 1

	// Saturate all general slots (slots - 1) with slow 3s C++ jobs across normal
	// and low lanes, plus queued backlog, leaving only the reserved fast slot free.
	type jobRef struct {
		jobID   string
		replyTo string
	}
	var slowJobs []jobRef
	slowPayload := contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    slowSleepCPPSource,
		TimeLimitMS:   5000, // wall limit = 10s
		MemoryLimitKB: 65536,
		Stdin:         "3\n",
	}

	normalCount := generalSlots
	if normalCount < 2 {
		normalCount = 2
	}
	for i := 0; i < normalCount; i++ {
		jid := fmt.Sprintf("%s-sat-norm-%d", env.runPrefix, i)
		rt := "judge:results:" + jid
		env.enqueueOnStream(t, contract.StreamJobsNormal, env.marshalCustomRunEnvelope(t, jid, rt, contract.PriorityNormal, slowPayload))
		slowJobs = append(slowJobs, jobRef{jobID: jid, replyTo: rt})
	}
	for i := 0; i < 2; i++ {
		jid := fmt.Sprintf("%s-sat-low-%d", env.runPrefix, i)
		rt := "judge:results:" + jid
		env.enqueueOnStream(t, contract.StreamJobsLow, env.marshalCustomRunEnvelope(t, jid, rt, contract.PriorityLow, slowPayload))
		slowJobs = append(slowJobs, jobRef{jobID: jid, replyTo: rt})
	}

	// Wait until all general slots are actively executing slow jobs.
	satDeadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(satDeadline) {
		if env.pendingCount(t, contract.StreamJobsNormal)+env.pendingCount(t, contract.StreamJobsLow) >= int64(generalSlots) {
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	busyGeneral := env.pendingCount(t, contract.StreamJobsNormal) + env.pendingCount(t, contract.StreamJobsLow)
	if busyGeneral < int64(generalSlots) {
		t.Fatalf("expected all %d general slots saturated (pending >= %d), got %d", generalSlots, generalSlots, busyGeneral)
	}

	// Enqueue an interactive high job; the reserved fast slot must execute it immediately.
	highJobID := env.runPrefix + "-fast-high"
	highReplyTo := "judge:results:" + highJobID
	highStart := time.Now()
	env.enqueueOnStream(t, contract.StreamJobsHigh, env.marshalCustomRunEnvelope(t, highJobID, highReplyTo, contract.PriorityHigh, contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    fastAddCPPSource,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "19 23\n",
	}))

	highEv := env.waitForResultEvent(t, highReplyTo, highJobID, 5*time.Second)
	highElapsed := time.Since(highStart)
	stillBusy := env.pendingCount(t, contract.StreamJobsNormal) + env.pendingCount(t, contract.StreamJobsLow)

	if highEv.Verdict != contract.VerdictAC || highEv.Stdout == nil || *highEv.Stdout != "42\n" {
		t.Fatalf("high job unexpected result: %+v", highEv)
	}
	if stillBusy == 0 {
		t.Fatalf("high job took %s and did not finish before slow general-lane jobs drained", highElapsed)
	}
	t.Logf("high job completed in %s while %d general-lane jobs were still running", highElapsed.Round(time.Millisecond), stillBusy)

	// Drain all slow jobs cleanly before finishing the test.
	for _, sj := range slowJobs {
		ev := env.waitForResultEvent(t, sj.replyTo, sj.jobID, 25*time.Second)
		if ev.Verdict != contract.VerdictAC {
			t.Fatalf("slow job %s verdict = %s, want AC", sj.jobID, ev.Verdict)
		}
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllStreams(t)
}

func TestScheduler_LowLaneConcurrencyCap(t *testing.T) {
	env := setupEnv(t)
	env.assertZeroPendingAllStreams(t)

	// With JUDGE_SLOTS=4, low lane concurrency cap is max(1, floor(4*0.25)) = 1.
	const numLowJobs = 3
	type jobRef struct {
		jobID   string
		replyTo string
	}
	jobs := make([]jobRef, 0, numLowJobs)
	payload := contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    slowSleepCPPSource,
		TimeLimitMS:   5000,
		MemoryLimitKB: 65536,
		Stdin:         "2\n",
	}

	start := time.Now()
	for i := 0; i < numLowJobs; i++ {
		jid := fmt.Sprintf("%s-lowcap-%d", env.runPrefix, i)
		rt := "judge:results:" + jid
		env.enqueueOnStream(t, contract.StreamJobsLow, env.marshalCustomRunEnvelope(t, jid, rt, contract.PriorityLow, payload))
		jobs = append(jobs, jobRef{jobID: jid, replyTo: rt})
	}

	stopObserve := make(chan struct{})
	maxObservedCh := make(chan int64, 1)
	go func() {
		var maxPending int64
		ticker := time.NewTicker(50 * time.Millisecond)
		defer ticker.Stop()
		for {
			select {
			case <-stopObserve:
				maxObservedCh <- maxPending
				return
			case <-ticker.C:
				ctx, cancel := context.WithTimeout(context.Background(), 1*time.Second)
				p, err := env.rdb.XPending(ctx, contract.StreamJobsLow, contract.ConsumerGroupWorkers).Result()
				cancel()
				if err == nil && p.Count > maxPending {
					maxPending = p.Count
				}
			}
		}
	}()

	for _, j := range jobs {
		ev := env.waitForResultEvent(t, j.replyTo, j.jobID, 25*time.Second)
		if ev.Verdict != contract.VerdictAC {
			close(stopObserve)
			<-maxObservedCh
			t.Fatalf("low job %s verdict = %s, want AC", j.jobID, ev.Verdict)
		}
	}
	elapsed := time.Since(start)
	close(stopObserve)
	maxObserved := <-maxObservedCh

	if maxObserved > 1 {
		t.Fatalf("low lane concurrency cap violated: observed %d simultaneous pending low jobs, want <= 1", maxObserved)
	}
	if elapsed < 5*time.Second {
		t.Fatalf("3 x 2s low jobs finished in %s (expected >= 5s serial execution under cap=1)", elapsed)
	}
	t.Logf("3 x 2s low jobs completed in %s with max simultaneous pending=%d (cap=1)", elapsed.Round(time.Millisecond), maxObserved)

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllStreams(t)
}

func TestScheduler_LeaseRenewalSurvivesPastRecoveryMinIdle(t *testing.T) {
	env := setupEnv(t)
	_, _, minIdle := fastRecoveryConfig(t)
	env.assertZeroPendingAllStreams(t)

	sleepSecs := int((minIdle / time.Second) + 2)
	if sleepSecs < 5 {
		sleepSecs = 5
	}

	jobID := env.runPrefix + "-lease-long"
	replyTo := "judge:results:" + jobID
	msgID := env.enqueueOnStream(t, contract.StreamJobsNormal, env.marshalCustomRunEnvelope(t, jobID, replyTo, contract.PriorityNormal, contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    slowSleepCPPSource,
		TimeLimitMS:   int64((sleepSecs + 3) * 1000),
		MemoryLimitKB: 65536,
		Stdin:         fmt.Sprintf("%d\n", sleepSecs),
	}))

	// Observe XPENDING throughout the long job execution to confirm active lease
	// renewal keeps idle < minIdle and delivery_count == 1.
	var maxDeliveries int64
	var observedPending bool
	doneWatch := make(chan struct{})
	watchErrCh := make(chan error, 1)
	go func() {
		ticker := time.NewTicker(250 * time.Millisecond)
		defer ticker.Stop()
		for {
			select {
			case <-doneWatch:
				watchErrCh <- nil
				return
			case <-ticker.C:
				ctx, cancel := context.WithTimeout(context.Background(), 1*time.Second)
				entries, err := env.rdb.XPendingExt(ctx, &redis.XPendingExtArgs{
					Stream: contract.StreamJobsNormal,
					Group:  contract.ConsumerGroupWorkers,
					Start:  msgID,
					End:    msgID,
					Count:  1,
				}).Result()
				cancel()
				if err != nil || len(entries) == 0 {
					continue
				}
				observedPending = true
				if entries[0].RetryCount > maxDeliveries {
					maxDeliveries = entries[0].RetryCount
				}
				if entries[0].RetryCount > 1 {
					watchErrCh <- fmt.Errorf("delivery_count incremented to %d while job was actively running (idle=%s)", entries[0].RetryCount, entries[0].Idle)
					return
				}
			}
		}
	}()

	ev := env.waitForResultEvent(t, replyTo, jobID, time.Duration(sleepSecs+15)*time.Second)
	close(doneWatch)
	if watchErr := <-watchErrCh; watchErr != nil {
		t.Fatal(watchErr)
	}

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("long job verdict = %s, want AC (event=%+v)", ev.Verdict, ev)
	}
	if !observedPending || maxDeliveries != 1 {
		t.Fatalf("expected pending observation with delivery_count==1, observed=%v maxDeliveries=%d", observedPending, maxDeliveries)
	}

	// Confirm only a single finished event was emitted (no duplicate redelivery).
	time.Sleep(500 * time.Millisecond)
	xlenCtx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	n, err := env.rdb.XLen(xlenCtx, replyTo).Result()
	if err != nil {
		t.Fatalf("XLEN %s: %v", replyTo, err)
	}
	if n != 1 {
		t.Fatalf("expected exactly 1 result event on %s, got %d", replyTo, n)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllStreams(t)
}

func TestScheduler_AutoClaimReclaimsDeadConsumerPendingMessage(t *testing.T) {
	env := setupEnv(t)
	_, recoveryInterval, minIdle := fastRecoveryConfig(t)
	env.assertZeroPendingAllStreams(t)

	jobID := env.runPrefix + "-dead-reclaim"
	replyTo := "judge:results:" + jobID
	rawEnv := env.marshalCustomRunEnvelope(t, jobID, replyTo, contract.PriorityNormal, contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    fastAddCPPSource,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "100 234\n",
	})

	const deadConsumer = "dead-worker-sim-1"
	msgID := env.createPendingForDeadConsumer(t, contract.StreamJobsNormal, deadConsumer, rawEnv)

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	entries, err := env.rdb.XPendingExt(ctx, &redis.XPendingExtArgs{
		Stream: contract.StreamJobsNormal,
		Group:  contract.ConsumerGroupWorkers,
		Start:  msgID,
		End:    msgID,
		Count:  1,
	}).Result()
	cancel()
	if err != nil || len(entries) != 1 || entries[0].Consumer != deadConsumer || entries[0].RetryCount != 1 {
		t.Fatalf("expected pending entry owned by %q with count=1, got %+v err=%v", deadConsumer, entries, err)
	}

	ev := env.waitForResultEvent(t, replyTo, jobID, minIdle+recoveryInterval*4+10*time.Second)
	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("reclaimed job verdict = %s, want AC (event=%+v)", ev.Verdict, ev)
	}
	if ev.Stdout == nil || *ev.Stdout != "334\n" {
		t.Fatalf("reclaimed job stdout = %v, want \"334\\n\"", ev.Stdout)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllStreams(t)
}

func TestScheduler_PoisonJobRoutedToDLQWithTerminalSEAndAcked(t *testing.T) {
	env := setupEnv(t)
	_, recoveryInterval, minIdle := fastRecoveryConfig(t)
	env.assertZeroPendingAllStreams(t)

	jobID := env.runPrefix + "-poison-dlq"
	replyTo := "judge:results:" + jobID
	rawEnv := env.marshalCustomRunEnvelope(t, jobID, replyTo, contract.PriorityNormal, contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    fastAddCPPSource,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "1 2\n",
	})

	msgID := env.createPendingForDeadConsumer(t, contract.StreamJobsNormal, "dead-poison-1", rawEnv)

	// Set delivery_count = 3 on the dead consumer so the next XAUTOCLAIM bumps it to 4 (> 3).
	claimCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	err := env.rdb.Do(claimCtx, "XCLAIM", contract.StreamJobsNormal, contract.ConsumerGroupWorkers, "dead-poison-2", 0, msgID, "RETRYCOUNT", 3).Err()
	cancel()
	if err != nil {
		t.Fatalf("XCLAIM RETRYCOUNT 3 failed: %v", err)
	}

	ev := env.waitForResultEvent(t, replyTo, jobID, minIdle+recoveryInterval*4+5*time.Second)
	if ev.Verdict != contract.VerdictSE || !ev.IsFinal || ev.Error == "" {
		t.Fatalf("expected terminal SE for poison job, got %+v", ev)
	}

	env.assertZeroPendingAllStreams(t)

	dlqCtx, dlqCancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer dlqCancel()
	dlqEntries, err := env.rdb.XRange(dlqCtx, contract.StreamJobsDLQ, "-", "+").Result()
	if err != nil {
		t.Fatalf("XRANGE %s failed: %v", contract.StreamJobsDLQ, err)
	}

	var matched map[string]any
	for _, entry := range dlqEntries {
		if entry.Values["message_id"] == msgID {
			matched = entry.Values
			break
		}
	}
	if matched == nil {
		t.Fatalf("did not find message_id=%q in %s (entries=%+v)", msgID, contract.StreamJobsDLQ, dlqEntries)
	}

	if matched["stream"] != contract.StreamJobsNormal {
		t.Fatalf("dlq stream = %v, want %q", matched["stream"], contract.StreamJobsNormal)
	}
	if matched["job_id"] != jobID {
		t.Fatalf("dlq job_id = %v, want %q", matched["job_id"], jobID)
	}
	if matched["delivery_count"] != "4" {
		t.Fatalf("dlq delivery_count = %v, want \"4\"", matched["delivery_count"])
	}
	if reason, _ := matched["reason"].(string); strings.TrimSpace(reason) == "" {
		t.Fatalf("dlq reason must be non-empty, got %v", matched["reason"])
	}
	tsStr, _ := matched["ts"].(string)
	if _, err := time.Parse(time.RFC3339, tsStr); err != nil {
		t.Fatalf("dlq ts = %q is not valid RFC3339: %v", tsStr, err)
	}
	if matched["raw_payload"] != string(rawEnv) {
		t.Fatalf("dlq raw_payload mismatch")
	}
}

// TestScheduler_GracefulShutdownDrainPhase is invoked in two phases by
// deploy/scripts/test-s1-scheduler.sh around sending SIGTERM to judge-engine.
func TestScheduler_GracefulShutdownDrainPhase(t *testing.T) {
	phase := strings.TrimSpace(os.Getenv("JUDGE_DRAIN_TEST_PHASE"))
	if phase == "" {
		t.Skip("invoked explicitly by deploy/scripts/test-s1-scheduler.sh with JUDGE_DRAIN_TEST_PHASE")
	}

	env := setupEnv(t)
	jobID := envOr("JUDGE_DRAIN_JOB_ID", "drain-shutdown-job")
	replyTo := envOr("JUDGE_DRAIN_REPLY_TO", "judge:results:"+jobID)

	switch phase {
	case "enqueue":
		env.assertZeroPendingAllStreams(t)
		src := `#include <iostream>
#include <unistd.h>
int main() {
  sleep(3);
  std::cout << "DRAIN_OK\n";
  return 0;
}
`
		env.enqueueOnStream(t, contract.StreamJobsNormal, env.marshalCustomRunEnvelope(t, jobID, replyTo, contract.PriorityNormal, contract.CustomRunPayload{
			Language:      contract.LangCPP17,
			SourceCode:    src,
			TimeLimitMS:   5000,
			MemoryLimitKB: 65536,
		}))

		deadline := time.Now().Add(5 * time.Second)
		for time.Now().Before(deadline) {
			if env.pendingCount(t, contract.StreamJobsNormal) >= 1 {
				return
			}
			time.Sleep(50 * time.Millisecond)
		}
		t.Fatalf("timed out waiting for judge-engine to claim drain test job %s", jobID)

	case "verify":
		ev := env.waitForResultEvent(t, replyTo, jobID, 5*time.Second)
		if ev.Verdict != contract.VerdictAC {
			t.Fatalf("drain job verdict = %s, want AC (event=%+v)", ev.Verdict, ev)
		}
		if ev.Stdout == nil || *ev.Stdout != "DRAIN_OK\n" {
			t.Fatalf("drain job stdout = %v, want \"DRAIN_OK\\n\"", ev.Stdout)
		}
		env.assertZeroPendingAllStreams(t)
		env.assertNoCachedFiles(t)

	default:
		t.Fatalf("unknown JUDGE_DRAIN_TEST_PHASE=%q", phase)
	}
}
