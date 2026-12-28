package installer

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// project serves an installer in two parts, and its checksum file.
type project struct {
	mu     sync.Mutex
	image  []byte
	sums   string
	cutAt  int // the first GET of part 1 ends after this many bytes
	ranges bool
	stall  bool // the first GET sends nothing more after cutAt
	gets   []string
	srv    *httptest.Server
}

func newProject(t *testing.T) *project {
	image := bytes.Repeat([]byte("installer!"), 300_000)
	image[510], image[511] = 0x55, 0xaa
	p := &project{image: image, ranges: true}
	p.sums = sum(image) + "  acme.iso\n" + strings.Repeat("0", 64) + "  acme.iso.part01\n"
	p.srv = httptest.NewTLSServer(p)
	t.Cleanup(p.srv.Close)
	return p
}

func sum(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }

func (p *project) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	half := len(p.image) / 2
	var body []byte
	switch r.URL.Path {
	case "/sums":
		fmt.Fprint(w, p.sums)
		return
	case "/acme.iso.part01":
		body = p.image[:half]
	case "/acme.iso.part02":
		body = p.image[half:]
	case "/away":
		http.Redirect(w, r, "http://plain.example/acme.iso", http.StatusFound)
		return
	default:
		http.NotFound(w, r)
		return
	}
	if r.Method == http.MethodHead {
		w.Header().Set("Content-Length", strconv.Itoa(len(body)))
		return
	}
	p.mu.Lock()
	p.gets = append(p.gets, r.URL.Path+" "+r.Header.Get("Range"))
	cut := p.cutAt
	p.cutAt = 0
	p.mu.Unlock()
	from := 0
	if rng := r.Header.Get("Range"); rng != "" && p.ranges {
		fmt.Sscanf(rng, "bytes=%d-", &from)
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", from, len(body)-1, len(body)))
		w.WriteHeader(http.StatusPartialContent)
	} else {
		w.Header().Set("Content-Length", strconv.Itoa(len(body)))
	}
	if cut > 0 {
		_, _ = w.Write(body[:cut])
		w.(http.Flusher).Flush()
		if p.stall {
			<-r.Context().Done()
		}
		panic(http.ErrAbortHandler)
	}
	_, _ = w.Write(body[from:])
}

func (p *project) options(t *testing.T) Options {
	hc := p.srv.Client()
	hc.CheckRedirect = NewClient().CheckRedirect
	return Options{Name: "Acme OS", File: "acme.iso", SHA256URL: p.srv.URL + "/sums",
		URLs: []string{p.srv.URL + "/acme.iso.part01", p.srv.URL + "/acme.iso.part02"},
		Out:  filepath.Join(t.TempDir(), "out.iso"), HTTP: hc, Emitter: protocol.NewEmitter(&bytes.Buffer{})}
}

func quick(t *testing.T) {
	s, r := stallAfter, retryWait
	stallAfter, retryWait = 300*time.Millisecond, time.Millisecond
	t.Cleanup(func() { stallAfter, retryWait = s, r })
}

func TestJoinsThePartsAndChecksTheWhole(t *testing.T) {
	p := newProject(t)
	o := p.options(t)
	res, err := Fetch(context.Background(), o)
	if err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(o.Out)
	if !bytes.Equal(got, p.image) || res.SHA256 != sum(p.image) || res.Bytes != int64(len(p.image)) || !res.Verified || res.Path != o.Out {
		t.Fatalf("%+v, %d bytes", res, len(got))
	}
}

func TestABrokenDownloadGoesOn(t *testing.T) {
	quick(t)
	for name, set := range map[string]func(*project){
		"cut":            func(p *project) {},
		"stalled":        func(p *project) { p.stall = true },
		"cut, no ranges": func(p *project) { p.ranges = false },
	} {
		t.Run(name, func(t *testing.T) {
			p := newProject(t)
			p.cutAt = 100_000
			set(p)
			o := p.options(t)
			if _, err := Fetch(context.Background(), o); err != nil {
				t.Fatal(err)
			}
			if got, _ := os.ReadFile(o.Out); !bytes.Equal(got, p.image) {
				t.Fatal("the file differs")
			}
			if len(p.gets) != 3 || !strings.Contains(p.gets[1], "bytes=") {
				t.Fatalf("requests: %q", p.gets)
			}
		})
	}
}

func TestFailuresLeaveNoFile(t *testing.T) {
	quick(t)
	for name, c := range map[string]struct {
		change func(*project, *Options)
		kind   protocol.Kind
	}{
		"other bytes":        {func(p *project, _ *Options) { p.image[7] ^= 1 }, protocol.KindVerifyMismatch},
		"pinned checksum":    {func(_ *project, o *Options) { o.SHA256 = strings.Repeat("a", 64) }, protocol.KindVerifyMismatch},
		"no checksum":        {func(p *project, _ *Options) { p.sums = strings.Repeat("a", 64) + "  other.iso\n" }, protocol.KindVerifyMismatch},
		"no checksum file":   {func(p *project, o *Options) { o.SHA256URL = p.srv.URL + "/none" }, protocol.KindNetwork},
		"missing part":       {func(p *project, o *Options) { o.URLs[1] = p.srv.URL + "/none" }, protocol.KindNetwork},
		"redirect off https": {func(p *project, o *Options) { o.URLs[1] = p.srv.URL + "/away" }, protocol.KindNetwork},
		"does not start a computer": {func(p *project, _ *Options) {
			p.image[510] = 0
			p.sums = sum(p.image)
		}, protocol.KindVerifyMismatch},
	} {
		t.Run(name, func(t *testing.T) {
			p := newProject(t)
			o := p.options(t)
			c.change(p, &o)
			_, err := Fetch(context.Background(), o)
			if kind, _ := protocol.Classify(err); err == nil || kind != c.kind {
				t.Fatalf("got %v", err)
			}
			if _, err := os.Stat(o.Out); !errors.Is(err, os.ErrNotExist) {
				t.Fatal("a file is left")
			}
		})
	}
}

func TestCancel(t *testing.T) {
	p := newProject(t)
	p.cutAt, p.stall = 1000, true
	o := p.options(t)
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(100*time.Millisecond, cancel)
	if _, err := Fetch(ctx, o); !errors.Is(err, protocol.Cancelled) {
		t.Fatalf("got %v", err)
	}
	if _, err := os.Stat(o.Out); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("a file is left")
	}
}

func TestSumOf(t *testing.T) {
	a, b := strings.Repeat("a", 64), strings.Repeat("B", 64)
	for list, want := range map[string]string{
		a + "  x.iso\n" + b + " *./dir/acme.iso\r\n": strings.ToLower(b),
		b + "\n":                strings.ToLower(b),
		a + "\n" + b + "\n":     "",
		a + "  x.iso\n":         "",
		a + "  acme.iso.part01": "",
		"<html>not a list":      "",
	} {
		if got := sumOf([]byte(list), "acme.iso"); got != want {
			t.Errorf("%q: %q", list, got)
		}
	}
}
