// Package metrics samples the host's and its containers' CPU, memory, network and disk and sends
// them to the server as OTLP/HTTP JSON gauges (/v1/metrics), where BARO watches them.
package metrics

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/jakekato/logpipe/agent/internal/ship"
	"github.com/jakekato/logpipe/agent/internal/source"
)

const Every = 10 * time.Second

// Point is one gauge value; Service is the host name for host metrics.
type Point struct {
	Service, Name, Unit string
	Value               float64
}

// counters remembers the last cumulative readings, to turn them into rates and shares.
type counters struct {
	at     time.Time
	values map[string]float64
}

// delta is how much key grew per second since the last reading (false on the first, or a reset).
func (c *counters) delta(key string, v float64, now time.Time) (float64, bool) {
	prev, ok := c.values[key]
	c.values[key] = v
	dt := now.Sub(c.at).Seconds()
	if !ok || v < prev || dt <= 0 {
		return 0, false
	}
	return (v - prev) / dt, true
}

// Collector samples every Every; the first sample of a counter only primes it.
type Collector struct {
	Host   string
	Proc   string // /proc, or the host's mounted into a container
	Docker bool
	last   counters
	busy   map[string][2]float64 // CPU: busy and total jiffies (host) or ns (containers)
}

func New(host string) *Collector {
	proc := "/proc"
	if _, err := os.Stat("/host/proc/stat"); err == nil {
		proc = "/host/proc" // the agent's container with the host's /proc mounted read-only
	}
	_, err := os.Stat(source.DockerSocket())
	return &Collector{Host: host, Proc: proc, Docker: err == nil,
		last: counters{values: map[string]float64{}}, busy: map[string][2]float64{}}
}

// share is the busy share of total since the last reading of key, in percent.
func (c *Collector) share(key string, busy, total float64) (float64, bool) {
	prev, ok := c.busy[key]
	c.busy[key] = [2]float64{busy, total}
	if !ok || total <= prev[1] || busy < prev[0] {
		return 0, false
	}
	return 100 * (busy - prev[0]) / (total - prev[1]), true
}

func (c *Collector) Collect(ctx context.Context, now time.Time) []Point {
	var out []Point
	add := func(service, name, unit string, v float64, ok bool) {
		if ok {
			out = append(out, Point{service, name, unit, v})
		}
	}
	if f, err := os.Open(c.Proc + "/stat"); err == nil {
		busy, total := cpuStat(f)
		f.Close()
		v, ok := c.share("host", busy, total)
		add(c.Host, "system.cpu.utilization", "%", v, ok)
	}
	if f, err := os.Open(c.Proc + "/meminfo"); err == nil {
		used, ok := memUsed(f)
		f.Close()
		add(c.Host, "system.memory.usage", "By", used, ok)
	}
	netdev := c.Proc + "/net/dev"
	if c.Proc != "/proc" {
		netdev = c.Proc + "/1/net/dev" // net/ follows the reader's namespace; the host's init has the host's
	}
	if f, err := os.Open(netdev); err == nil {
		rx, tx := netBytes(f)
		f.Close()
		v, ok := c.last.delta("net", rx+tx, now)
		add(c.Host, "system.network.io", "MB/s", v/1e6, ok)
	}
	if f, err := os.Open(c.Proc + "/diskstats"); err == nil {
		sectors := diskSectors(f)
		f.Close()
		v, ok := c.last.delta("disk", sectors*512, now)
		add(c.Host, "system.disk.io", "MB/s", v/1e6, ok)
	}
	if c.Docker {
		out = append(out, c.containers(ctx, now)...)
	}
	c.last.at = now
	return out
}

type dockerStats struct {
	CPU struct {
		Usage struct {
			Total float64 `json:"total_usage"`
		} `json:"cpu_usage"`
		System float64 `json:"system_cpu_usage"`
		Online float64 `json:"online_cpus"`
	} `json:"cpu_stats"`
	Memory struct {
		Usage float64            `json:"usage"`
		Stats map[string]float64 `json:"stats"`
	} `json:"memory_stats"`
	Networks map[string]struct {
		Rx float64 `json:"rx_bytes"`
		Tx float64 `json:"tx_bytes"`
	} `json:"networks"`
}

// containers samples each running container's CPU (100% = one core, as docker stats shows it),
// memory without its page cache, and network.
func (c *Collector) containers(ctx context.Context, now time.Time) []Point {
	var list []struct {
		ID     string            `json:"Id"`
		Names  []string          `json:"Names"`
		Labels map[string]string `json:"Labels"`
	}
	if err := source.DockerGet(ctx, "/containers/json", &list); err != nil {
		return nil
	}
	var out []Point
	for _, ct := range list {
		svc := ct.Labels["com.docker.compose.service"]
		if svc == "" && len(ct.Names) > 0 {
			svc = strings.TrimPrefix(ct.Names[0], "/")
		}
		var st dockerStats
		if svc == "" || source.DockerGet(ctx, "/containers/"+ct.ID+"/stats?stream=false&one-shot=true", &st) != nil {
			continue
		}
		if v, ok := c.share("ct:"+ct.ID, st.CPU.Usage.Total, st.CPU.System); ok {
			out = append(out, Point{svc, "container.cpu.utilization", "%", v * max(st.CPU.Online, 1)})
		}
		cache := st.Memory.Stats["inactive_file"] // cgroup v2; v1 calls it total_inactive_file
		if v1, ok := st.Memory.Stats["total_inactive_file"]; ok {
			cache = v1
		}
		if st.Memory.Usage > 0 {
			out = append(out, Point{svc, "container.memory.usage", "By", st.Memory.Usage - cache})
		}
		var bytes float64
		for _, n := range st.Networks {
			bytes += n.Rx + n.Tx
		}
		if v, ok := c.last.delta("ct-net:"+ct.ID, bytes, now); ok && st.Networks != nil {
			out = append(out, Point{svc, "container.network.io", "MB/s", v / 1e6})
		}
	}
	return out
}

