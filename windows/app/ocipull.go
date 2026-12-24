package main

// Windows-side image pre-download (docs/branding-and-distribution.md §3).
//
// Principle: Windows does all networking; the deployer does none. A laptop's
// Wi-Fi does not exist in the deployer initramfs, so any image byte that is
// not on disk before the reboot may never arrive. This pulls the selected
// bootc image into C:\wootc\bundle\oci while the user's working Windows
// network is still around — a plain-file OCI image layout, chosen because it
// is NTFS-safe (no xattrs, no whiteouts, no storage-driver expectations —
// exactly the #196 containers-storage trap) and digest-addressed, so
// verification is inherent: every blob is streamed through sha256 and
// refused on mismatch.
//
// Deliberately implemented against the OCI distribution HTTP API directly —
// four requests and a checksum — rather than pulling in a container stack:
// the app needs "download and verify some blobs", not image storage.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	mtOCIIndex      = "application/vnd.oci.image.index.v1+json"
	mtOCIManifest   = "application/vnd.oci.image.manifest.v1+json"
	mtDockerList    = "application/vnd.docker.distribution.manifest.list.v2+json"
	mtDockerV2      = "application/vnd.docker.distribution.manifest.v2+json"
	manifestAccepts = mtOCIIndex + ", " + mtOCIManifest + ", " + mtDockerList + ", " + mtDockerV2
)

type ociDescriptor struct {
	MediaType string `json:"mediaType"`
	Digest    string `json:"digest"`
	Size      int64  `json:"size"`
	Platform  *struct {
		Architecture string `json:"architecture"`
		OS           string `json:"os"`
	} `json:"platform,omitempty"`
	Annotations map[string]string `json:"annotations,omitempty"`
}

type ociManifest struct {
	MediaType string          `json:"mediaType"`
	Config    ociDescriptor   `json:"config"`
	Layers    []ociDescriptor `json:"layers"`
	Manifests []ociDescriptor `json:"manifests"` // present when this is an index
}

// registryRef splits ghcr.io/org/name:tag (or @sha256:…) into its parts.
func registryRef(imageRef string) (host, repo, ref string, err error) {
	rest := imageRef
	if i := strings.Index(rest, "/"); i > 0 {
		host, rest = rest[:i], rest[i+1:]
	} else {
		return "", "", "", fmt.Errorf("image ref %q has no registry host", imageRef)
	}
	ref = "latest"
	if i := strings.Index(rest, "@"); i >= 0 {
		rest, ref = rest[:i], rest[i+1:]
	} else if i := strings.LastIndex(rest, ":"); i >= 0 {
		rest, ref = rest[:i], rest[i+1:]
	}
	if rest == "" || ref == "" {
		return "", "", "", fmt.Errorf("cannot parse image ref %q", imageRef)
	}
	return host, rest, ref, nil
}

// ociHTTPClient makes the client for registry requests, swappable so tests
// can reach a local TLS registry. It has no time limit of its own.
//
// Over HTTP/2, a cancelled request ends only its stream: the next request goes
// to the same connection, even a dead one. So a connection that sends nothing
// is pinged, and closed when the ping gets no answer. Both waits together are
// half of ociStallLimit, so a dead connection is gone before a retry.
var ociHTTPClient = func() *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.HTTP2 = &http.HTTP2Config{SendPingTimeout: ociStallLimit / 4, PingTimeout: ociStallLimit / 4}
	return &http.Client{Transport: transport}
}

// blobAttempts is how often one blob is requested in total. blobRetryPause is
// the wait before the second request; it doubles after that. Tests shorten it.
const blobAttempts = 3

var blobRetryPause = 2 * time.Second

// ociStallLimit is how long a registry may send nothing. It cancels one blob
// attempt; it is also the time limit of a token or manifest request. A blob
// download has no limit on its total time. Tests shorten it.
var ociStallLimit = time.Minute

// errBlobStalled marks a blob attempt that ociStallLimit cancelled.
var errBlobStalled = errors.New("no data arrived")

// withinStallLimit gives one token or manifest request, its body included,
// ociStallLimit to finish. A request that runs into this limit gets an error
// that does not wrap context.DeadlineExceeded: the migration diagnostics take
// that for a cancel. The caller's own cancel or deadline passes through.
func withinStallLimit(ctx context.Context, what string, request func(context.Context) error) error {
	limit := ociStallLimit
	limited, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	err := request(limited)
	if err != nil && ctx.Err() == nil && limited.Err() == context.DeadlineExceeded {
		return fmt.Errorf("%s: no complete answer from the registry within %s", what, limit)
	}
	return err
}

