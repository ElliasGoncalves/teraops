package nvidia

import (
	"context"
	"strings"
	"testing"

	"teraops/agent/internal/execx"
)

const sample = `0, GPU-11111111-2222-3333-4444-555555555555, NVIDIA GeForce GTX 1660 SUPER, 64, 78.52, 80.00, 70.00, 140.00, 125.00, 100, 5021, 6144, 60, 550.120
1, GPU-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee, NVIDIA GeForce RTX 3070, 71, 109.10, 110.00, 100.00, 240.00, 220.00, 98, 7400, 8192, [N/A], 550.120
2, GPU-ffffffff-0000-1111-2222-333333333333, NVIDIA GeForce RTX 3070, [Not Supported], [N/A], [N/A], [N/A], [N/A], [N/A], 0, 0, 8192, 30, 550.120
`

func TestParse(t *testing.T) {
	gpus, err := Parse(sample)
	if err != nil {
		t.Fatal(err)
	}
	if len(gpus) != 3 {
		t.Fatalf("want 3 GPUs, got %d", len(gpus))
	}
	g := gpus[1]
	if g.UUID != "GPU-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" || g.Index != 1 || g.Name != "NVIDIA GeForce RTX 3070" {
		t.Fatalf("unexpected identity %+v", g)
	}
	if *g.TemperatureC != 71 || *g.PowerW != 109.10 || *g.PowerLimitMaxW != 240 || *g.PowerDefaultW != 220 {
		t.Fatalf("unexpected values %+v", g)
	}
	if *g.MemoryTotalBytes != 8192*1024*1024 {
		t.Fatalf("memory total %d", *g.MemoryTotalBytes)
	}
	if g.FanPercent != nil {
		t.Fatalf("[N/A] fan must be nil")
	}
	if gpus[2].TemperatureC != nil || gpus[2].PowerW != nil {
		t.Fatalf("unsupported values must be nil")
	}
}

func TestQueryMissingBinary(t *testing.T) {
	fake := execx.NewFake()
	fake.Missing["nvidia-smi"] = true
	c := &Client{Runner: fake, Binary: "nvidia-smi"}
	if _, err := c.Query(context.Background()); err != ErrNotAvailable {
		t.Fatalf("want ErrNotAvailable, got %v", err)
	}
}

func TestQueryUsesCSV(t *testing.T) {
	fake := execx.NewFake()
	fake.Responses["nvidia-smi --query-gpu"] = execx.Result{Stdout: sample}
	c := &Client{Runner: fake, Binary: "nvidia-smi"}
	gpus, err := c.Query(context.Background())
	if err != nil || len(gpus) != 3 {
		t.Fatalf("query: %v %d", err, len(gpus))
	}
	if !strings.Contains(fake.Lines()[0], "--format=csv,noheader,nounits") {
		t.Fatalf("unexpected call %s", fake.Lines()[0])
	}
}

func TestValidateAndReduce(t *testing.T) {
	gpus, _ := Parse(sample)
	g := gpus[1]
	if err := ValidateLimit(g, 150); err != nil {
		t.Fatal(err)
	}
	if ValidateLimit(g, 99) == nil || ValidateLimit(g, 241) == nil {
		t.Fatal("out of range limits must fail")
	}
	if ValidateLimit(gpus[2], 150) == nil {
		t.Fatal("GPU without bounds must fail")
	}
	if w, _ := ReducedLimit(g, 70); w != 154 {
		t.Fatalf("70%% of 220 W = 154 W, got %d", w)
	}
	if w, _ := ReducedLimit(g, 40); w != 100 {
		t.Fatalf("reduction clamps at the minimum, got %d", w)
	}
	if w, _ := ReducedLimit(gpus[0], 100); w != 125 {
		t.Fatalf("100%% restores the default, got %d", w)
	}
}
