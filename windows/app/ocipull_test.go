package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestRegistryRef(t *testing.T) {
	cases := []struct{ in, host, repo, ref string }{
		{"ghcr.io/tuna-os/yellowfin:gnome", "ghcr.io", "tuna-os/yellowfin", "gnome"},
		{"ghcr.io/projectbluefin/bluefin:lts", "ghcr.io", "projectbluefin/bluefin", "lts"},
		{"ghcr.io/org/name", "ghcr.io", "org/name", "latest"},
		{"ghcr.io/org/name@sha256:abc", "ghcr.io", "org/name", "sha256:abc"},
		{"registry.example:5000/x/y:z", "registry.example:5000", "x/y", "z"},
		{"docker.io/library/ubuntu:22.04", "docker.io", "library/ubuntu", "22.04"},
		{"ghcr.io/org/repo:tag@sha256:digest", "ghcr.io", "org/repo:tag", "sha256:digest"},
	}
	for _, c := range cases {
		host, repo, ref, err := registryRef(c.in)
		if err != nil {
			t.Errorf("%s: %v", c.in, err)
			continue
		}
		if host != c.host || repo != c.repo || ref != c.ref {
			t.Errorf("%s → %s %s %s, want %s %s %s", c.in, host, repo, ref, c.host, c.repo, c.ref)
		}
	}
	for _, bad := range []string{"no-registry-host", "", "   ", "ghcr.io/", "ghcr.io/repo:", "ghcr.io/repo@"} {
		if _, _, _, err := registryRef(bad); err == nil {
			t.Errorf("invalid ref %q accepted; expected parse error", bad)
		}
	}
}

