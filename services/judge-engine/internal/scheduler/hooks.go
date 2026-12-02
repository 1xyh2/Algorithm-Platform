package scheduler

import (
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

// Hooks receives scheduler lifecycle callbacks for metrics/observability wiring.
type Hooks interface {
	OnSlotActive(lane contract.Priority, delta int)
	OnLeaseRenewed(lane contract.Priority)
	OnRecovered(lane contract.Priority)
	OnDLQ(lane contract.Priority)
	OnJobCompleted(lane contract.Priority, jobType contract.JobType, language contract.LanguageID, verdict contract.Verdict, duration time.Duration)
}

// NopHooks is a no-op Hooks implementation used by default and safe to embed.
type NopHooks struct{}

func (NopHooks) OnSlotActive(contract.Priority, int) {}
func (NopHooks) OnLeaseRenewed(contract.Priority)    {}
func (NopHooks) OnRecovered(contract.Priority)       {}
func (NopHooks) OnDLQ(contract.Priority)             {}
func (NopHooks) OnJobCompleted(contract.Priority, contract.JobType, contract.LanguageID, contract.Verdict, time.Duration) {
}