func fields(r io.Reader, each func([]string)) {
	sc := bufio.NewScanner(r)
	for sc.Scan() {
		each(strings.Fields(sc.Text()))
	}
}

func num(s string) float64 { v, _ := strconv.ParseFloat(s, 64); return v }

// cpuStat is busy and total jiffies from /proc/stat's first line (idle and iowait aren't busy).
func cpuStat(r io.Reader) (busy, total float64) {
	done := false
	fields(r, func(f []string) {
		if done || len(f) < 6 || f[0] != "cpu" {
			return
		}
		done = true
		for i, v := range f[1:] {
			if i >= 8 { // guest time is already in user
				break
			}
			total += num(v)
			if i != 3 && i != 4 {
				busy += num(v)
			}
		}
	})
	return busy, total
}

// memUsed is MemTotal minus MemAvailable, in bytes.
func memUsed(r io.Reader) (float64, bool) {
	kb := map[string]float64{}
	fields(r, func(f []string) {
		if len(f) >= 2 {
			kb[strings.TrimSuffix(f[0], ":")] = num(f[1])
		}
	})
	t, ok1 := kb["MemTotal"]
	a, ok2 := kb["MemAvailable"]
	return (t - a) * 1024, ok1 && ok2
}

// netBytes sums received and sent bytes over every interface but loopback.
func netBytes(r io.Reader) (rx, tx float64) {
	fields(r, func(f []string) {
		if len(f) < 10 || !strings.HasSuffix(f[0], ":") || f[0] == "lo:" {
			return
		}
		rx += num(f[1])
		tx += num(f[9])
	})
	return rx, tx
}

// wholeDisk matches whole disks, not their partitions (which would count twice) nor loop,
// RAM or device-mapper devices: sda, vdb, xvda, nvme0n1, mmcblk0.
var wholeDisk = regexp.MustCompile(`^((sd|vd|hd|xvd)[a-z]+|nvme\d+n\d+|mmcblk\d+)$`)

// diskSectors sums sectors read and written over whole disks.
func diskSectors(r io.Reader) float64 {
	var s float64
	fields(r, func(f []string) {
		if len(f) >= 10 && wholeDisk.MatchString(f[2]) {
			s += num(f[5]) + num(f[9])
		}
	})
	return s
}

// Request is the OTLP/HTTP JSON body for points sampled at now, one resource per service.
func Request(points []Point, host string, now time.Time) map[string]any {
	by := map[string][]map[string]any{}
	var order []string
	ts := strconv.FormatInt(now.UnixNano(), 10)
	for _, p := range points {
		if _, seen := by[p.Service]; !seen {
			order = append(order, p.Service)
		}
		by[p.Service] = append(by[p.Service], map[string]any{
			"name": p.Name, "unit": p.Unit,
			"gauge": map[string]any{"dataPoints": []any{map[string]any{"timeUnixNano": ts, "asDouble": p.Value}}},
		})
	}
	var resources []any
	for _, svc := range order {
		resources = append(resources, map[string]any{
			"resource": map[string]any{"attributes": []any{
				map[string]any{"key": "service.name", "value": map[string]any{"stringValue": svc}},
				map[string]any{"key": "host.name", "value": map[string]any{"stringValue": host}},
			}},
			"scopeMetrics": []any{map[string]any{"scope": map[string]any{"name": "logpipe-agent"}, "metrics": by[svc]}},
		})
	}
	return map[string]any{"resourceMetrics": resources}
}

// Run samples and sends until ctx ends. Metrics are dropped, not buffered, while the server is
// down: a gap shows as a gap. A server too old for /v1/metrics stops it.
func Run(ctx context.Context, client *ship.Client, host string) {
	c := New(host)
	tick := time.NewTicker(Every)
	defer tick.Stop()
	var lastErr string
	for {
		now := time.Now()
		if points := c.Collect(ctx, now); len(points) > 0 {
			body, _ := json.Marshal(Request(points, host, now))
			sendCtx, cancel := context.WithTimeout(ctx, Every)
			_, err := client.Do(sendCtx, "POST", "/v1/metrics", body, false)
			cancel()
			var status *ship.StatusError
			if errors.As(err, &status) && status.Code == 404 {
				log.Printf("metrics: the server has no /v1/metrics (older than this agent): not sending them")
				return
			}
			if msg := errString(err); msg != lastErr && ctx.Err() == nil {
				if msg != "" {
					log.Printf("metrics: %s", msg)
				}
				lastErr = msg
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
	}
}

func errString(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}