// A miniature in-process registry proving the full pull path: token dance,
// multi-arch index resolution, digest-verified blobs, layout metadata — and
// the fail-closed refusal when a blob's bytes do not match their digest.
func TestPullImageToOCILayout(t *testing.T) {
	blob := func(b []byte) (string, []byte) {
		s := sha256.Sum256(b)
		return "sha256:" + hex.EncodeToString(s[:]), b
	}
	cfgDigest, cfgBytes := blob([]byte(`{"architecture":"amd64","os":"linux"}`))
	layerDigest, layerBytes := blob([]byte("layer-bytes-here"))
	manifest := map[string]any{
		"schemaVersion": 2, "mediaType": mtOCIManifest,
		"config": map[string]any{"mediaType": "application/vnd.oci.image.config.v1+json", "digest": cfgDigest, "size": len(cfgBytes)},
		"layers": []map[string]any{{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": layerDigest, "size": len(layerBytes)}},
	}
	manBytes, _ := json.Marshal(manifest)
	manDigest, _ := blob(manBytes)
	index := map[string]any{
		"schemaVersion": 2, "mediaType": mtOCIIndex,
		"manifests": []map[string]any{
			{"mediaType": mtOCIManifest, "digest": "sha256:deadbeef", "size": 1,
				"platform": map[string]string{"architecture": "arm64", "os": "linux"}},
			{"mediaType": mtOCIManifest, "digest": manDigest, "size": len(manBytes),
				"platform": map[string]string{"architecture": "amd64", "os": "linux"}},
		},
	}
	idxBytes, _ := json.Marshal(index)

	corrupt := false
	cfgFetches := 0
	mux := http.NewServeMux()
	var srv *httptest.Server
	mux.HandleFunc("/v2/", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v2/" {
			if r.Header.Get("Authorization") == "" {
				w.Header().Set("Www-Authenticate", `Bearer realm="`+srv.URL+`/token",service="test"`)
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			w.WriteHeader(http.StatusOK)
			return
		}
		if r.Header.Get("Authorization") != "Bearer tok123" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		switch {
		case strings.HasSuffix(r.URL.Path, "/manifests/v1"):
			w.Header().Set("Content-Type", mtOCIIndex)
			w.Write(idxBytes)
		case strings.HasSuffix(r.URL.Path, "/manifests/"+manDigest):
			w.Header().Set("Content-Type", mtOCIManifest)
			w.Write(manBytes)
		case strings.HasSuffix(r.URL.Path, "/blobs/"+cfgDigest):
			cfgFetches++
			w.Write(cfgBytes)
		case strings.HasSuffix(r.URL.Path, "/blobs/"+layerDigest):
			if corrupt {
				w.Write([]byte("evil-different-bytes"))
			} else {
				w.Write(layerBytes)
			}
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	})
	mux.HandleFunc("/token", func(w http.ResponseWriter, r *http.Request) {
		json.NewEncoder(w).Encode(map[string]string{"token": "tok123"})
	})
	srv = httptest.NewTLSServer(mux)
	defer srv.Close()

	host := strings.TrimPrefix(srv.URL, "https://")
	pull := func(dest string) (string, int64, error) {
		p := &ociPuller{client: srv.Client(), host: host, repo: "org/img"}
		if err := p.authorize(context.Background()); err != nil {
			return "", 0, err
		}
		raw, digest, err := p.fetchManifest(context.Background(), "v1")
		if err != nil {
			return "", 0, err
		}
		// Drive the blob path exactly as pullImageToOCILayout does.
		var m ociManifest
		if err := json.Unmarshal(raw, &m); err != nil {
			return "", 0, err
		}
		blobDir := filepath.Join(dest, "blobs", "sha256")
		if err := os.MkdirAll(blobDir, 0o755); err != nil {
			return "", 0, err
		}
		if err := discardIncompleteBlobs(blobDir); err != nil {
			return "", 0, err
		}
		var done int64
		tick := func(d int64) { done += d }
		if err := p.writeBlob(context.Background(), blobDir, m.Config, tick); err != nil {
			return "", 0, err
		}
		for _, l := range m.Layers {
			if err := p.writeBlob(context.Background(), blobDir, l, tick); err != nil {
				return "", 0, err
			}
		}
		return digest, done, nil
	}

	t.Run("happy path resolves the index and verifies every blob", func(t *testing.T) {
		dest := t.TempDir()
		digest, done, err := pull(dest)
		if err != nil {
			t.Fatalf("pull: %v", err)
		}
		if digest != manDigest {
			t.Errorf("digest = %s, want %s", digest, manDigest)
		}
		if done != int64(len(cfgBytes)+len(layerBytes)) {
			t.Errorf("bytes = %d", done)
		}
		for _, d := range []string{cfgDigest, layerDigest} {
			if _, err := os.Stat(filepath.Join(dest, "blobs", "sha256", strings.TrimPrefix(d, "sha256:"))); err != nil {
				t.Errorf("blob %s not written: %v", d, err)
			}
		}
	})

	t.Run("a tampered blob is refused, not written", func(t *testing.T) {
		corrupt = true
		defer func() { corrupt = false }()
		dest := t.TempDir()
		_, _, err := pull(dest)
		if err == nil || !strings.Contains(err.Error(), "refusing") {
			t.Fatalf("tampered blob accepted: err=%v", err)
		}
		if _, statErr := os.Stat(filepath.Join(dest, "blobs", "sha256", strings.TrimPrefix(layerDigest, "sha256:"))); statErr == nil {
			t.Error("corrupted blob left on disk")
		}
	})
	// #288: an interrupted pull must resume safely. A blob that finished (its
	// name is its verified digest) is reused without a second download; a
	// .part from the killed pull is discarded, never promoted.
	t.Run("a retried pull reuses verified blobs and discards incomplete ones", func(t *testing.T) {
		dest := t.TempDir()
		blobDir := filepath.Join(dest, "blobs", "sha256")
		if err := os.MkdirAll(blobDir, 0o755); err != nil {
			t.Fatal(err)
		}
		cfgPath := filepath.Join(blobDir, strings.TrimPrefix(cfgDigest, "sha256:"))
		if err := os.WriteFile(cfgPath, cfgBytes, 0o644); err != nil {
			t.Fatal(err)
		}
		layerPart := filepath.Join(blobDir, strings.TrimPrefix(layerDigest, "sha256:")+".part")
		if err := os.WriteFile(layerPart, layerBytes[:4], 0o644); err != nil {
			t.Fatal(err)
		}
		orphanPart := filepath.Join(blobDir, strings.Repeat("ab", 32)+".part")
		if err := os.WriteFile(orphanPart, []byte("from-another-image"), 0o644); err != nil {
			t.Fatal(err)
		}

		cfgFetches = 0
		if _, _, err := pull(dest); err != nil {
			t.Fatalf("retried pull: %v", err)
		}
		if cfgFetches != 0 {
			t.Errorf("verified config blob downloaded again (%d fetches), want reuse", cfgFetches)
		}
		got, err := os.ReadFile(filepath.Join(blobDir, strings.TrimPrefix(layerDigest, "sha256:")))
		if err != nil || string(got) != string(layerBytes) {
			t.Errorf("layer after retry = %q, %v; want the full verified layer", got, err)
		}
		for _, p := range []string{layerPart, orphanPart} {
			if _, err := os.Stat(p); !os.IsNotExist(err) {
				t.Errorf("incomplete blob %s survived the retry", filepath.Base(p))
			}
		}
	})

	t.Run("a failed pull leaves no incomplete blob behind", func(t *testing.T) {
		corrupt = true
		defer func() { corrupt = false }()
		dest := t.TempDir()
		if _, _, err := pull(dest); err == nil {
			t.Fatal("tampered blob accepted")
		}
		parts, _ := filepath.Glob(filepath.Join(dest, "blobs", "sha256", "*.part"))
		if len(parts) != 0 {
			t.Errorf("incomplete blobs left after a refused pull: %v", parts)
		}
	})
}

// blobRegistry serves a one-layer image. respond answers the layer's nth
// request (from 1); a registry token is good for the requests that authorized
// says, and all of them when it is nil.
type blobRegistry struct {
	image      string
	total      int64
	layer      []byte
	respond    func(w http.ResponseWriter, n int)
	authorized func(token string) bool
	// silent names the request ("/v2/", "/token" or "/manifests/") that
	// gets no answer; silentBody sends the headers and no body.
	silent     string
	silentBody bool
	// release ends the handlers that stall, when the test is over.
	release chan struct{}

	requests, tokens atomic.Int32
	srv              *httptest.Server
	// before, when set, sees every request first.
	before func(*http.Request)
}

func newBlobRegistry(t *testing.T) *blobRegistry {
	t.Helper()
	return startBlobRegistry(t, false)
}

// startBlobRegistry is newBlobRegistry with a choice of protocol.
func startBlobRegistry(t *testing.T, http2 bool) *blobRegistry {
	t.Helper()
	digestOf := func(b []byte) string {
		s := sha256.Sum256(b)
		return "sha256:" + hex.EncodeToString(s[:])
	}
	// Larger than one read of writeBlob, so a cut body has progress to undo.
	r := &blobRegistry{
		layer:   []byte(strings.Repeat("layer-bytes-here", 200_000)),
		release: make(chan struct{}),
	}
	config := []byte(`{"architecture":"amd64","os":"linux"}`)
	manifest, err := json.Marshal(map[string]any{
		"schemaVersion": 2, "mediaType": mtOCIManifest,
		"config": map[string]any{"digest": digestOf(config), "size": len(config)},
		"layers": []map[string]any{{"digest": digestOf(r.layer), "size": len(r.layer)}},
	})
	if err != nil {
		t.Fatal(err)
	}
	r.total = int64(len(config) + len(r.layer))
	var srv *httptest.Server
	srv = httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		token := strings.TrimPrefix(req.Header.Get("Authorization"), "Bearer ")
		if r.before != nil {
			r.before(req)
		}
		if r.silent != "" && (req.URL.Path == r.silent || r.silent == "/manifests/" && strings.Contains(req.URL.Path, r.silent)) {
			if r.silentBody {
				w.WriteHeader(http.StatusOK)
				w.(http.Flusher).Flush()
			}
			<-r.release
			return
		}
		switch {
		case req.URL.Path == "/v2/":
			w.Header().Set("Www-Authenticate", `Bearer realm="https://`+req.Host+`/token",service="test"`)
			w.WriteHeader(http.StatusUnauthorized)
		case req.URL.Path == "/token":
			n := r.tokens.Add(1)
			json.NewEncoder(w).Encode(map[string]string{"token": "tok" + strconv.Itoa(int(n))})
		case strings.Contains(req.URL.Path, "/manifests/"):
			w.Write(manifest)
		case strings.HasSuffix(req.URL.Path, digestOf(config)):
			w.Write(config)
		default:
			n := r.requests.Add(1)
			if r.authorized != nil && !r.authorized(token) {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			r.respond(w, int(n))
		}
	}))
	srv.EnableHTTP2 = http2
	srv.StartTLS()
	r.srv = srv
	t.Cleanup(srv.Close)
	// Cleanups run last first: Close waits for the handlers.
	t.Cleanup(func() { close(r.release) })
	r.image = strings.TrimPrefix(srv.URL, "https://") + "/org/img:v1"

	client, pause := ociHTTPClient, blobRetryPause
	ociHTTPClient, blobRetryPause = srv.Client, time.Millisecond
	t.Cleanup(func() { ociHTTPClient, blobRetryPause = client, pause })
	return r
}

