package lang

import "github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"

type Registry struct {
	order    []contract.LanguageID
	profiles map[contract.LanguageID]Profile
}

func NewRegistry() *Registry {
	return &Registry{
		profiles: make(map[contract.LanguageID]Profile),
	}
}

func NewDefaultRegistry() *Registry {
	r := NewRegistry()
	r.Register(newCPPProfile(contract.LangCPP17, "C++17 (GCC 12)", "c++17"))
	r.Register(newCPPProfile(contract.LangCPP20, "C++20 (GCC 12)", "c++20"))
	r.Register(newPythonProfile())
	r.Register(newJavaProfile())
	r.Register(newGoProfile())
	return r
}

func (r *Registry) Register(p Profile) {
	if _, exists := r.profiles[p.ID]; !exists {
		r.order = append(r.order, p.ID)
	}
	r.profiles[p.ID] = p
}

func (r *Registry) Lookup(id contract.LanguageID) (Profile, bool) {
	p, ok := r.profiles[id]
	return p, ok
}

func (r *Registry) List() []contract.LanguageInfo {
	out := make([]contract.LanguageInfo, 0, len(r.order))
	for _, id := range r.order {
		out = append(out, r.profiles[id].Info)
	}
	return out
}
