// Package registry is the helper's small anonymous OCI registry client: pull
// tokens, manifests (verified against their digest) and blob streams. It
// backs the live-overlay preflight (overlay.go) and the engine's local
// download cache (internal/regcache).
package registry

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
	"strings"
	"sync"
)

// AcceptManifest is the manifest media types the engine accepts.
const AcceptManifest = "application/vnd.oci.image.index.v1+json, " +
	"application/vnd.oci.image.manifest.v1+json, " +
	"application/vnd.docker.distribution.manifest.list.v2+json, " +
	"application/vnd.docker.distribution.manifest.v2+json"

// maxManifest bounds a manifest body.
const maxManifest = 4 << 20

// Descriptor is an OCI content descriptor.
type Descriptor struct {
	MediaType   string            `json:"mediaType"`
	Digest      string            `json:"digest"`
	Size        int64             `json:"size"`
	Annotations map[string]string `json:"annotations,omitempty"`
	Platform    *struct {
		Architecture string `json:"architecture"`
		Variant      string `json:"variant"`
	} `json:"platform,omitempty"`
}

// Manifest is an OCI image manifest or index.
type Manifest struct {
	MediaType   string            `json:"mediaType"`
	Manifests   []Descriptor      `json:"manifests,omitempty"`
	Config      Descriptor        `json:"config"`
	Layers      []Descriptor      `json:"layers,omitempty"`
	Annotations map[string]string `json:"annotations,omitempty"`
}

// StatusError is a non-success registry answer.
type StatusError struct {
	URL    string
	Status int
}

func (e *StatusError) Error() string { return fmt.Sprintf("GET %s: HTTP %d", e.URL, e.Status) }

// IsNotFound reports a 404 from the registry. ghcr.io also answers 401 to an
// anonymous token for a repository that does not exist.
func IsNotFound(err error) bool {
	var se *StatusError
	return errors.As(err, &se) && (se.Status == http.StatusNotFound || se.Status == http.StatusUnauthorized)
}

// Client talks to one registry (e.g. https://ghcr.io) anonymously.
//
// It first asks <Base>/token for a pull token, as ghcr.io serves it. A
// registry without that address (quay.io) answers 401 with a Bearer
// challenge that names its token service. The client then gets the token
// there, but only from a service on the same scheme and host as Base.
type Client struct {
	Base string
	HTTP *http.Client

	mu     sync.Mutex
	tokens map[string]string
	// realm and service come from a Bearer challenge; realm is "" until
	// the registry sends one.
	realm, service string
}

// New returns a client for base.
func New(base string) *Client {
	return &Client{Base: strings.TrimRight(base, "/"), HTTP: http.DefaultClient}
}

func (c *Client) token(ctx context.Context, repo string, fresh bool) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if t, ok := c.tokens[repo]; ok && !fresh {
		return t, nil
	}
	scope := url.Values{"scope": {"repository:" + repo + ":pull"}}
	learned := c.realm != ""
	u := c.tokenURL(scope)
	tok, resp, err := c.fetchToken(ctx, u)
	if err != nil {
		return "", err
	}
	if resp.StatusCode != http.StatusOK && !learned && c.learnLocked(resp.Header) {
		// <Base>/token is not the token service; the challenge named it.
		learned, u = true, c.tokenURL(scope)
		if tok, resp, err = c.fetchToken(ctx, u); err != nil {
			return "", err
		}
	}
	switch {
	case resp.StatusCode == http.StatusOK:
	case !learned && resp.StatusCode != http.StatusUnauthorized && resp.StatusCode != http.StatusForbidden:
		// No <Base>/token and no challenge yet: ask without a token. A
		// registry that needs one answers with a challenge (see Get).
		tok = ""
	default:
		return "", &StatusError{URL: u, Status: resp.StatusCode}
	}
	if c.tokens == nil {
		c.tokens = map[string]string{}
	}
	c.tokens[repo] = tok
	return tok, nil
}