// cut sends the first half of the layer and drops the connection.
func (r *blobRegistry) cut(w http.ResponseWriter) {
	w.Header().Set("Content-Length", strconv.Itoa(len(r.layer)))
	w.Write(r.layer[:len(r.layer)/2])
	w.(http.Flusher).Flush()
	panic(http.ErrAbortHandler)
}

// pull downloads the image and checks what holds for every download: the
// progress never goes back or past the total, and no .part file is left.
func (r *blobRegistry) pull(t *testing.T, ctx context.Context) (done int64, err error) {
	t.Helper()
	dest := t.TempDir()
	_, _, err = pullImageToOCILayout(ctx, r.image, dest, func(d, total int64) {
		if d < done || d > total || total != r.total {
			t.Errorf("progress went from %d to %d of %d, image has %d", done, d, total, r.total)
		}
		done = d
	})
	if parts, _ := filepath.Glob(filepath.Join(dest, "blobs", "sha256", "*.part")); len(parts) != 0 {
		t.Errorf("incomplete blobs left: %v", parts)
	}
	return done, err
}

func TestBlobDownloadSurvivesOneNetworkFault(t *testing.T) {
	faults := map[string]func(*blobRegistry, http.ResponseWriter){
		"connection dropped in the body": func(r *blobRegistry, w http.ResponseWriter) { r.cut(w) },
		"connection dropped before an answer": func(*blobRegistry, http.ResponseWriter) {
			panic(http.ErrAbortHandler)
		},
		"body without a length that ends early": func(r *blobRegistry, w http.ResponseWriter) {
			w.Write(r.layer[:len(r.layer)/2])
		},
		"HTTP 503": func(_ *blobRegistry, w http.ResponseWriter) { w.WriteHeader(http.StatusServiceUnavailable) },
		"HTTP 429": func(_ *blobRegistry, w http.ResponseWriter) { w.WriteHeader(http.StatusTooManyRequests) },
	}
	for name, fault := range faults {
		t.Run(name, func(t *testing.T) {
			r := newBlobRegistry(t)
			r.respond = func(w http.ResponseWriter, n int) {
				if n == 1 {
					fault(r, w)
					return
				}
				w.Write(r.layer)
			}
			done, err := r.pull(t, context.Background())
			if err != nil {
				t.Fatalf("pull: %v", err)
			}
			if done != r.total {
				t.Errorf("progress ended at %d, want %d", done, r.total)
			}
			if r.requests.Load() != 2 {
				t.Errorf("layer requested %d times, want 2", r.requests.Load())
			}
		})
	}
}

