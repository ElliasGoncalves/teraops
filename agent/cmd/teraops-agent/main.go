// Command teraops-agent reports metrics and updates to TeraOps and runs allowlisted actions.
//
// Usage:
//
//	teraops-agent pair --server URL --code CODE [--config PATH]
//	teraops-agent run [--config PATH] [--dry-run]
//	teraops-agent collect [--config PATH]
//	teraops-agent check-config [--config PATH]
//	teraops-agent version
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"runtime"
	"strings"
	"syscall"
	"time"

	"teraops/agent/internal/actions"
	"teraops/agent/internal/client"
	"teraops/agent/internal/collect"
	"teraops/agent/internal/config"
	"teraops/agent/internal/execx"
	"teraops/agent/internal/nvidia"
	"teraops/agent/internal/protocol"
	"teraops/agent/internal/state"
	"teraops/agent/internal/updates"
)

func defaultConfigPath() string {
	if runtime.GOOS == "windows" {
		return `C:\ProgramData\TeraOps\agent.yaml`
	}
	return "/etc/teraops/agent.yaml"
}

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	var err error
	switch os.Args[1] {
	case "pair":
		err = cmdPair(os.Args[2:], log)
	case "run":
		err = cmdRun(os.Args[2:], log)
	case "collect":
		err = cmdCollect(os.Args[2:], log)
	case "check-config":
		err = cmdCheck(os.Args[2:])
	case "version", "--version", "-v":
		fmt.Println("teraops-agent", client.Version, runtime.GOOS+"/"+runtime.GOARCH)
	default:
		usage()
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, `teraops-agent commands:
  pair --server URL --code CODE [--config PATH]   pair this device (writes config and state)
  run [--config PATH] [--dry-run]                 connect and report; --dry-run never executes actions
  collect [--config PATH]                         print one metrics sample as JSON
  check-config [--config PATH]                    validate agent.yaml
  version`)
}

