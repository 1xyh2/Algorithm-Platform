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

type JobTransport interface {
	EnsureGroups(ctx context.Context, streams []string, group string) error
	ReadLane(ctx context.Context, stream, group, consumer string, block time.Duration) (*Message, error)
	PublishResult(ctx context.Context, replyTo string, payload []byte) error
	Ack(ctx context.Context, stream, group, msgID string) error
	Ping(ctx context.Context) error
}