func TestBlobDownloadStopsAfterThreeAttempts(t *testing.T) {
	r := newBlobRegistry(t)
	for name, respond := range map[string]func(http.ResponseWriter, int){
		"cut":      func(w http.ResponseWriter, _ int) { r.cut(w) },
		"HTTP 503": func(w http.ResponseWriter, _ int) { w.WriteHeader(http.StatusServiceUnavailable) },
	} {
		t.Run(name, func(t *testing.T) {
			r.requests.Store(0)
			r.respond = respond
			if _, err := r.pull(t, context.Background()); err == nil {
				t.Fatal("pull succeeded without the layer")
			}
			if r.requests.Load() != 3 {
				t.Errorf("layer requested %d times, want 3", r.requests.Load())
			}
		})
	}
}

func TestBlobDownloadDoesNotRepeatAFinalAnswer(t *testing.T) {
	r := newBlobRegistry(t)
	for name, respond := range map[string]func(http.ResponseWriter, int){
		"wrong bytes": func(w http.ResponseWriter, _ int) {
			w.Write([]byte(strings.Repeat("evil!-bytes-here", 200_000)))
		},
		"HTTP 404": func(w http.ResponseWriter, _ int) { w.WriteHeader(http.StatusNotFound) },
		"HTTP 403": func(w http.ResponseWriter, _ int) { w.WriteHeader(http.StatusForbidden) },
	} {
		t.Run(name, func(t *testing.T) {
			r.requests.Store(0)
			r.respond = respond
			_, err := r.pull(t, context.Background())
			if err == nil {
				t.Fatal("pull succeeded without the layer")
			}
			if name == "wrong bytes" && !strings.Contains(err.Error(), "refusing") {
				t.Errorf("err = %v, want the digest refusal", err)
			}
			if r.requests.Load() != 1 {
				t.Errorf("layer requested %d times, want 1", r.requests.Load())
			}
		})
	}
}