// httpStatusError is a registry answer other than 200.
type httpStatusError struct {
	path string
	code int
}

func (e *httpStatusError) Error() string { return fmt.Sprintf("GET %s: HTTP %d", e.path, e.code) }

// bodyError is a blob body that broke off: the rest never arrived.
type bodyError struct{ err error }

func (e *bodyError) Error() string { return e.err.Error() }
func (e *bodyError) Unwrap() error { return e.err }

// transientBlobError reports whether another request can succeed: a transport
// error, a body that ended early, HTTP 429 or HTTP 5xx. A digest mismatch,
// any other answer and a local file error are final.
func transientBlobError(err error) bool {
	var status *httpStatusError
	if errors.As(err, &status) {
		return status.code == http.StatusTooManyRequests || status.code >= 500
	}
	var transport *url.Error
	var body *bodyError
	return errors.As(err, &transport) || errors.As(err, &body)
}

// ociPuller carries one pull's registry session (anonymous bearer token).
type ociPuller struct {
	client *http.Client
	host   string
	repo   string
	token  string
}

// authorize performs the anonymous token dance the OCI distribution spec
// describes: an unauthenticated /v2/ probe answers 401 with a
// WWW-Authenticate header naming the token endpoint; a GET there returns a
// pull-scoped anonymous token. Public images need nothing more.
func (p *ociPuller) authorize(ctx context.Context) error {
	var resp *http.Response
	err := withinStallLimit(ctx, "GET /v2/", func(ctx context.Context) error {
		req, err := http.NewRequestWithContext(ctx, "GET", "https://"+p.host+"/v2/", nil)
		if err != nil {
			return err
		}
		resp, err = p.client.Do(req)
		return err
	})
	if err != nil {
		return err
	}
	// Only the status and the headers are read.
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		return nil // open registry, no token needed
	}
	hdr := resp.Header.Get("Www-Authenticate")
	if !strings.HasPrefix(hdr, "Bearer ") {
		return nil
	}
	params := map[string]string{}
	for _, kv := range strings.Split(strings.TrimPrefix(hdr, "Bearer "), ",") {
		if k, v, ok := strings.Cut(strings.TrimSpace(kv), "="); ok {
			params[k] = strings.Trim(v, `"`)
		}
	}
	if params["realm"] == "" {
		return fmt.Errorf("registry %s: unparseable auth challenge %q", p.host, hdr)
	}
	tokURL := params["realm"] + "?service=" + params["service"] +
		"&scope=repository:" + p.repo + ":pull"
	return withinStallLimit(ctx, "registry token", func(ctx context.Context) error {
		return p.fetchToken(ctx, tokURL, params["realm"])
	})
}

// fetchToken gets the anonymous token from the registry's token endpoint.
func (p *ociPuller) fetchToken(ctx context.Context, tokURL, realm string) error {
	treq, err := http.NewRequestWithContext(ctx, "GET", tokURL, nil)
	if err != nil {
		return err
	}
	tresp, err := p.client.Do(treq)
	if err != nil {
		return fmt.Errorf("registry token: %w", err)
	}
	defer tresp.Body.Close()
	if tresp.StatusCode != http.StatusOK {
		return fmt.Errorf("registry token: HTTP %d from %s", tresp.StatusCode, realm)
	}
	var tok struct {
		Token       string `json:"token"`
		AccessToken string `json:"access_token"`
	}
	if err := json.NewDecoder(io.LimitReader(tresp.Body, 1<<20)).Decode(&tok); err != nil {
		return fmt.Errorf("registry token: %w", err)
	}
	p.token = tok.Token
	if p.token == "" {
		p.token = tok.AccessToken
	}
	return nil
}

func (p *ociPuller) get(ctx context.Context, path, accept string) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, "GET", "https://"+p.host+"/v2/"+p.repo+"/"+path, nil)
	if err != nil {
		return nil, err
	}
	if accept != "" {
		req.Header.Set("Accept", accept)
	}
	if p.token != "" {
		// Go drops the Authorization header itself on cross-host redirects
		// (blob GETs bounce to a CDN), which is exactly right.
		req.Header.Set("Authorization", "Bearer "+p.token)
	}
	resp, err := p.client.Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK {
		resp.Body.Close()
		return nil, &httpStatusError{path: path, code: resp.StatusCode}
	}
	return resp, nil
}

