package metrics

import (
	"context"
	"strings"
	"testing"
	"time"
)

func TestProcParsers(t *testing.T) {
	busy, total := cpuStat(strings.NewReader("cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 2 3 4 5\n"))
	if busy != 150 || total != 1000 {
		t.Fatalf("cpu: busy %v total %v", busy, total)
	}
	used, ok := memUsed(strings.NewReader("MemTotal:  1000 kB\nMemFree: 100 kB\nMemAvailable:  400 kB\n"))
	if !ok || used != 600*1024 {
		t.Fatalf("mem: %v %v", used, ok)
	}
	rx, tx := netBytes(strings.NewReader("Inter-|\n face |bytes\n    lo: 999 1 0 0 0 0 0 0 999 1 0 0 0 0 0 0\n  eth0: 100 1 0 0 0 0 0 0 50 1 0 0 0 0 0 0\n"))
	if rx != 100 || tx != 50 {
		t.Fatalf("net: %v %v", rx, tx)
	}
	disks := "   8       0 sda 10 0 100 0 5 0 40 0 0 0 0\n   8       1 sda1 10 0 100 0 5 0 40 0 0 0 0\n" +
		" 259       0 nvme0n1 1 0 7 0 1 0 3 0 0 0 0\n 259       1 nvme0n1p1 1 0 7 0 1 0 3 0 0 0 0\n   7       0 loop0 1 0 9 0 0 0 0 0 0 0 0\n"
	if s := diskSectors(strings.NewReader(disks)); s != 150 {
		t.Fatalf("disk sectors: %v", s)
	}
}

func TestCountersNeedTwoReadings(t *testing.T) {
	c := &Collector{Host: "h", last: counters{values: map[string]float64{}}, busy: map[string][2]float64{}}
	if _, ok := c.share("cpu", 10, 100); ok {
		t.Fatal("first reading has no share")
	}
	if v, ok := c.share("cpu", 40, 200); !ok || v != 30 {
		t.Fatalf("share %v %v", v, ok)
	}
	t0 := time.Unix(1000, 0)
	c.last.delta("net", 1000, t0)
	c.last.at = t0
	if v, ok := c.last.delta("net", 3000, t0.Add(10*time.Second)); !ok || v != 200 {
		t.Fatalf("rate %v %v", v, ok)
	}
	if _, ok := c.last.delta("net", 5, t0.Add(20*time.Second)); ok {
		t.Fatal("a reset is skipped")
	}
}

func TestRequestGroupsByService(t *testing.T) {
	req := Request([]Point{{"h", "system.cpu.utilization", "%", 12}, {"db", "container.memory.usage", "By", 5e8}, {"h", "system.memory.usage", "By", 1}}, "h", time.Unix(5, 0))
	rs := req["resourceMetrics"].([]any)
	if len(rs) != 2 {
		t.Fatalf("resources: %d", len(rs))
	}
	first := rs[0].(map[string]any)["scopeMetrics"].([]any)[0].(map[string]any)["metrics"].([]map[string]any)
	if len(first) != 2 || first[0]["name"] != "system.cpu.utilization" {
		t.Fatalf("metrics: %v", first)
	}
}

func TestCollectReadsThisMachine(t *testing.T) {
	c := New("h")
	c.Docker = false
	now := time.Now()
	c.Collect(context.Background(), now)
	points := c.Collect(context.Background(), now.Add(time.Second))
	names := map[string]bool{}
	for _, p := range points {
		names[p.Name] = true
	}
	if !names["system.memory.usage"] {
		t.Fatalf("no memory point in %v", points)
	}
}
