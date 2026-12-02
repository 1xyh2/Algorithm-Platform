package transport

import (
	"context"
	"time"
)

type Message struct {
	Stream  string
	ID      string
	Payload []byte
}

type DLQRecord struct {
	Stream        string
	MessageID     string
	JobID         string
	DeliveryCount int64
	Reason        string
	Timestamp     time.Time
	RawPayload    []byte
}

type JobTransport interface {
	EnsureGroups(ctx context.Context, streams []string, group string) error
	ReadLane(ctx context.Context, stream, group, consumer string, block time.Duration) (*Message, error)
	PublishResult(ctx context.Context, replyTo string, payload []byte) error
	Ack(ctx context.Context, stream, group, msgID string) error
	RenewLease(ctx context.Context, stream, group, consumer, msgID string) error
	AutoClaim(ctx context.Context, stream, group, consumer string, minIdle time.Duration, start string, count int64) ([]*Message, string, error)
	PendingDeliveryCount(ctx context.Context, stream, group, msgID string) (int64, error)
	PublishDLQ(ctx context.Context, record DLQRecord) error
	Ping(ctx context.Context) error
}