// readManifest reads one manifest or index, within ociStallLimit.
func (p *ociPuller) readManifest(ctx context.Context, ref string) (raw []byte, err error) {
	err = withinStallLimit(ctx, "manifest "+ref, func(ctx context.Context) error {
		resp, err := p.get(ctx, "manifests/"+ref, manifestAccepts)
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		raw, err = io.ReadAll(io.LimitReader(resp.Body, 32<<20))
		return err
	})
	if err != nil {
		return nil, err
	}
	return raw, nil
}

// fetchManifest returns the platform manifest's raw bytes and digest,
// resolving one level of multi-arch index to linux/amd64.
func (p *ociPuller) fetchManifest(ctx context.Context, ref string) ([]byte, string, error) {
	raw, err := p.readManifest(ctx, ref)
	if err != nil {
		return nil, "", err
	}
	sum := sha256.Sum256(raw)
	digest := "sha256:" + hex.EncodeToString(sum[:])
	// A ref pinned by digest must hash to that digest — this is the
	// fail-closed heart of the whole download.
	if strings.HasPrefix(ref, "sha256:") && ref != digest {
		return nil, "", fmt.Errorf("manifest %s hashed to %s — refusing tampered content", ref, digest)
	}
	var m ociManifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, "", fmt.Errorf("parse manifest: %w", err)
	}
	if m.MediaType == mtOCIIndex || m.MediaType == mtDockerList || len(m.Manifests) > 0 {
		for _, d := range m.Manifests {
			if d.Platform != nil && d.Platform.OS == "linux" && d.Platform.Architecture == "amd64" {
				return p.fetchManifest(ctx, d.Digest)
			}
		}
		return nil, "", fmt.Errorf("no linux/amd64 manifest in index %s", digest)
	}
	return raw, digest, nil
}

// writeBlob streams one blob into blobs/sha256/<hex>, verifying the digest as
// it writes. An existing file of the right size is trusted (its name IS its
// checksum — an earlier verified download) so an interrupted pull resumes
// instead of starting over. A network fault is retried from byte zero, at most
// blobAttempts requests in total; tick never counts a byte twice.
func (p *ociPuller) writeBlob(ctx context.Context, blobDir string, d ociDescriptor, tick func(delta int64)) error {
	hexPart, ok := strings.CutPrefix(d.Digest, "sha256:")
	if !ok {
		return fmt.Errorf("unsupported digest %q", d.Digest)
	}
	final := filepath.Join(blobDir, hexPart)
	if st, err := os.Stat(final); err == nil && st.Size() == d.Size {
		tick(d.Size)
		return nil
	}
	// The furthest byte that tick knows of, over all attempts.
	var ticked int64
	progress := func(written int64) {
		if written > ticked {
			tick(written - ticked)
			ticked = written
		}
	}
	pause, renewed := blobRetryPause, false
	for attempt := 1; ; attempt++ {
		err := p.fetchBlob(ctx, final, d, progress)
		if err == nil {
			return nil
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if attempt == blobAttempts {
			return err
		}
		// A registry token can expire during a long download.
		var status *httpStatusError
		if errors.As(err, &status) && status.code == http.StatusUnauthorized && !renewed {
			renewed = true
			if err := p.authorize(ctx); err != nil {
				return err
			}
			continue
		}
		if !transientBlobError(err) {
			return err
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(pause):
		}
		pause *= 2
	}
}

// fetchBlob is one attempt of writeBlob. progress gets the bytes that this
// attempt has written so far. The attempt is cancelled when no data arrives
// for ociStallLimit, which also covers the wait for the response headers: a
// connection can go silent without an error.
func (p *ociPuller) fetchBlob(ctx context.Context, final string, d ociDescriptor, progress func(written int64)) error {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	limit := ociStallLimit
	// Not a wrapped context.Canceled: the engine takes that for the user's.
	errStalled := fmt.Errorf("blob %s: %w for %s", d.Digest, errBlobStalled, limit)
	stalled := time.AfterFunc(limit, func() { cancel(errStalled) })
	defer stalled.Stop()
	resp, err := p.get(ctx, "blobs/"+d.Digest, "")
	if err != nil {
		if context.Cause(ctx) == errStalled {
			return &bodyError{errStalled}
		}
		return err
	}
	defer resp.Body.Close()
	tmp := final + ".part"
	f, err := os.Create(tmp)
	if err != nil {
		return err
	}
	h := sha256.New()
	buf := make([]byte, 1<<20)
	var written int64
	for {
		n, rerr := resp.Body.Read(buf)
		stalled.Reset(limit)
		if n > 0 {
			h.Write(buf[:n])
			if _, werr := f.Write(buf[:n]); werr != nil {
				f.Close()
				os.Remove(tmp)
				return werr
			}
			written += int64(n)
			progress(written)
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			f.Close()
			os.Remove(tmp)
			if context.Cause(ctx) == errStalled {
				rerr = errStalled
			}
			return &bodyError{rerr}
		}
	}
	if err := f.Close(); err != nil {
		os.Remove(tmp)
		return err
	}
	if got := "sha256:" + hex.EncodeToString(h.Sum(nil)); got != d.Digest {
		os.Remove(tmp)
		err := fmt.Errorf("blob %s downloaded as %s — refusing corrupted or tampered content", d.Digest, got)
		if written < d.Size {
			// A body without a length can end early without a read error.
			return &bodyError{err}
		}
		return err
	}
	if d.Size >= 0 && written != d.Size {
		os.Remove(tmp)
		return fmt.Errorf("blob %s: got %d bytes, manifest says %d", d.Digest, written, d.Size)
	}
	return os.Rename(tmp, final)
}

// discardIncompleteBlobs removes the *.part files that an interrupted pull
// left behind (#288). writeBlob only renames a .part to its final name after
// the digest check passes, so a .part is never trusted: it is either
// re-created from byte zero by the retry, or it belongs to a layer the retry
// no longer needs (the user picked a different image) and would otherwise
// hold gigabytes of C: for good. Completed blobs are left alone; their name
// is their verified checksum, so the retry reuses them.
func discardIncompleteBlobs(blobDir string) error {
	entries, err := os.ReadDir(blobDir)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".part") {
			continue
		}
		if err := os.Remove(filepath.Join(blobDir, e.Name())); err != nil && !os.IsNotExist(err) {
			return fmt.Errorf("discard incomplete blob %s: %w", e.Name(), err)
		}
	}
	return nil
}

