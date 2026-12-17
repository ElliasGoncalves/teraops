// Package state stores the pairing result (device id, token, pinned server key) and seen command nonces.
package state

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// State is persisted as JSON with owner-only permissions.
type State struct {
	DeviceID        string           `json:"device_id"`
	DeviceToken     string           `json:"device_token"`
	ServerPublicKey string           `json:"server_public_key"`
	Server          string           `json:"server"`
	PairedAt        time.Time        `json:"paired_at"`
	Nonces          map[string]int64 `json:"nonces"` // nonce -> expiry (unix seconds)

	mu   sync.Mutex
	path string
}

// Load reads the state file.
func Load(path string) (*State, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	s := &State{}
	if err := json.Unmarshal(raw, s); err != nil {
		return nil, err
	}
	if s.DeviceID == "" || s.DeviceToken == "" || s.ServerPublicKey == "" {
		return nil, errors.New("state file is incomplete; pair again")
	}
	if s.Nonces == nil {
		s.Nonces = map[string]int64{}
	}
	s.path = path
	return s, nil
}

// New creates a state bound to a file path.
func New(path string) *State { return &State{path: path, Nonces: map[string]int64{}} }

// Save writes the state atomically.
func (s *State) Save() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.saveLocked()
}

func (s *State) saveLocked() error {
	raw, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(s.path), 0o700); err != nil {
		return err
	}
	tmp := s.path + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, s.path)
}

// UseNonce records a nonce until its expiry. It returns false if the nonce was already used.
func (s *State) UseNonce(nonce string, expires int64, now time.Time) (bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for n, exp := range s.Nonces {
		if exp < now.Unix()-3600 {
			delete(s.Nonces, n)
		}
	}
	if _, seen := s.Nonces[nonce]; seen {
		return false, nil
	}
	s.Nonces[nonce] = expires
	if s.path == "" {
		return true, nil
	}
	return true, s.saveLocked()
}