func (c *Client) tokenURL(scope url.Values) string {
	if c.realm == "" {
		return c.Base + "/token?" + scope.Encode()
	}
	q := url.Values{"scope": scope["scope"]}
	if c.service != "" {
		q.Set("service", c.service)
	}
	return c.realm + "?" + q.Encode()
}

// fetchToken GETs a token address. The token is "" unless the answer is
// 200 with a token in JSON; a 200 without one is an error.
func (c *Client) fetchToken(ctx context.Context, u string) (string, *http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return "", nil, err
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return "", nil, fmt.Errorf("token: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<16))
		return "", resp, nil
	}
	var t struct {
		Token       string `json:"token"`
		AccessToken string `json:"access_token"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&t); err != nil {
		return "", nil, fmt.Errorf("token decode: %w", err)
	}
	if t.Token == "" {
		t.Token = t.AccessToken
	}
	return t.Token, resp, nil
}

// learnChallenge reads a Bearer challenge (WWW-Authenticate) and keeps its
// token service when it is on the registry's own scheme and host. It
// reports whether the client now knows a token service.
func (c *Client) learnChallenge(h http.Header) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.learnLocked(h)
}

func (c *Client) learnLocked(h http.Header) bool {
	realm, service, ok := parseBearer(h.Get("WWW-Authenticate"))
	if !ok {
		return c.realm != ""
	}
	base, err1 := url.Parse(c.Base)
	ru, err2 := url.Parse(realm)
	if err1 != nil || err2 != nil || ru.Scheme != base.Scheme || !strings.EqualFold(ru.Host, base.Host) ||
		ru.User != nil || ru.RawQuery != "" || ru.Fragment != "" {
		return c.realm != ""
	}
	c.realm, c.service = ru.String(), service
	return true
}

// parseBearer reads realm and service from `Bearer realm="...",service="..."`.
func parseBearer(v string) (realm, service string, ok bool) {
	scheme, rest, found := strings.Cut(strings.TrimSpace(v), " ")
	if !found || !strings.EqualFold(scheme, "Bearer") {
		return "", "", false
	}
	for rest = strings.TrimSpace(rest); rest != ""; {
		k, after, found := strings.Cut(rest, "=")
		if !found {
			break
		}
		k = strings.ToLower(strings.TrimSpace(k))
		var val string
		if strings.HasPrefix(after, `"`) {
			end := strings.Index(after[1:], `"`)
			if end < 0 {
				return "", "", false
			}
			val, rest = after[1:1+end], after[2+end:]
		} else {
			val, rest, _ = strings.Cut(after, ",")
		}
		rest = strings.TrimLeft(strings.TrimSpace(rest), ",")
		rest = strings.TrimSpace(rest)
		switch k {
		case "realm":
			realm = val
		case "service":
			service = val
		}
	}
	return realm, service, realm != ""
}

// Get performs an authorized GET of /v2/<repo>/<path>. header is copied onto
// the request (Accept, Range). The caller closes the body of a non-nil
// response; any status other than 200 and 206 is a *StatusError.
func (c *Client) Get(ctx context.Context, repo, path string, header http.Header) (*http.Response, error) {
	u := fmt.Sprintf("%s/v2/%s/%s", c.Base, repo, path)
	for attempt := 0; ; attempt++ {
		tok, err := c.token(ctx, repo, attempt > 0)
		if err != nil {
			return nil, err
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
		if err != nil {
			return nil, err
		}
		for k, v := range header {
			req.Header[k] = v
		}
		if tok != "" {
			req.Header.Set("Authorization", "Bearer "+tok)
		}
		resp, err := c.HTTP.Do(req)
		if err != nil {
			return nil, err
		}
		if resp.StatusCode == http.StatusUnauthorized && attempt == 0 {
			// An expired token, or a registry whose challenge names its
			// token service: fetch a fresh token once.
			c.learnChallenge(resp.Header)
			resp.Body.Close()
			continue
		}
		if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusPartialContent {
			resp.Body.Close()
			return nil, &StatusError{URL: u, Status: resp.StatusCode}
		}
		return resp, nil
	}
}

// ManifestBytes fetches a manifest by tag or digest. A digest reference is
// verified against the body.
func (c *Client) ManifestBytes(ctx context.Context, repo, ref string) ([]byte, string, error) {
	resp, err := c.Get(ctx, repo, "manifests/"+ref, http.Header{"Accept": {AcceptManifest}})
	if err != nil {
		return nil, "", err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxManifest+1))
	if err != nil {
		return nil, "", err
	}
	if len(body) > maxManifest {
		return nil, "", fmt.Errorf("manifest %s@%s is too large", repo, ref)
	}
	digest := Digest(body)
	if strings.HasPrefix(ref, "sha256:") && digest != ref {
		return nil, "", fmt.Errorf("manifest %s@%s: content digest is %s", repo, ref, digest)
	}
	return body, digest, nil
}

