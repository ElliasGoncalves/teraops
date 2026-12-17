package protocol

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"teraops/agent/internal/state"
)

type signer struct{ priv ed25519.PrivateKey }

func (s signer) envelope(t *testing.T, cmd Command) Envelope {
	t.Helper()
	raw, _ := json.Marshal(cmd)
	return Envelope{
		Type:      "command",
		Payload:   base64.RawURLEncoding.EncodeToString(raw),
		Signature: base64.RawURLEncoding.EncodeToString(ed25519.Sign(s.priv, raw)),
	}
}

func setup(t *testing.T) (signer, *Verifier, time.Time) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	now := time.Unix(1_700_000_000, 0)
	v := &Verifier{Key: pub, DeviceID: "dev_1", Nonces: state.New(""), Now: func() time.Time { return now }}
	return signer{priv}, v, now
}

func cmdAt(now time.Time) Command {
	return Command{V: 1, ID: "cmd_1", DeviceID: "dev_1", Action: "reboot", Params: map[string]any{},
		Nonce: "abc123", IssuedAt: now.Unix(), ExpiresAt: now.Unix() + 120}
}

func TestVerifyAcceptsValidCommandOnce(t *testing.T) {
	s, v, now := setup(t)
	env := s.envelope(t, cmdAt(now))
	cmd, err := v.Verify(env)
	if err != nil || cmd.Action != "reboot" {
		t.Fatalf("verify: %v %+v", err, cmd)
	}
	if _, err := v.Verify(env); !errors.Is(err, ErrReplay) {
		t.Fatalf("replay must fail, got %v", err)
	}
}

func TestVerifyRejectsTampering(t *testing.T) {
	s, v, now := setup(t)
	env := s.envelope(t, cmdAt(now))
	other := cmdAt(now)
	other.Action = "shutdown"
	raw, _ := json.Marshal(other)
	env.Payload = base64.RawURLEncoding.EncodeToString(raw)
	if _, err := v.Verify(env); !errors.Is(err, ErrSignature) {
		t.Fatalf("tampered payload must fail, got %v", err)
	}
}

func TestVerifyRejectsOtherKey(t *testing.T) {
	_, v, now := setup(t)
	_, otherPriv, _ := ed25519.GenerateKey(rand.Reader)
	env := signer{otherPriv}.envelope(t, cmdAt(now))
	if _, err := v.Verify(env); !errors.Is(err, ErrSignature) {
		t.Fatalf("foreign key must fail, got %v", err)
	}
}

func TestVerifyRejectsOtherDevice(t *testing.T) {
	s, v, now := setup(t)
	c := cmdAt(now)
	c.DeviceID = "dev_2"
	if _, err := v.Verify(s.envelope(t, c)); !errors.Is(err, ErrDevice) {
		t.Fatalf("got %v", err)
	}
}

func TestVerifyRejectsExpiredAndFuture(t *testing.T) {
	s, v, now := setup(t)
	c := cmdAt(now.Add(-10 * time.Minute))
	if _, err := v.Verify(s.envelope(t, c)); !errors.Is(err, ErrExpired) {
		t.Fatalf("expired: got %v", err)
	}
	c = cmdAt(now.Add(5 * time.Minute))
	c.Nonce = "future"
	if _, err := v.Verify(s.envelope(t, c)); !errors.Is(err, ErrExpired) {
		t.Fatalf("future: got %v", err)
	}
	// Within the skew tolerance it passes.
	c = cmdAt(now.Add(20 * time.Second))
	c.Nonce = "skew"
	if _, err := v.Verify(s.envelope(t, c)); err != nil {
		t.Fatalf("small skew: %v", err)
	}
}

func TestVerifyRejectsBadVersionAndGarbage(t *testing.T) {
	s, v, now := setup(t)
	c := cmdAt(now)
	c.V = 2
	if _, err := v.Verify(s.envelope(t, c)); !errors.Is(err, ErrFormat) {
		t.Fatalf("version: got %v", err)
	}
	if _, err := v.Verify(Envelope{Payload: "!!!", Signature: "x"}); err == nil {
		t.Fatal("garbage must fail")
	}
}

func TestNoncesPersistAcrossRestart(t *testing.T) {
	path := t.TempDir() + "/state.json"
	st := state.New(path)
	st.DeviceID, st.DeviceToken, st.ServerPublicKey = "dev_1", "tok", "key"
	now := time.Unix(1_700_000_000, 0)
	if ok, err := st.UseNonce("n1", now.Unix()+120, now); !ok || err != nil {
		t.Fatalf("first use: %v %v", ok, err)
	}
	reloaded, err := state.Load(path)
	if err != nil {
		t.Fatal(err)
	}
	if ok, _ := reloaded.UseNonce("n1", now.Unix()+120, now); ok {
		t.Fatal("nonce must survive a restart")
	}
}
