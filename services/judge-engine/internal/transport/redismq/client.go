package redismq

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strconv"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

type slogRedisLogger struct {
	logger *slog.Logger
}

func (l slogRedisLogger) Printf(_ context.Context, format string, v ...any) {
	if l.logger == nil {
		return
	}
	l.logger.Warn(strings.TrimSpace(fmt.Sprintf(format, v...)), "component", "go-redis")
}

// SetLogger routes go-redis internal diagnostics through the structured JSON
// logger so stderr never emits unredacted plaintext lines.
func SetLogger(logger *slog.Logger) {
	if logger == nil {
		return
	}
	redis.SetLogger(slogRedisLogger{logger: logger})
}

const (
	payloadField           = "payload"
	dlqStreamMaxLen        = int64(10000)
	defaultAutoClaimCount  = int64(10)
	defaultAutoClaimCursor = "0-0"
)

type Client struct {
	rdb *redis.Client
}

var _ transport.JobTransport = (*Client)(nil)

func New(addr, password string) (*Client, error) {
	addr = strings.TrimSpace(addr)
	if addr == "" {
		return nil, errors.New("redis-mq address is required")
	}

	rdb := redis.NewClient(&redis.Options{
		Addr:     addr,
		Password: password,
	})
	return &Client{rdb: rdb}, nil
}

func (c *Client) Close() error {
	if c.rdb == nil {
		return nil
	}
	return c.rdb.Close()
}

func (c *Client) Ping(ctx context.Context) error {
	if err := c.rdb.Ping(ctx).Err(); err != nil {
		return fmt.Errorf("redis-mq ping failed: %w", err)
	}
	return nil
}

func (c *Client) EnsureGroups(ctx context.Context, streams []string, group string) error {
	for _, stream := range streams {
		err := c.rdb.XGroupCreateMkStream(ctx, stream, group, "0").Err()
		if err != nil && !isBusyGroupErr(err) {
			return fmt.Errorf("create consumer group %q on stream %q: %w", group, stream, err)
		}
	}
	return nil
}

func (c *Client) ReadLane(ctx context.Context, stream, group, consumer string, block time.Duration) (*transport.Message, error) {
	// go-redis treats Block >= 0 as BLOCK <ms> (with 0 blocking forever) and
	// Block < 0 as non-blocking (omitting BLOCK).
	redisBlock := time.Duration(-1)
	if block > 0 {
		if block < time.Millisecond {
			redisBlock = time.Millisecond
		} else {
			redisBlock = block
		}
	}

	res, err := c.rdb.XReadGroup(ctx, &redis.XReadGroupArgs{
		Group:    group,
		Consumer: consumer,
		Streams:  []string{stream, ">"},
		Count:    1,
		Block:    redisBlock,
	}).Result()
	if errors.Is(err, redis.Nil) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("xreadgroup on %q: %w", stream, err)
	}

	for _, s := range res {
		if len(s.Messages) == 0 {
			continue
		}
		m := s.Messages[0]
		return &transport.Message{
			Stream:  s.Stream,
			ID:      m.ID,
			Payload: extractPayloadBytes(m.Values[payloadField]),
		}, nil
	}
	return nil, nil
}

func (c *Client) PublishResult(ctx context.Context, replyTo string, payload []byte) error {
	if strings.TrimSpace(replyTo) == "" {
		return errors.New("reply_to stream is empty")
	}
	err := c.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: replyTo,
		MaxLen: contract.ResultStreamMaxLen,
		Approx: true,
		ID:     "*",
		Values: map[string]any{payloadField: string(payload)},
	}).Err()
	if err != nil {
		return fmt.Errorf("xadd to %q: %w", replyTo, err)
	}
	return nil
}

func (c *Client) Ack(ctx context.Context, stream, group, msgID string) error {
	if err := c.rdb.XAck(ctx, stream, group, msgID).Err(); err != nil {
		return fmt.Errorf("xack %q on %q: %w", msgID, stream, err)
	}
	return nil
}

// RenewLease resets the pending entry's idle time to 0 without incrementing
// delivery_count by using Redis XCLAIM ... IDLE 0 JUSTID.
func (c *Client) RenewLease(ctx context.Context, stream, group, consumer, msgID string) error {
	ids, err := c.rdb.Do(ctx, "XCLAIM", stream, group, consumer, 0, msgID, "IDLE", 0, "JUSTID").StringSlice()
	if err != nil {
		return fmt.Errorf("xclaim renew lease %q on %q: %w", msgID, stream, err)
	}
	if len(ids) == 0 {
		return fmt.Errorf("xclaim renew lease %q on %q: message not pending", msgID, stream)
	}
	return nil
}

func (c *Client) AutoClaim(ctx context.Context, stream, group, consumer string, minIdle time.Duration, start string, count int64) ([]*transport.Message, string, error) {
	if strings.TrimSpace(start) == "" {
		start = defaultAutoClaimCursor
	}
	if count <= 0 {
		count = defaultAutoClaimCount
	}
	if minIdle < 0 {
		minIdle = 0
	}

	xmsgs, nextStart, err := c.rdb.XAutoClaim(ctx, &redis.XAutoClaimArgs{
		Stream:   stream,
		Group:    group,
		Consumer: consumer,
		MinIdle:  minIdle,
		Start:    start,
		Count:    count,
	}).Result()
	if err != nil {
		return nil, "", fmt.Errorf("xautoclaim on %q: %w", stream, err)
	}

	msgs := make([]*transport.Message, 0, len(xmsgs))
	for _, m := range xmsgs {
		msgs = append(msgs, &transport.Message{
			Stream:  stream,
			ID:      m.ID,
			Payload: extractPayloadBytes(m.Values[payloadField]),
		})
	}
	return msgs, nextStart, nil
}

func (c *Client) PendingDeliveryCount(ctx context.Context, stream, group, msgID string) (int64, error) {
	entries, err := c.rdb.XPendingExt(ctx, &redis.XPendingExtArgs{
		Stream: stream,
		Group:  group,
		Start:  msgID,
		End:    msgID,
		Count:  1,
	}).Result()
	if err != nil {
		return 0, fmt.Errorf("xpending %q on %q: %w", msgID, stream, err)
	}
	if len(entries) == 0 {
		return 0, nil
	}
	return entries[0].RetryCount, nil
}

func (c *Client) PublishDLQ(ctx context.Context, record transport.DLQRecord) error {
	ts := record.Timestamp
	if ts.IsZero() {
		ts = time.Now().UTC()
	}
	err := c.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: contract.StreamJobsDLQ,
		MaxLen: dlqStreamMaxLen,
		Approx: true,
		ID:     "*",
		Values: map[string]any{
			"stream":         record.Stream,
			"message_id":     record.MessageID,
			"job_id":         record.JobID,
			"delivery_count": strconv.FormatInt(record.DeliveryCount, 10),
			"reason":         record.Reason,
			"ts":             ts.UTC().Format(time.RFC3339),
			"raw_payload":    string(record.RawPayload),
		},
	}).Err()
	if err != nil {
		return fmt.Errorf("xadd to dlq %q: %w", contract.StreamJobsDLQ, err)
	}
	return nil
}

func isBusyGroupErr(err error) bool {
	return err != nil && strings.Contains(err.Error(), "BUSYGROUP")
}

func extractPayloadBytes(v any) []byte {
	switch x := v.(type) {
	case string:
		return []byte(x)
	case []byte:
		return x
	default:
		return nil
	}
}