func cmdPair(args []string, log *slog.Logger) error {
	fs := flag.NewFlagSet("pair", flag.ExitOnError)
	server := fs.String("server", "", "TeraOps API URL, for example http://<SERVER_HOST>:7951")
	code := fs.String("code", "", "pairing code from Add device")
	cfgPath := fs.String("config", defaultConfigPath(), "path of agent.yaml")
	_ = fs.Parse(args)
	if *server == "" || *code == "" {
		return errors.New("--server and --code are required")
	}
	cfg, err := config.Load(*cfgPath)
	if errors.Is(err, os.ErrNotExist) {
		cfg = config.Default()
		cfg.Server = *server
		if err := cfg.Save(*cfgPath); err != nil {
			return fmt.Errorf("write config: %w", err)
		}
		cfg, err = config.Load(*cfgPath)
		log.Info("created config with dry_run enabled and every action disabled", "path", *cfgPath)
	}
	if err != nil {
		return err
	}
	if cfg.Server != strings.TrimRight(*server, "/") && cfg.Server != *server {
		return fmt.Errorf("config %s points to %s; edit it or pass that server", *cfgPath, cfg.Server)
	}
	host, _ := os.Hostname()
	body, _ := json.Marshal(map[string]string{"code": *code, "hostname": host, "os": runtime.GOOS,
		"agent_version": client.Version})
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimRight(*server, "/")+"/v1/agent/pair",
		bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return fmt.Errorf("contact server: %w", err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode != http.StatusCreated {
		var e struct {
			Error struct{ Message string } `json:"error"`
		}
		_ = json.Unmarshal(raw, &e)
		return fmt.Errorf("pairing failed (%d): %s", resp.StatusCode, e.Error.Message)
	}
	var out struct {
		Data struct {
			DeviceID        string `json:"device_id"`
			DeviceToken     string `json:"device_token"`
			ServerPublicKey string `json:"server_public_key"`
		} `json:"data"`
	}
	if err := json.Unmarshal(raw, &out); err != nil || out.Data.DeviceToken == "" {
		return errors.New("unexpected pairing response")
	}
	if _, err := protocol.DecodeKey(out.Data.ServerPublicKey); err != nil {
		return err
	}
	st := state.New(cfg.StatePath())
	st.DeviceID, st.DeviceToken, st.ServerPublicKey = out.Data.DeviceID, out.Data.DeviceToken, out.Data.ServerPublicKey
	st.Server, st.PairedAt = *server, time.Now().UTC()
	if err := st.Save(); err != nil {
		return fmt.Errorf("write state: %w", err)
	}
	fmt.Printf("Paired as %s. State written to %s.\nStart the agent with: teraops-agent run --config %s\n",
		st.DeviceID, cfg.StatePath(), *cfgPath)
	return nil
}

type parts struct {
	cfg       *config.Config
	runner    execx.Runner
	collector *collect.Collector
	checker   *updates.Checker
	executor  *actions.Executor
}

func build(cfgPath string, forceDryRun bool, log *slog.Logger) (*parts, error) {
	cfg, err := config.Load(cfgPath)
	if err != nil {
		return nil, err
	}
	runner := execx.OS{}
	checker := &updates.Checker{Runner: runner, GOOS: runtime.GOOS, NeverUpgrade: cfg.Updates.NeverUpgrade}
	return &parts{
		cfg: cfg, runner: runner, checker: checker,
		collector: collect.New(cfg, runner, log),
		executor: &actions.Executor{Cfg: cfg, Runner: runner, GOOS: runtime.GOOS, ForceDryRun: forceDryRun, Log: log,
			GPU: &nvidia.Client{Runner: runner, Binary: cfg.NvidiaSMI}, Updates: checker},
	}, nil
}

func cmdRun(args []string, log *slog.Logger) error {
	fs := flag.NewFlagSet("run", flag.ExitOnError)
	cfgPath := fs.String("config", defaultConfigPath(), "path of agent.yaml")
	dryRun := fs.Bool("dry-run", false, "log actions as \"would run\" and never execute them")
	_ = fs.Parse(args)
	p, err := build(*cfgPath, *dryRun, log)
	if err != nil {
		return err
	}
	if p.cfg.Server == "" {
		return errors.New("server is not set in the config")
	}
	st, err := state.Load(p.cfg.StatePath())
	if err != nil {
		return fmt.Errorf("read state (pair first): %w", err)
	}
	key, err := protocol.DecodeKey(st.ServerPublicKey)
	if err != nil {
		return err
	}
	host, _ := os.Hostname()
	c := &client.Client{
		Cfg: p.cfg, State: st, Collector: p.collector, Updates: p.checker, Executor: p.executor, Log: log,
		Hostname: host, GOOS: runtime.GOOS,
		Verifier: &protocol.Verifier{Key: key, DeviceID: st.DeviceID, Nonces: st},
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	log.Info("starting", "version", client.Version, "device_id", st.DeviceID, "dry_run", p.executor.DryRun(),
		"actions", strings.Join(p.cfg.EnabledActions(), ","))
	return c.Run(ctx)
}

func cmdCollect(args []string, log *slog.Logger) error {
	fs := flag.NewFlagSet("collect", flag.ExitOnError)
	cfgPath := fs.String("config", "", "path of agent.yaml (optional)")
	_ = fs.Parse(args)
	cfg := config.Default()
	if *cfgPath != "" {
		var err error
		if cfg, err = config.Load(*cfgPath); err != nil {
			return err
		}
	}
	c := collect.New(cfg, execx.OS{}, log)
	time.Sleep(time.Second) // let CPU usage and network rates settle
	c.Collect(context.Background())
	time.Sleep(time.Second)
	out := map[string]any{"metrics": c.Collect(context.Background()), "inventory": c.Inventory(context.Background())}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(out)
}

func cmdCheck(args []string) error {
	fs := flag.NewFlagSet("check-config", flag.ExitOnError)
	cfgPath := fs.String("config", defaultConfigPath(), "path of agent.yaml")
	_ = fs.Parse(args)
	cfg, err := config.Load(*cfgPath)
	if err != nil {
		return err
	}
	fmt.Printf("OK: server=%s dry_run=%v actions=[%s] services=%d pre_stop=%d\n", cfg.Server, cfg.DryRun,
		strings.Join(cfg.EnabledActions(), ","), len(cfg.Services), len(cfg.PreStop))
	return nil
}
