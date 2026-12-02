package executor

import (
	"context"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type EventSink func(ctx context.Context, event contract.ResultEvent) error

type Outcome struct {
	Verdict  contract.Verdict
	Language contract.LanguageID
}

type JobExecutor interface {
	Execute(ctx context.Context, env contract.JobEnvelope, emit EventSink) (Outcome, error)
}

type Registry struct {
	handlers map[contract.JobType]JobExecutor
}

func NewRegistry() *Registry {
	return &Registry{
		handlers: make(map[contract.JobType]JobExecutor),
	}
}

func (r *Registry) Register(jobType contract.JobType, exec JobExecutor) {
	r.handlers[jobType] = exec
}

func (r *Registry) Lookup(jobType contract.JobType) (JobExecutor, bool) {
	exec, ok := r.handlers[jobType]
	return exec, ok
}
