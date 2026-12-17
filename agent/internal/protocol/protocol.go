// Package protocol defines the WebSocket messages and verifies signed commands from the server.
package protocol

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"
)

// Version of the command format.
const Version = 1

// ClockSkew tolerated between the server and the agent.
const ClockSkew = 30 * time.Second

// Envelope is any message on the channel; Type selects the content.
type Envelope struct {
	Type      string `json:"type"`
	Payload   string `json:"payload,omitempty"`
	Signature string `json:"signature,omitempty"`
	DeviceID  string `json:"device_id,omitempty"`
	Message   string `json:"message,omitempty"`
}

// Command is the signed body.
type Command struct {
	V         int            `json:"v"`
	ID        string         `json:"id"`
	DeviceID  string         `json:"device_id"`
	Action    string         `json:"action"`
	Params    map[string]any `json:"params"`
	Nonce     string         `json:"nonce"`
	IssuedAt  int64          `json:"issued_at"`
	ExpiresAt int64          `json:"expires_at"`
}

// Result is sent back after a command.
type Result struct {
	Type      string         `json:"type"`
	CommandID string         `json:"command_id"`
	Status    string         `json:"status"` // succeeded, failed, rejected
	DryRun    bool           `json:"dry_run"`
	Message   string         `json:"message"`
	Details   map[string]any `json:"details,omitempty"`
}

// NonceStore remembers used nonces.
type NonceStore interface {
	UseNonce(nonce string, expires int64, now time.Time) (bool, error)
}

// Errors returned by Verify. The command id (when readable) is still returned so the agent can reply.
var (
	ErrSignature = errors.New("invalid signature")
	ErrDevice    = errors.New("command is for another device")
	ErrExpired   = errors.New("command expired")
	ErrReplay    = errors.New("command nonce already used")
	ErrFormat    = errors.New("malformed command")
)

// DecodeKey parses a base64url Ed25519 public key.
func DecodeKey(b64 string) (ed25519.PublicKey, error) {
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(b64, "="))
	if err != nil || len(raw) != ed25519.PublicKeySize {
		return nil, errors.New("invalid server public key")
	}
	return ed25519.PublicKey(raw), nil
}

// Verifier checks commands against the pinned server key.
type Verifier struct {
	Key      ed25519.PublicKey
	DeviceID string
	Nonces   NonceStore
	Now      func() time.Time
}

// Verify checks signature, target device, time window and replay, in that order.
func (v *Verifier) Verify(env Envelope) (Command, error) {
	var cmd Command
	payload, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(env.Payload, "="))
	if err != nil {
		return cmd, ErrFormat
	}
	sig, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(env.Signature, "="))
	if err != nil || len(sig) != ed25519.SignatureSize {
		return cmd, ErrSignature
	}
	if !ed25519.Verify(v.Key, payload, sig) {
		return cmd, ErrSignature
	}
	if err := json.Unmarshal(payload, &cmd); err != nil || cmd.V != Version || cmd.ID == "" || cmd.Nonce == "" {
		return cmd, ErrFormat
	}
	if cmd.DeviceID != v.DeviceID {
		return cmd, ErrDevice
	}
	now := time.Now()
	if v.Now != nil {
		now = v.Now()
	}
	if now.Add(-ClockSkew).Unix() > cmd.ExpiresAt || now.Add(ClockSkew).Unix() < cmd.IssuedAt {
		return cmd, ErrExpired
	}
	fresh, err := v.Nonces.UseNonce(cmd.Nonce, cmd.ExpiresAt, now)
	if err != nil {
		return cmd, fmt.Errorf("store nonce: %w", err)
	}
	if !fresh {
		return cmd, ErrReplay
	}
	return cmd, nil
}