func TestBlobDownloadDoesNotRepeatALocalFileError(t *testing.T) {
	r := newBlobRegistry(t)
	r.respond = func(w http.ResponseWriter, _ int) { w.Write(r.layer) }
	p := &ociPuller{client: ociHTTPClient(), host: strings.TrimSuffix(r.image, "/org/img:v1"), repo: "org/img"}
	sum := sha256.Sum256(r.layer)
	d := ociDescriptor{Digest: "sha256:" + hex.EncodeToString(sum[:]), Size: int64(len(r.layer))}
	missing := filepath.Join(t.TempDir(), "missing")
	if err := p.writeBlob(context.Background(), missing, d, func(int64) {}); !os.IsNotExist(err) {
		t.Fatalf("err = %v, want the missing directory", err)
	}
	if r.requests.Load() != 1 {
		t.Errorf("layer requested %d times, want 1", r.requests.Load())
	}
}

func TestBlobDownloadRenewsAnExpiredTokenOnce(t *testing.T) {
	r := newBlobRegistry(t)
	r.respond = func(w http.ResponseWriter, _ int) { w.Write(r.layer) }

	r.authorized = func(token string) bool { return token == "tok2" }
	if done, err := r.pull(t, context.Background()); err != nil || done != r.total {
		t.Fatalf("pull with an expired token: %d of %d, %v", done, r.total, err)
	}
	if r.requests.Load() != 2 || r.tokens.Load() != 2 {
		t.Errorf("%d layer requests and %d tokens, want 2 and 2", r.requests.Load(), r.tokens.Load())
	}

	r.requests.Store(0)
	r.tokens.Store(0)
	r.authorized = func(string) bool { return false }
	if _, err := r.pull(t, context.Background()); err == nil {
		t.Fatal("pull succeeded without access")
	}
	if r.requests.Load() != 2 || r.tokens.Load() != 2 {
		t.Errorf("%d layer requests and %d tokens, want 2 and 2", r.requests.Load(), r.tokens.Load())
	}
}

func TestBlobDownloadStopsAtOnceWhenCancelled(t *testing.T) {
	r := newBlobRegistry(t)
	blobRetryPause = time.Hour
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	r.respond = func(w http.ResponseWriter, _ int) {
		w.WriteHeader(http.StatusServiceUnavailable)
		time.AfterFunc(50*time.Millisecond, cancel)
	}
	start := time.Now()
	_, err := r.pull(t, ctx)
	// The engine tells a cancel from a failed install by this error.
	if !errors.Is(err, context.Canceled) {
		t.Errorf("err = %v, want context.Canceled", err)
	}
	if r.requests.Load() != 1 || time.Since(start) > time.Minute {
		t.Errorf("layer requested %d times in %s, want once and no pause", r.requests.Load(), time.Since(start))
	}
}

