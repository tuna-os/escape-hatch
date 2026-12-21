package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestWriteTempRecipeModes(t *testing.T) {
	img := curatedImage{Name: "Test OS", Image: "ghcr.io/example/test:latest", Base: "fedora", Desktop: "gnome"}
	for _, tc := range []struct {
		name       string
		persistent bool
		wantMode   string
		wantStore  bool
	}{
		{name: "installer", wantMode: `"modes":["live"]`},
		{name: "persistent", persistent: true, wantMode: `"modes":["live","persistent"]`, wantStore: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			path, err := writeTempRecipe(img, tc.persistent)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { cleanupTempRecipe(path) })
			raw, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			var parsed map[string]any
			if err := json.Unmarshal(raw, &parsed); err != nil {
				t.Fatalf("recipe is invalid JSON: %v", err)
			}
			compact := strings.ReplaceAll(string(raw), " ", "")
			compact = strings.ReplaceAll(compact, "\n", "")
			if !strings.Contains(compact, tc.wantMode) {
				t.Fatalf("recipe mode mismatch: %s", raw)
			}
			_, hasStore := parsed["shared_store"]
			if hasStore != tc.wantStore {
				t.Fatalf("shared_store present = %v, want %v", hasStore, tc.wantStore)
			}
			if _, err := os.Stat(filepath.Join(filepath.Dir(path), "live-overlay.sh")); err != nil {
				t.Fatalf("overlay script missing: %v", err)
			}
		})
	}
}

func TestWriteTempRecipeFATSafeEnvironmentID(t *testing.T) {
	for _, image := range []string{
		"ghcr.io/tunaos/bonito:gnome",
		"ghcr.io/tunaos/bonito@sha256:0123456789abcdef",
	} {
		t.Run(image, func(t *testing.T) {
			path, err := writeTempRecipe(curatedImage{
				Name: "Test OS", Image: image, Base: "fedora", Desktop: "gnome",
			}, false)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { cleanupTempRecipe(path) })

			raw, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			var recipe struct {
				Environments []struct {
					ID    string `json:"id"`
					Image string `json:"image"`
				} `json:"bootable_environments"`
			}
			if err := json.Unmarshal(raw, &recipe); err != nil {
				t.Fatalf("recipe is invalid JSON: %v", err)
			}
			if len(recipe.Environments) != 1 {
				t.Fatalf("environment count = %d, want 1", len(recipe.Environments))
			}
			env := recipe.Environments[0]
			if env.Image != image {
				t.Errorf("image = %q, want unchanged reference %q", env.Image, image)
			}
			for _, r := range env.ID {
				if !(r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' ||
					r >= '0' && r <= '9' || strings.ContainsRune("._-", r)) {
					t.Errorf("environment ID %q contains non-FAT-safe character %q", env.ID, r)
					break
				}
			}
		})
	}
}

func TestShellQuote(t *testing.T) {
	if got, want := shellQuote("it's"), `'it'\''s'`; got != want {
		t.Fatalf("shellQuote = %q, want %q", got, want)
	}
}
