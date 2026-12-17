// Package execx runs external commands behind an interface so tests can use fakes.
package execx

import (
	"bytes"
	"context"
	"errors"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// Result of a command.
type Result struct {
	Stdout   string
	Stderr   string
	ExitCode int
}

// Runner runs a command with arguments (never through a shell).
type Runner interface {
	Run(ctx context.Context, env []string, name string, args ...string) (Result, error)
	LookPath(name string) (string, error)
}

// OS runs real commands.
type OS struct{}

// Run executes the command and captures its output.
func (OS) Run(ctx context.Context, env []string, name string, args ...string) (Result, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	if len(env) > 0 {
		cmd.Env = append(os.Environ(), env...)
	}
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	err := cmd.Run()
	res := Result{Stdout: out.String(), Stderr: errb.String()}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		res.ExitCode = exitErr.ExitCode()
	}
	return res, err
}

// LookPath finds an executable.
func (OS) LookPath(name string) (string, error) { return exec.LookPath(name) }

// Call is one recorded invocation of a Fake.
type Call struct {
	Name string
	Args []string
	Env  []string
}

// String renders the call like a command line.
func (c Call) String() string { return strings.TrimSpace(c.Name + " " + strings.Join(c.Args, " ")) }

// Fake records calls and returns scripted results keyed by command line prefix.
type Fake struct {
	mu        sync.Mutex
	Calls     []Call
	Responses map[string]Result // key: "name arg1 arg2" prefix
	Errors    map[string]error
	Delay     map[string]time.Duration
	Missing   map[string]bool // executables LookPath should not find
}

// NewFake returns an empty Fake.
func NewFake() *Fake {
	return &Fake{Responses: map[string]Result{}, Errors: map[string]error{}, Delay: map[string]time.Duration{},
		Missing: map[string]bool{}}
}

// Run records the call and returns the longest matching scripted response.
func (f *Fake) Run(ctx context.Context, env []string, name string, args ...string) (Result, error) {
	call := Call{Name: name, Args: append([]string(nil), args...), Env: env}
	f.mu.Lock()
	f.Calls = append(f.Calls, call)
	line := call.String()
	var best string
	for key := range f.Responses {
		if strings.HasPrefix(line, key) && len(key) > len(best) {
			best = key
		}
	}
	for key := range f.Errors {
		if strings.HasPrefix(line, key) && len(key) > len(best) {
			best = key
		}
	}
	res, err, delay := f.Responses[best], f.Errors[best], f.Delay[best]
	f.mu.Unlock()
	if delay > 0 {
		select {
		case <-time.After(delay):
		case <-ctx.Done():
			return Result{ExitCode: -1}, ctx.Err()
		}
	}
	return res, err
}

// LookPath succeeds unless the name is marked missing.
func (f *Fake) LookPath(name string) (string, error) {
	if f.Missing[name] {
		return "", exec.ErrNotFound
	}
	return "/usr/bin/" + name, nil
}

// Lines returns every recorded call as a command line.
func (f *Fake) Lines() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]string, len(f.Calls))
	for i, c := range f.Calls {
		out[i] = c.String()
	}
	return out
}