// stall sends the first half of the layer and then nothing, with the
// connection left open.
func (r *blobRegistry) stall(w http.ResponseWriter) {
	w.Header().Set("Content-Length", strconv.Itoa(len(r.layer)))
	w.Write(r.layer[:len(r.layer)/2])
	w.(http.Flusher).Flush()
	<-r.release
}

func shortStallLimit(t *testing.T, limit time.Duration) {
	t.Helper()
	old := ociStallLimit
	ociStallLimit = limit
	t.Cleanup(func() { ociStallLimit = old })
}

// deadline makes a pull that never gives up fail its test instead of hanging.
func deadline(t *testing.T) context.Context {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	t.Cleanup(cancel)
	return ctx
}

func TestBlobDownloadRetriesAStalledAttempt(t *testing.T) {
	stalls := map[string]func(*blobRegistry, http.ResponseWriter){
		"silent in the body": func(r *blobRegistry, w http.ResponseWriter) { r.stall(w) },
		"silent headers":     func(r *blobRegistry, _ http.ResponseWriter) { <-r.release },
	}
	for name, stall := range stalls {
		t.Run(name, func(t *testing.T) {
			r := newBlobRegistry(t)
			shortStallLimit(t, 500*time.Millisecond)
			r.respond = func(w http.ResponseWriter, n int) {
				if n == 1 {
					stall(r, w)
					return
				}
				w.Write(r.layer)
			}
			done, err := r.pull(t, deadline(t))
			if err != nil {
				t.Fatalf("pull: %v", err)
			}
			if done != r.total || r.requests.Load() != 2 {
				t.Errorf("progress %d of %d after %d requests, want all after 2", done, r.total, r.requests.Load())
			}
		})
	}
}

func TestBlobDownloadFromASilentRegistryEnds(t *testing.T) {
	for name, silentBody := range map[string]bool{"body": true, "headers": false} {
		t.Run(name, func(t *testing.T) {
			r := newBlobRegistry(t)
			shortStallLimit(t, 200*time.Millisecond)
			r.respond = func(w http.ResponseWriter, _ int) {
				if silentBody {
					r.stall(w)
					return
				}
				<-r.release
			}
			_, err := r.pull(t, deadline(t))
			if err == nil || !strings.Contains(err.Error(), "no data arrived") {
				t.Fatalf("err = %v, want that no data arrived", err)
			}
			// The engine takes this error for a cancel by the user.
			if errors.Is(err, context.Canceled) {
				t.Errorf("err = %v reads as a cancel", err)
			}
			if r.requests.Load() != blobAttempts {
				t.Errorf("layer requested %d times, want %d", r.requests.Load(), blobAttempts)
			}
		})
	}
}

func TestTokenAndManifestRequestsHaveATimeLimit(t *testing.T) {
	for _, path := range []string{"/v2/", "/token", "/manifests/"} {
		for name, silentBody := range map[string]bool{"headers": false, "body": true} {
			// The probe's body is never read.
			if path == "/v2/" && silentBody {
				continue
			}
			t.Run(strings.Trim(path, "/")+" silent "+name, func(t *testing.T) {
				r := newBlobRegistry(t)
				shortStallLimit(t, 200*time.Millisecond)
				r.silent, r.silentBody = path, silentBody
				ctx := deadline(t)
				_, err := r.pull(t, ctx)
				if ctx.Err() != nil {
					t.Fatal("the request had no time limit of its own")
				}
				if err == nil {
					t.Fatal("pull succeeded")
				}
				// The migration diagnostics take either one for a cancel.
				if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled) {
					t.Errorf("err = %v reads as a cancel", err)
				}
			})
		}
	}
}

