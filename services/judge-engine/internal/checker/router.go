package checker

import (
	"context"
	"fmt"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type Router struct {
	checkers map[contract.CheckerMode]Checker
}

var _ Checker = (*Router)(nil)

func NewRouter() *Router {
	r := &Router{
		checkers: make(map[contract.CheckerMode]Checker, 3),
	}
	r.Register(contract.CheckerModeStandard, StandardChecker{})
	r.Register(contract.CheckerModeFloatTolerance, FloatToleranceChecker{})
	return r
}

func (r *Router) Register(mode contract.CheckerMode, c Checker) {
	if r.checkers == nil {
		r.checkers = make(map[contract.CheckerMode]Checker)
	}
	if c == nil {
		delete(r.checkers, mode)
		return
	}
	r.checkers[mode] = c
}

func (r *Router) Supports(mode contract.CheckerMode) bool {
	if mode == "" {
		mode = contract.CheckerModeStandard
	}
	_, ok := r.checkers[mode]
	return ok
}

func (r *Router) Check(ctx context.Context, req CheckRequest) (CheckResult, error) {
	mode := req.Spec.Mode
	if mode == "" {
		mode = contract.CheckerModeStandard
	}
	c, ok := r.checkers[mode]
	if !ok {
		return CheckResult{Verdict: contract.VerdictSE}, fmt.Errorf("unsupported checker mode %q", mode)
	}
	return c.Check(ctx, req)
}