// pullImageToOCILayout downloads imageRef into an OCI image layout at destDir.
// Returns the platform manifest digest and the total layout size. progress is
// called with cumulative verified bytes against the expected total.
func pullImageToOCILayout(ctx context.Context, imageRef, destDir string, progress func(done, total int64)) (string, int64, error) {
	return pullImageAsToOCILayout(ctx, imageRef, imageRef, destDir, progress)
}

// pullImageAsToOCILayout downloads pullRef and names it imageRef in the
// layout: a custom image is downloaded by the digest that was checked
// (#212) but keeps its tag, so the installed system follows the tag.
func pullImageAsToOCILayout(ctx context.Context, pullRef, imageRef, destDir string, progress func(done, total int64)) (string, int64, error) {
	host, repo, ref, err := registryRef(pullRef)
	if err != nil {
		return "", 0, err
	}
	p := &ociPuller{client: ociHTTPClient(), host: host, repo: repo}
	if err := p.authorize(ctx); err != nil {
		return "", 0, err
	}
	raw, digest, err := p.fetchManifest(ctx, ref)
	if err != nil {
		return "", 0, err
	}
	var m ociManifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return "", 0, err
	}
	blobDir := filepath.Join(destDir, "blobs", "sha256")
	if err := os.MkdirAll(blobDir, 0o755); err != nil {
		return "", 0, err
	}
	if err := discardIncompleteBlobs(blobDir); err != nil {
		return "", 0, err
	}
	var total int64 = m.Config.Size
	for _, l := range m.Layers {
		total += l.Size
	}
	var done int64
	tick := func(delta int64) {
		done += delta
		if progress != nil {
			progress(done, total)
		}
	}
	if err := p.writeBlob(ctx, blobDir, m.Config, tick); err != nil {
		return "", 0, err
	}
	for _, l := range m.Layers {
		if err := ctx.Err(); err != nil {
			return "", 0, err
		}
		if err := p.writeBlob(ctx, blobDir, l, tick); err != nil {
			return "", 0, err
		}
	}
	// The manifest itself is a blob too, then the layout metadata that makes
	// this a valid `oci:` transport source for podman and fisherman.
	manifestPath := filepath.Join(blobDir, strings.TrimPrefix(digest, "sha256:"))
	if err := os.WriteFile(manifestPath, raw, 0o644); err != nil {
		return "", 0, err
	}
	mt := m.MediaType
	if mt == "" {
		mt = mtOCIManifest
	}
	index := map[string]any{
		"schemaVersion": 2,
		"manifests": []map[string]any{{
			"mediaType": mt,
			"digest":    digest,
			"size":      len(raw),
			"annotations": map[string]string{
				"org.opencontainers.image.ref.name": imageRef,
			},
		}},
	}
	idx, err := json.Marshal(index)
	if err != nil {
		return "", 0, err
	}
	if err := os.WriteFile(filepath.Join(destDir, "index.json"), idx, 0o644); err != nil {
		return "", 0, err
	}
	if err := os.WriteFile(filepath.Join(destDir, "oci-layout"),
		[]byte(`{"imageLayoutVersion":"1.0.0"}`), 0o644); err != nil {
		return "", 0, err
	}
	return digest, total, nil
}