func TestCallerEndsASilentTokenOrManifestRequest(t *testing.T) {
	ends := map[string]struct {
		want    error
		context func() (context.Context, context.CancelFunc)
	}{
		"cancel": {context.Canceled, func() (context.Context, context.CancelFunc) {
			ctx, cancel := context.WithCancel(context.Background())
			time.AfterFunc(100*time.Millisecond, cancel)
			return ctx, cancel
		}},
		"deadline": {context.DeadlineExceeded, func() (context.Context, context.CancelFunc) {
			return context.WithTimeout(context.Background(), 100*time.Millisecond)
		}},
	}
	for _, path := range []string{"/v2/", "/token", "/manifests/"} {
		for name, end := range ends {
			t.Run(strings.Trim(path, "/")+" "+name, func(t *testing.T) {
				r := newBlobRegistry(t)
				shortStallLimit(t, 10*time.Second)
				r.silent = path
				ctx, cancel := end.context()
				defer cancel()
				if _, err := r.pull(t, ctx); !errors.Is(err, end.want) {
					t.Errorf("err = %v, want %v", err, end.want)
				}
			})
		}
	}
}

func TestSlowBlobDownloadIsNotAStall(t *testing.T) {
	r := newBlobRegistry(t)
	shortStallLimit(t, 500*time.Millisecond)
	r.respond = func(w http.ResponseWriter, _ int) {
		w.Header().Set("Content-Length", strconv.Itoa(len(r.layer)))
		const parts = 10
		size := len(r.layer) / parts
		for i := range parts {
			time.Sleep(100 * time.Millisecond)
			w.Write(r.layer[i*size : (i+1)*size])
			w.(http.Flusher).Flush()
		}
	}
	start := time.Now()
	done, err := r.pull(t, deadline(t))
	if err != nil || done != r.total || r.requests.Load() != 1 {
		t.Fatalf("slow pull: %d of %d after %d requests, %v", done, r.total, r.requests.Load(), err)
	}
	if took := time.Since(start); took <= ociStallLimit {
		t.Fatalf("took %s, not longer than the stall limit: this proves nothing", took)
	}
}

