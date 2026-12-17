package client

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"

	"teraops/agent/internal/actions"
	"teraops/agent/internal/collect"
	"teraops/agent/internal/config"
	"teraops/agent/internal/execx"
	"teraops/agent/internal/nvidia"
	"teraops/agent/internal/protocol"
	"teraops/agent/internal/state"
	"teraops/agent/internal/updates"
)

const gpuCSV = "0, GPU-aaaa, NVIDIA GeForce RTX 3070, 70, 109, 110, 100, 240, 220, 98, 7000, 8192, 50, 550.1\n"

type fakeServer struct {
	priv     ed25519.PrivateKey
	messages chan map[string]any
	conn     chan *websocket.Conn
}

func (f *fakeServer) handler(t *testing.T) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer device-token" {
			http.Error(w, "no", http.StatusUnauthorized)
			return
		}
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		f.conn <- c
		for {
			_, raw, err := c.Read(context.Background())
			if err != nil {
				return
			}
			var m map[string]any
			_ = json.Unmarshal(raw, &m)
			f.messages <- m
		}
	})
}

func (f *fakeServer) command(cmd protocol.Command, key ed25519.PrivateKey) []byte {
	raw, _ := json.Marshal(cmd)
	env, _ := json.Marshal(protocol.Envelope{Type: "command",
		Payload:   base64.RawURLEncoding.EncodeToString(raw),
		Signature: base64.RawURLEncoding.EncodeToString(ed25519.Sign(key, raw))})
	return env
}

func (f *fakeServer) next(t *testing.T, kind string) map[string]any {
	t.Helper()
	deadline := time.After(10 * time.Second)
	for {
		select {
		case m := <-f.messages:
			if m["type"] == kind {
				return m
			}
		case <-deadline:
			t.Fatalf("no %s message", kind)
		}
	}
}

func TestClientEndToEnd(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	srv := &fakeServer{priv: priv, messages: make(chan map[string]any, 100), conn: make(chan *websocket.Conn, 1)}
	ts := httptest.NewServer(srv.handler(t))
	defer ts.Close()

	cfg := config.Default()
	cfg.Server = ts.URL
	cfg.Actions[config.ActionSetPowerLimit] = true
	cfg.Actions[config.ActionShutdown] = true
	if err := cfg.Validate(); err != nil {
		t.Fatal(err)
	}
	fake := execx.NewFake()
	fake.Responses["nvidia-smi --query-gpu"] = execx.Result{Stdout: gpuCSV}
	fake.Missing["apt"] = true
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	st := state.New(t.TempDir() + "/state.json")
	st.DeviceID, st.DeviceToken = "dev_1", "device-token"
	checker := &updates.Checker{Runner: fake, GOOS: "linux"}
	gpu := &nvidia.Client{Runner: fake, Binary: "nvidia-smi"}
	c := &Client{
		Cfg: cfg, State: st, Updates: checker, Log: log, Hostname: "test", GOOS: "linux",
		Collector: &collect.Collector{Cfg: cfg, Runner: fake, GPU: gpu, Log: log, GOOS: "linux"},
		Executor:  &actions.Executor{Cfg: cfg, Runner: fake, GPU: gpu, Updates: checker, GOOS: "linux", Log: log},
		Verifier:  &protocol.Verifier{Key: pub, DeviceID: "dev_1", Nonces: st},
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = c.Run(ctx) }()

	hello := srv.next(t, "hello")
	caps := hello["capabilities"].(map[string]any)
	if caps["dry_run"] != true || len(caps["actions"].([]any)) != 2 {
		t.Fatalf("capabilities %v", caps)
	}
	metrics := srv.next(t, "metrics")
	gpus := metrics["data"].(map[string]any)["gpus"].([]any)
	if gpus[0].(map[string]any)["uuid"] != "GPU-aaaa" {
		t.Fatalf("metrics %v", metrics)
	}
	report := srv.next(t, "report")
	if report["data"].(map[string]any)["updates"].(map[string]any)["error"] == "" {
		t.Fatal("missing apt must be reported as an error")
	}

	conn := <-srv.conn
	now := time.Now().Unix()
	cmd := protocol.Command{V: 1, ID: "cmd_1", DeviceID: "dev_1", Action: "set_power_limit",
		Params: map[string]any{"gpu_uuid": "GPU-aaaa", "watts": 150}, Nonce: "n1", IssuedAt: now, ExpiresAt: now + 120}
	_ = conn.Write(ctx, websocket.MessageText, srv.command(cmd, priv))
	res := srv.next(t, "result")
	if res["command_id"] != "cmd_1" || res["status"] != "succeeded" || res["dry_run"] != true ||
		!strings.Contains(res["message"].(string), "nvidia-smi -i GPU-aaaa -pl 150") {
		t.Fatalf("result %v", res)
	}
	// Replay: rejected with a result.
	_ = conn.Write(ctx, websocket.MessageText, srv.command(cmd, priv))
	res = srv.next(t, "result")
	if res["status"] != "rejected" || !strings.Contains(res["message"].(string), "nonce") {
		t.Fatalf("replay result %v", res)
	}
	// Forged signature: ignored, no result.
	_, otherPriv, _ := ed25519.GenerateKey(rand.Reader)
	forged := cmd
	forged.ID, forged.Nonce, forged.Action = "cmd_2", "n2", "shutdown"
	_ = conn.Write(ctx, websocket.MessageText, srv.command(forged, otherPriv))
	// Disabled action: rejected.
	disabled := cmd
	disabled.ID, disabled.Nonce, disabled.Action = "cmd_3", "n3", "reboot"
	_ = conn.Write(ctx, websocket.MessageText, srv.command(disabled, priv))
	res = srv.next(t, "result")
	if res["command_id"] != "cmd_3" || res["status"] != "rejected" {
		t.Fatalf("expected only the reboot rejection (forged command ignored), got %v", res)
	}
	for _, line := range fake.Lines() {
		if strings.HasPrefix(line, "systemctl") || strings.Contains(line, "-pl") {
			t.Fatalf("dry run executed %q", line)
		}
	}
}

func TestWSURL(t *testing.T) {
	cases := map[string]string{
		"http://127.0.0.1:7951":       "ws://127.0.0.1:7951/v1/agent/ws",
		"https://ops.example.com/":    "wss://ops.example.com/v1/agent/ws",
		"https://ops.example.com/api": "wss://ops.example.com/api/v1/agent/ws",
	}
	for in, want := range cases {
		got, err := WSURL(in)
		if err != nil || got != want {
			t.Fatalf("%s: got %s %v", in, got, err)
		}
	}
	if _, err := WSURL("ftp://x"); err == nil {
		t.Fatal("ftp must fail")
	}
}