// reuseStagedBundleAt checks the completed OCI fast path and cleans any
// unverified download pieces before reusing it. A previous process can have
// reached the layout commit point with an orphaned .part from an older pull;
// skipping the network must not preserve that unfinished artifact.
func reuseStagedBundleAt(dir, imageRef string) (bool, error) {
	return reusePinnedBundleAt(dir, imageRef, "")
}

// reusePinnedBundleAt is reuseStagedBundleAt for a download pinned to
// digest: a bundle of the same tag with other bytes is not reused.
func reusePinnedBundleAt(dir, imageRef, digest string) (bool, error) {
	b := readBundleInfoAt(dir)
	if b == nil || b.Image != imageRef || (digest != "" && b.Digest != digest) {
		return false, nil
	}
	blobDir := filepath.Join(dir, "oci", "blobs", "sha256")
	if _, err := os.Stat(blobDir); err != nil {
		if os.IsNotExist(err) {
			return false, nil
		}
		return false, err
	}
	if err := discardIncompleteBlobs(blobDir); err != nil {
		return false, err
	}
	return true, nil
}

// stageImageBundle is the "Downloading your Linux system" pipeline step: pull
// cfg's image into C:\wootc\bundle\oci and record bundle.json so the deployer
// finds and verifies it. A bundle already staged for this exact ref is reused
// (its blob names are its checksums), so retries and reinstalls skip the
// gigabytes.
//
// pin, when set, is the digest a signature check approved (#212): the
// download is that digest and nothing else, and bundle.json records the full
// signer so the deployer refuses any other source for this image.
func stageImageBundle(ctx context.Context, imageRef, pin string, signer customImageSigner, progress func(done, total int64)) error {
	return stageImageBundleAt(ctx, bundleDir(), imageRef, pin, signer, progress)
}

// stageImageBundleAt is stageImageBundle at dir, for tests.
func stageImageBundleAt(ctx context.Context, dir, imageRef, pin string, signer customImageSigner, progress func(done, total int64)) error {
	ociDir := filepath.Join(dir, "oci")
	pullRef := imageRef
	if pin != "" {
		var err error
		if pullRef, err = pinnedRef(imageRef, pin); err != nil {
			return err
		}
	}
	reused, err := reusePinnedBundleAt(dir, imageRef, pin)
	if err != nil {
		return fmt.Errorf("cleaning incomplete image download: %w", err)
	}
	if reused {
		if b := readBundleInfoAt(dir); pin == "" || bundleHasSigner(b, signer) {
			return nil
		}
		// Same bytes, checked for another signer: record this signer.
	} else {
		digest, size, err := pullImageAsToOCILayout(ctx, pullRef, imageRef, ociDir, progress)
		if err != nil {
			return fmt.Errorf("downloading %s for offline install: %w — check the internet connection and try again", imageRef, err)
		}
		if pin != "" && digest != pin {
			return fmt.Errorf("downloaded %s as %s, not the checked %s", imageRef, digest, pin)
		}
		info := BundleInfo{
			Image: imageRef, Digest: digest, StoreBytes: size,
			CreatedAt: time.Now().UTC().Format(time.RFC3339),
			Source:    "predownload",
			SignedBy:  signer.SignedBy, SignedByKey: signer.SignedByKey, KeySHA256: strings.ToLower(signer.KeySHA256),
		}
		return writeBundleInfoAt(dir, info)
	}
	b := readBundleInfoAt(dir)
	b.SignedBy = signer.SignedBy
	b.SignedByKey = signer.SignedByKey
	b.KeySHA256 = strings.ToLower(signer.KeySHA256)
	return writeBundleInfoAt(dir, *b)
}

func bundleHasSigner(info *BundleInfo, signer customImageSigner) bool {
	return info != nil && info.SignedBy == signer.SignedBy && info.SignedByKey == signer.SignedByKey &&
		info.KeySHA256 == strings.ToLower(signer.KeySHA256)
}

func writeBundleInfoAt(dir string, info BundleInfo) error {
	data, err := json.MarshalIndent(info, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(dir, "bundle.json"), data, 0o644)
}