func TestBlobDownloadCancelDuringAStall(t *testing.T) {
	r := newBlobRegistry(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	r.respond = func(w http.ResponseWriter, _ int) {
		time.AfterFunc(100*time.Millisecond, cancel)
		r.stall(w)
	}
	start := time.Now()
	_, err := r.pull(t, ctx)
	if !errors.Is(err, context.Canceled) {
		t.Errorf("err = %v, want context.Canceled", err)
	}
	if r.requests.Load() != 1 || time.Since(start) > 10*time.Second {
		t.Errorf("layer requested %d times in %s, want once and at once", r.requests.Load(), time.Since(start))
	}
}

// silencingProxy forwards TCP connections to a server. silence makes the
// connections that are open now pass no more bytes in either direction, and
// leaves them open: a connection that went dead without an error.
type silencingProxy struct {
	addr  string
	mu    sync.Mutex
	open  []*atomic.Bool
	conns []net.Conn
}

func newSilencingProxy(t *testing.T, target string) *silencingProxy {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	p := &silencingProxy{addr: l.Addr().String()}
	t.Cleanup(func() {
		l.Close()
		p.mu.Lock()
		defer p.mu.Unlock()
		for _, c := range p.conns {
			c.Close()
		}
	})
	forward := func(dst, src net.Conn, silent *atomic.Bool) {
		defer dst.Close()
		buf := make([]byte, 32<<10)
		for {
			n, err := src.Read(buf)
			if n > 0 && !silent.Load() {
				if _, werr := dst.Write(buf[:n]); werr != nil {
					return
				}
			}
			if err != nil {
				return
			}
		}
	}
	go func() {
		for {
			client, err := l.Accept()
			if err != nil {
				return
			}
			server, err := net.Dial("tcp", target)
			if err != nil {
				client.Close()
				return
			}
			silent := new(atomic.Bool)
			p.mu.Lock()
			p.open = append(p.open, silent)
			p.conns = append(p.conns, client, server)
			p.mu.Unlock()
			go forward(server, client, silent)
			go forward(client, server, silent)
		}
	}()
	return p
}

func (p *silencingProxy) silence() {
	p.mu.Lock()
	defer p.mu.Unlock()
	for _, silent := range p.open {
		silent.Store(true)
	}
}

func (p *silencingProxy) connections() int {
	p.mu.Lock()
	defer p.mu.Unlock()
	return len(p.open)
}

// newHTTP2BlobRegistry is an HTTP/2 registry behind a silencingProxy, reached
// with the client that a real pull makes; only the test certificate is added.
func newHTTP2BlobRegistry(t *testing.T) (*blobRegistry, *silencingProxy) {
	t.Helper()
	production := ociHTTPClient
	r := startBlobRegistry(t, true)
	proxy := newSilencingProxy(t, r.srv.Listener.Addr().String())
	r.image = proxy.addr + "/org/img:v1"
	trusted := r.srv.Client().Transport.(*http.Transport).TLSClientConfig
	ociHTTPClient = func() *http.Client {
		client := production()
		transport, ok := client.Transport.(*http.Transport)
		if !ok {
			// The default transport, shared: trust the certificate on a copy.
			transport = http.DefaultTransport.(*http.Transport).Clone()
			client.Transport = transport
		}
		transport.TLSClientConfig = trusted.Clone()
		return client
	}
	return r, proxy
}

func TestBlobDownloadLeavesADeadHTTP2Connection(t *testing.T) {
	for _, where := range []string{"headers", "body"} {
		t.Run(where, func(t *testing.T) {
			r, proxy := newHTTP2BlobRegistry(t)
			shortStallLimit(t, 2*time.Second)
			r.respond = func(w http.ResponseWriter, n int) {
				if n == 1 {
					if where == "body" {
						w.Header().Set("Content-Length", strconv.Itoa(len(r.layer)))
						w.Write(r.layer[:len(r.layer)/2])
						w.(http.Flusher).Flush()
						time.Sleep(200 * time.Millisecond)
					}
					proxy.silence()
					return
				}
				w.Write(r.layer)
			}
			done, err := r.pull(t, deadline(t))
			if err != nil {
				t.Fatalf("pull: %v", err)
			}
			if done != r.total || proxy.connections() != 2 {
				t.Errorf("progress %d of %d over %d connections, want all over 2", done, r.total, proxy.connections())
			}
		})
	}
}

func TestTokenAndManifestRequestsLeaveADeadHTTP2Connection(t *testing.T) {
	for _, path := range []string{"/v2/", "/token", "/manifests/"} {
		t.Run(strings.Trim(path, "/"), func(t *testing.T) {
			r, proxy := newHTTP2BlobRegistry(t)
			shortStallLimit(t, 2*time.Second)
			var silenced, plain atomic.Bool
			r.before = func(req *http.Request) {
				if req.ProtoMajor != 2 {
					plain.Store(true)
				}
				if strings.Contains(req.URL.Path, path) && silenced.CompareAndSwap(false, true) {
					proxy.silence()
				}
			}
			p := &ociPuller{client: ociHTTPClient(), host: proxy.addr, repo: "org/img"}
			request := func() error {
				if err := p.authorize(deadline(t)); err != nil {
					return err
				}
				_, _, err := p.fetchManifest(deadline(t), "v1")
				return err
			}
			if err := request(); err == nil {
				t.Fatal("the request over the silent connection succeeded")
			}
			if err := request(); err != nil {
				t.Fatalf("the next try over the same client: %v", err)
			}
			if plain.Load() || proxy.connections() != 2 {
				t.Errorf("HTTP/1 used: %v; %d connections, want HTTP/2 and 2", plain.Load(), proxy.connections())
			}
		})
	}
}

// A size lookup is tried again, so it needs the client that drops a dead
// connection.
func TestImageSizeLookupUsesTheRegistryClient(t *testing.T) {
	saved := ociHTTPClient
	t.Cleanup(func() { ociHTTPClient = saved })
	stop := errors.New("stop")
	ociHTTPClient = func() *http.Client {
		return &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) { return nil, stop })}
	}
	if _, err := imageSizeLookup(deadline(t), "registry.invalid/org/img:v1"); !errors.Is(err, stop) {
		t.Errorf("err = %v, want the registry client's", err)
	}
}
