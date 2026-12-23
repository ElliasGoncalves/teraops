// Package client keeps the outbound WebSocket to the API: hello, metrics, reports, commands, results.
package client

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"

	"teraops/agent/internal/actions"
	"teraops/agent/internal/collect"
	"teraops/agent/internal/config"
	"teraops/agent/internal/protocol"
	"teraops/agent/internal/state"
	"teraops/agent/internal/updates"
)

// Version of the agent, set at build time.
var Version = "0.2.2"

// Client runs the agent loop.
type Client struct {
	Cfg       *config.Config
	State     *state.State
	Collector *collect.Collector
	Updates   *updates.Checker
	Executor  *actions.Executor
	Verifier  *protocol.Verifier
	Log       *slog.Logger
	Hostname  string
	GOOS      string

	actionMu sync.Mutex // one action at a time
}

// Close codes the server uses for permanent problems.
const (
	closeUnauthorized = 4401
	closeRemoved      = 4403
	closeReplaced     = 4409
)

// WSURL turns the server URL into the WebSocket endpoint.
func WSURL(server string) (string, error) {
	u, err := url.Parse(strings.TrimRight(server, "/"))
	if err != nil {
		return "", err
	}
	switch u.Scheme {
	case "http":
		u.Scheme = "ws"
	case "https":
		u.Scheme = "wss"
	default:
		return "", fmt.Errorf("unsupported scheme %q", u.Scheme)
	}
	u.Path = strings.TrimRight(u.Path, "/") + "/v1/agent/ws"
	return u.String(), nil
}

// Run connects and reconnects until ctx ends.
func (c *Client) Run(ctx context.Context) error {
	backoff := 2 * time.Second
	for {
		started := time.Now()
		err := c.session(ctx)
		if ctx.Err() != nil {
			return nil
		}
		code := websocket.CloseStatus(err)
		wait := backoff
		switch code {
		case closeUnauthorized, closeRemoved:
			c.Log.Error("server rejected this device; pair it again", "close_code", int(code))
			wait = 5 * time.Minute
		case closeReplaced:
			c.Log.Warn("another agent connected with this device's token")
			wait = time.Minute
		default:
			c.Log.Warn("disconnected", "error", errString(err))
		}
		if time.Since(started) > time.Minute {
			backoff = 2 * time.Second // the session was healthy: reconnect quickly
		} else if backoff < time.Minute {
			backoff *= 2
		}
		jitter := time.Duration(rand.Int64N(int64(wait / 4)))
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(wait + jitter):
		}
	}
}

func (c *Client) session(ctx context.Context) error {
	endpoint, err := WSURL(c.Cfg.Server)
	if err != nil {
		return err
	}
	dialCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	header := http.Header{}
	header.Set("Authorization", "Bearer "+c.State.DeviceToken)
	header.Set("User-Agent", "teraops-agent/"+Version)
	conn, _, err := websocket.Dial(dialCtx, endpoint, &websocket.DialOptions{HTTPHeader: header})
	if err != nil {
		return err
	}
	defer conn.CloseNow()
	conn.SetReadLimit(1 << 20)
	c.Log.Info("connected", "server", c.Cfg.Server, "dry_run", c.Executor.DryRun())

	sctx, stop := context.WithCancel(ctx)
	defer stop()
	send := func(v any) error {
		raw, err := json.Marshal(v)
		if err != nil {
			return err
		}
		wctx, cancel := context.WithTimeout(sctx, 15*time.Second)
		defer cancel()
		return conn.Write(wctx, websocket.MessageText, raw)
	}
	if err := send(c.hello()); err != nil {
		return err
	}
	reportNow := make(chan struct{}, 1)
	reportNow <- struct{}{}
	go c.metricsLoop(sctx, send)
	go c.reportLoop(sctx, send, reportNow)
	for {
		_, raw, err := conn.Read(sctx)
		if err != nil {
			return err
		}
		var env protocol.Envelope
		if json.Unmarshal(raw, &env) != nil {
			continue
		}
		switch env.Type {
		case "welcome":
			c.Log.Info("welcome", "device_id", env.DeviceID)
		case "request_report":
			select {
			case reportNow <- struct{}{}:
			default:
			}
		case "command":
			go c.handleCommand(sctx, env, send)
		case "error":
			c.Log.Warn("server reported an error", "message", env.Message)
		}
	}
}

func (c *Client) hello() map[string]any {
	return map[string]any{
		"type": "hello", "agent_version": Version, "os": c.GOOS, "hostname": c.Hostname,
		"capabilities": c.Executor.Capabilities(),
	}
}

func (c *Client) metricsLoop(ctx context.Context, send func(any) error) {
	ticker := time.NewTicker(c.Cfg.MetricsInterval.Duration)
	defer ticker.Stop()
	for {
		cctx, cancel := context.WithTimeout(ctx, 12*time.Second)
		sample := c.Collector.Collect(cctx)
		cancel()
		if err := send(map[string]any{"type": "metrics", "data": sample}); err != nil {
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (c *Client) reportLoop(ctx context.Context, send func(any) error, now <-chan struct{}) {
	ticker := time.NewTicker(c.Cfg.ReportInterval.Duration)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		case <-now:
		}
		inv := c.Collector.Inventory(ctx)
		rep := c.Updates.Check(ctx)
		if ctx.Err() != nil {
			return
		}
		c.Log.Info("report", "updates", len(rep.Items), "update_error", rep.Error)
		if err := send(map[string]any{"type": "report", "data": map[string]any{"inventory": inv, "updates": rep}}); err != nil {
			return
		}
	}
}

func (c *Client) handleCommand(ctx context.Context, env protocol.Envelope, send func(any) error) {
	cmd, err := c.Verifier.Verify(env)
	if err != nil {
		c.Log.Warn("command rejected", "error", err, "command_id", cmd.ID)
		// Reply only when the signature was valid (otherwise the id cannot be trusted).
		if cmd.ID != "" && !errors.Is(err, protocol.ErrSignature) {
			_ = send(protocol.Result{Type: "result", CommandID: cmd.ID, Status: "rejected", Message: err.Error(),
				DryRun: c.Executor.DryRun()})
		}
		return
	}
	c.actionMu.Lock()
	defer c.actionMu.Unlock()
	c.Log.Info("command", "id", cmd.ID, "action", cmd.Action, "dry_run", c.Executor.DryRun())
	res, after := c.Executor.Execute(ctx, cmd)
	c.Log.Info("result", "id", cmd.ID, "status", res.Status, "message", res.Message)
	_ = send(res)
	if after != nil {
		time.Sleep(2 * time.Second) // let the result reach the server
		after()
	}
}

func errString(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}
