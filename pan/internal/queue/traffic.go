package queue

import (
	"errors"
	"os"
	"pandl/internal/engine"
	"path/filepath"
	"time"
)

// WebPolicy lives only in memory. The web process persists the schedule and
// restores it before the queue can start. Native clients retain their settings.
type WebPolicy struct {
	Down, Up, PerTask                  int64
	Slots, Connections, Retries, Delay int
	Stage                              string
	Blocked                            bool
	Routes                             map[string]Route
}
type Route struct {
	Device, Address string
	Invalid         bool
}
type Traffic struct {
	policy   *WebPolicy
	external map[string]*engine.RateLimiter
}

func (m *Manager) route(provider string) Route {
	if m.traffic.policy == nil {
		return Route{}
	}
	return policyRoute(*m.traffic.policy, provider)
}
func policyRoute(p WebPolicy, provider string) Route {
	routes := p.Routes
	if r, ok := routes[provider]; ok {
		return r
	}
	return routes["default"]
}
func (m *Manager) ApplyPolicy(p WebPolicy) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.traffic.external == nil {
		m.traffic.external = make(map[string]*engine.RateLimiter)
	}
	for id, j := range m.jobs {
		t := m.tasks[id]
		// j.route is the immutable policy at admission.
		if p.Blocked || j.route != policyRoute(p, t.Provider) {
			m.pauseLocked(t)
		}
		if j.local != nil {
			j.local.SetRate(p.PerTask)
		}
	}
	m.traffic.policy = &p
	for _, l := range m.traffic.external {
		l.SetRate(p.PerTask)
	}
	for _, l := range m.ownLimiters {
		if u, ok := l.(interface{ SetUploadLimit(int64) }); ok {
			u.SetUploadLimit(p.Up)
		}
	}
	m.limitLocked()
	m.scheduleLocked()
}
func (m *Manager) External(action, key string, n int) (int64, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	p := m.traffic.policy
	if p == nil {
		return 0, errors.New("调度策略尚未加载")
	}
	l := m.traffic.external[key]
	switch action {
	case "acquire":
		if l != nil {
			return 1, nil
		}
		if p.Blocked || len(m.jobs)+len(m.traffic.external) >= p.Slots {
			return 0, nil
		}
		m.traffic.external[key] = engine.NewRateLimiter(p.PerTask)
		m.limitLocked()
		return 1, nil
	case "release":
		delete(m.traffic.external, key)
		m.limitLocked()
		m.scheduleLocked()
		return 1, nil
	case "take":
		if l == nil || p.Blocked {
			return 0, errors.New("下载已暂停")
		}
		return max(l.Take(n), m.limiter.Take(n)).Microseconds(), nil
	}
	return 0, errors.New("非法调度操作")
}
func (m *Manager) Priority(id string, priority int) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	t := m.tasks[id]
	if t == nil {
		return ErrNotFound
	}
	t.Priority = priority
	m.saveLocked()
	m.events.TaskUpdated(m.viewLocked(t))
	return nil
}
func (t *Task) partial() string {
	if t.Stage != "" {
		return filepath.Join(t.Stage, t.ID+partialExt)
	}
	return t.FilePath + partialExt
}
func (m *Manager) blocked(t *Task) bool {
	p := m.traffic.policy
	if p == nil {
		return false
	}
	r := m.route(t.Provider)
	return p.Blocked || r.Invalid || ((t.Provider == "torrent" || t.Provider == "telegram") && r != (Route{}))
}
func (m *Manager) webReady() bool {
	return m.traffic.policy != nil || os.Getenv("UMD_WEB_QUEUE") != "1"
}
func (m *Manager) retryDelay(n int) time.Duration {
	if p := m.traffic.policy; p != nil {
		return time.Duration(p.Delay) * time.Second
	}
	return retryDelay(n)
}