// Manifest fetches and decodes a manifest; the returned digest is the body's.
func (c *Client) Manifest(ctx context.Context, repo, ref string) (*Manifest, string, error) {
	body, digest, err := c.ManifestBytes(ctx, repo, ref)
	if err != nil {
		return nil, "", err
	}
	var m Manifest
	if err := json.Unmarshal(body, &m); err != nil {
		return nil, "", fmt.Errorf("manifest %s@%s: %w", repo, ref, err)
	}
	return &m, digest, nil
}

// PlatformNotFound is returned when an index has no entry for the platform.
var PlatformNotFound = errors.New("platform not in the image index")

// ResolvePlatform resolves ref to the platform manifest for platform
// ("linux/amd64", "linux/amd64/v2", "linux/arm64"), selecting the index entry
// the way the engine does (tacklebox purefs.ResolveManifestObserved). It
// returns the platform manifest and its digest.
func (c *Client) ResolvePlatform(ctx context.Context, repo, ref, platform string) (*Manifest, string, error) {
	m, digest, err := c.Manifest(ctx, repo, ref)
	if err != nil {
		return nil, "", err
	}
	if len(m.Manifests) == 0 {
		return m, digest, nil
	}
	pick := PickPlatform(m.Manifests, platform)
	if pick == nil {
		return nil, "", fmt.Errorf("%s:%s %s: %w", repo, ref, platform, PlatformNotFound)
	}
	pm, pd, err := c.Manifest(ctx, repo, pick.Digest)
	if err != nil {
		return nil, "", err
	}
	if len(pm.Manifests) > 0 {
		return nil, "", fmt.Errorf("%s@%s is an index, not a platform manifest", repo, pick.Digest)
	}
	return pm, pd, nil
}

// PickPlatform selects an index entry exactly as the engine does: amd64 by
// exact variant (a lone variantless amd64 entry serves amd64/v2), arm64 with
// no variant or v8.
func PickPlatform(manifests []Descriptor, platform string) *Descriptor {
	parts := strings.Split(strings.TrimPrefix(strings.TrimSpace(platform), "linux/"), "/")
	arch, variant := parts[0], ""
	if arch == "" {
		arch = "amd64"
	}
	if len(parts) > 1 {
		variant = parts[1]
	}
	for i := range manifests {
		d := &manifests[i]
		if d.Platform == nil || d.Platform.Architecture != arch {
			continue
		}
		if arch == "arm64" {
			if d.Platform.Variant == "" || d.Platform.Variant == "v8" {
				return d
			}
		} else if d.Platform.Variant == variant {
			return d
		}
	}
	if arch == "amd64" && variant == "v2" {
		var fallback *Descriptor
		for i := range manifests {
			d := &manifests[i]
			if d.Platform != nil && d.Platform.Architecture == "amd64" {
				if d.Platform.Variant != "" {
					return nil
				}
				if fallback == nil {
					fallback = d
				}
			}
		}
		return fallback
	}
	return nil
}

// Digest is the sha256 digest of b.
func Digest(b []byte) string {
	sum := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(sum[:])
}
