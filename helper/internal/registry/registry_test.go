package registry

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
)

func desc(digest, arch, variant string) Descriptor {
	d := Descriptor{Digest: digest}
	d.Platform = &struct {
		Architecture string `json:"architecture"`
		Variant      string `json:"variant"`
	}{arch, variant}
	return d
}

func TestPickPlatformMatchesTheEngine(t *testing.T) {
	plain := []Descriptor{desc("arm", "arm64", "v8"), desc("amd", "amd64", "")}
	variants := []Descriptor{desc("amd", "amd64", ""), desc("v2", "amd64", "v2")}
	for _, c := range []struct {
		list     []Descriptor
		platform string
		want     string
	}{
		{plain, "linux/amd64", "amd"},
		{plain, "linux/arm64", "arm"},
		{plain, "linux/amd64/v2", "amd"}, // a lone variantless amd64 serves v2
		{variants, "linux/amd64/v2", "v2"},
		{variants, "linux/amd64/v3", ""},
		{[]Descriptor{desc("v2", "amd64", "v2")}, "linux/amd64", ""},
	} {
		got := ""
		if d := PickPlatform(c.list, c.platform); d != nil {
			got = d.Digest
		}
		if got != c.want {
			t.Errorf("%s in %v: got %q, want %q", c.platform, c.list, got, c.want)
		}
	}
}

// challengeRegistry has no /token. It answers 401 with a Bearer challenge
// that names realm, as quay.io does, and accepts only the token that realm
// issues.
type challengeRegistry struct {
	realm string // "" = this server's /v2/auth
	asked []string
}

func (f *challengeRegistry) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	switch {
	case r.URL.Path == "/v2/auth":
		f.asked = append(f.asked, r.URL.RawQuery)
		if r.URL.Query().Get("service") != "quay.io" || r.URL.Query().Get("scope") != "repository:org/img:pull" {
			http.Error(w, "bad scope", http.StatusBadRequest)
			return
		}
		_, _ = w.Write([]byte(`{"access_token":"q"}`))
	case r.Header.Get("Authorization") != "Bearer q":
		realm := f.realm
		if realm == "" {
			realm = "http://" + r.Host + "/v2/auth"
		}
		w.Header().Set("WWW-Authenticate", `Bearer realm="`+realm+`",service="quay.io",scope="repository:org/img:pull"`)
		w.WriteHeader(http.StatusUnauthorized)
	case r.URL.Path == "/v2/org/img/manifests/latest":
		_, _ = w.Write([]byte(`{"layers":[]}`))
	default:
		http.NotFound(w, r)
	}
}

func TestClientFollowsABearerChallenge(t *testing.T) {
	f := &challengeRegistry{}
	srv := httptest.NewServer(f)
	defer srv.Close()
	c := New(srv.URL)
	if _, _, err := c.Manifest(context.Background(), "org/img", "latest"); err != nil {
		t.Fatalf("manifest through a challenge: %v", err)
	}
	if _, _, err := c.Manifest(context.Background(), "org/img", "latest"); err != nil || len(f.asked) != 1 {
		t.Fatalf("second manifest: %v, token requests %v", err, f.asked)
	}
}

func TestClientRefusesARealmOnAnotherHost(t *testing.T) {
	other := httptest.NewServer(&challengeRegistry{})
	defer other.Close()
	f := &challengeRegistry{realm: other.URL + "/v2/auth"}
	srv := httptest.NewServer(f)
	defer srv.Close()
	_, _, err := New(srv.URL).Manifest(context.Background(), "org/img", "latest")
	var se *StatusError
	if !errors.As(err, &se) || se.Status != http.StatusUnauthorized {
		t.Fatalf("realm on another host: %v, want HTTP 401", err)
	}
}

func TestParseBearer(t *testing.T) {
	for in, want := range map[string][2]string{
		`Bearer realm="https://ghcr.io/token",service="ghcr.io",scope="repository:a/b:pull"`: {"https://ghcr.io/token", "ghcr.io"},
		`bearer service="quay.io", realm="https://quay.io/v2/auth"`:                          {"https://quay.io/v2/auth", "quay.io"},
		`Bearer realm=https://x.test/auth`:                                                   {"https://x.test/auth", ""},
	} {
		realm, service, ok := parseBearer(in)
		if !ok || realm != want[0] || service != want[1] {
			t.Errorf("parseBearer(%q) = %q %q %v", in, realm, service, ok)
		}
	}
	for _, in := range []string{"", `Basic realm="x"`, `Bearer service="quay.io"`, `Bearer realm="unterminated`} {
		if _, _, ok := parseBearer(in); ok {
			t.Errorf("parseBearer(%q) accepted", in)
		}
	}
}
