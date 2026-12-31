package main

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

const movesFixture = `{"schemaVersion":1,"entries":[
 {"id":"joined","listing":"hanthor/joined","name":"Joined","desktopName":"GNOME","distinguisher":"Fedora","base":"Fedora","description":"One.",
  "platforms":{
   "windows-x86_64":{"imageRef":"ghcr.io/a/w:stable","status":"green","bootloader":"grub2","evidence":{"ref":"https://example.org/w","date":"2026-08-22"}},
   "macos-arm64":{"imageRef":"ghcr.io/a/m:stable","verified":false,"stream":"s","cosign":{}},
   "linux":{"imageRef":"ghcr.io/a/l:stable","proven":[{"host":"bootc","ref":"https://example.org/l"}]}}},
 {"id":"unlisted","noListing":"Not listed.","name":"Unlisted","description":"Two.","platforms":{"linux":{"imageRef":"ghcr.io/a/u:stable"}}},
 {"id":"held","listing":"hanthor/joined-too","held":"Not published.","name":"Held","description":"No.","platforms":{}},
 {"id":"absent","listing":"hanthor/absent","name":"Absent","description":"Three.","platforms":{}},
 {"id":"twice","listing":"hanthor/twice","name":"Twice","description":"Four.","platforms":{}},
 {"id":"arm","listing":"hanthor/arm-only","name":"Arm","description":"Five.","platforms":{}}
]}`

func useMoveCatalog(t *testing.T, doc string) {
	t.Helper()
	saved := moveCatalog
	moveCatalog = []byte(doc)
	t.Cleanup(func() { moveCatalog = saved })
}

// moveItems runs `moves` and returns its items.
func moveItems(t *testing.T) []map[string]any {
	t.Helper()
	code, evs := call(t, "moves")
	e := last(evs)
	if code != 0 || e["event"] != "moves" {
		t.Fatalf("%d %v", code, evs)
	}
	var items []map[string]any
	for _, m := range e["moves"].([]any) {
		items = append(items, m.(map[string]any))
	}
	return items
}

func jsonValue(t *testing.T, s string) any {
	t.Helper()
	var v any
	if err := json.Unmarshal([]byte(s), &v); err != nil {
		t.Fatal(err)
	}
	return v
}

func TestMoves(t *testing.T) {
	ca, _, d := fakeCustomRegistry(t)
	entry := func(id string) map[string]any {
		return bootablestest.Entry(listingOwner, id, listingImage, "latest", d, keyless(imagesigtest.Repo))
	}
	logo := "https://raw.githubusercontent.com/a/b/0123/logo.svg"
	joined := entry("joined")
	joined["name"], joined["variant"], joined["experimental"] = "Joined\u202e OS", "GNOME", true
	joined["logo"], joined["logoDark"], joined["color"] = logo, "https://example.org/logo.svg", "#8A2BE2"
	// An arm64-only listing with no signer and a failed check still joins.
	arm := entry("arm-only")
	arm["architectures"], arm["check"] = []string{"arm64"}, map[string]any{"ok": false}
	arm["escapeHatch"] = nil
	fakeBootables(t, ca, joined, entry("twice"), entry("twice"), arm, entry("joined-too"))
	useMoveCatalog(t, movesFixture)

	items := moveItems(t)
	var ids []string
	for _, m := range items {
		ids = append(ids, m["id"].(string))
	}
	if got := strings.Join(ids, " "); got != "joined unlisted absent twice arm" {
		t.Fatalf("held left out, catalog order kept: %s", got)
	}

	want := jsonValue(t, `{"id":"joined","listing":"hanthor/joined","noListing":"","name":"Joined","desktopName":"GNOME",
	  "distinguisher":"Fedora","base":"Fedora","description":"One.",
	  "platforms":{
	   "windows-x86_64":{"imageRef":"ghcr.io/a/w:stable","status":"green","evidence":{"ref":"https://example.org/w","date":"2026-08-22"}},
	   "macos-arm64":{"imageRef":"ghcr.io/a/m:stable","verified":false},
	   "linux":{"imageRef":"ghcr.io/a/l:stable","proven":[{"host":"bootc","ref":"https://example.org/l"}]}},
	  "listed":{"displayName":"Joined OS GNOME","logo":"`+logo+`","logoDark":"","color":"#8a2be2",
	   "signer":"`+imagesigtest.Repo+`","architectures":["amd64","arm64"],"preview":true}}`)
	if !reflect.DeepEqual(any(items[0]), want) {
		t.Errorf("joined entry:\n got %v\nwant %v", items[0], want)
	}

	if u := items[1]; u["noListing"] != "Not listed." || u["listing"] != "" || u["listed"] != nil {
		t.Errorf("no listing: %v", u)
	}
	for _, i := range []int{2, 3} { // absent from Bootables, or there twice
		if v, ok := items[i]["listed"]; !ok || v != nil {
			t.Errorf("%s: %v", items[i]["id"], items[i])
		}
	}
	l, _ := items[4]["listed"].(map[string]any)
	if l == nil || l["signer"] != "" || !reflect.DeepEqual(l["architectures"], []any{"arm64"}) || l["preview"] != false {
		t.Errorf("arm64 only: %v", items[4])
	}
}

// The catalog that is built into the helper: every entry that is not held.
func TestMovesEmbeddedCatalog(t *testing.T) {
	ca, _, _ := fakeCustomRegistry(t)
	fakeBootables(t, ca)
	var doc struct {
		Entries []struct{ ID, Held string }
	}
	if err := json.Unmarshal(moveCatalog, &doc); err != nil {
		t.Fatal(err)
	}
	var want []string
	for _, e := range doc.Entries {
		if e.Held == "" {
			want = append(want, e.ID)
		}
	}
	var got []string
	for _, m := range moveItems(t) {
		got = append(got, m["id"].(string))
	}
	if len(got) == 0 || !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func TestMovesBadSignature(t *testing.T) {
	ca, _, d := fakeCustomRegistry(t)
	site := fakeBootables(t, ca, bootablestest.Entry(listingOwner, listingID, listingImage, "latest", d, keyless(imagesigtest.Repo)))
	site.Catalog = append(site.Catalog, ' ')

	wantCode, listings := call(t, "listings")
	code, moves := call(t, "moves")
	e := last(moves)
	if code != protocol.ExitFailure || code != wantCode || e["kind"] != "signature" || !reflect.DeepEqual(e, last(listings)) || eventNamed(moves, "moves") != nil {
		t.Fatalf("moves %d %v, listings %d %v", code, moves, wantCode, listings)
	}
}
