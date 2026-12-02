package redismq

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

const payloadField = "payload"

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
	res, err := c.rdb.XReadGroup(ctx, &redis.XReadGroupArgs{
		Group:    group,
		Consumer: consumer,
		Streams:  []string{stream, ">"},
		Count:    1,
		Block:    block,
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
