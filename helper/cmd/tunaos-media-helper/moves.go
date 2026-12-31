package main

import (
	"context"
	"encoding/json"

	movecatalog "github.com/tuna-os/media-writer/catalog"
	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// moveCatalog is catalog/catalog.json; tests replace it.
var moveCatalog = movecatalog.JSON

// moveEntry is what `moves` takes from an entry of the Move catalog. The
// test results stay as recorded, for each platform by itself.
type moveEntry struct {
	ID            string `json:"id"`
	Listing       string `json:"listing"`
	NoListing     string `json:"noListing"`
	Name          string `json:"name"`
	DesktopName   string `json:"desktopName"`
	Distinguisher string `json:"distinguisher"`
	Base          string `json:"base"`
	Description   string `json:"description"`
	Platforms     struct {
		Windows *struct {
			ImageRef string          `json:"imageRef"`
			Status   string          `json:"status"`
			Evidence json.RawMessage `json:"evidence,omitempty"`
		} `json:"windows-x86_64,omitempty"`
		MacOS *struct {
			ImageRef string          `json:"imageRef"`
			Verified bool            `json:"verified"`
			Evidence json.RawMessage `json:"evidence,omitempty"`
		} `json:"macos-arm64,omitempty"`
		Linux *struct {
			ImageRef string          `json:"imageRef"`
			Proven   json.RawMessage `json:"proven,omitempty"`
		} `json:"linux,omitempty"`
	} `json:"platforms"`
}

// listedFields is the `listed` object of an item of the `moves` event.
type listedFields struct {
	DisplayName   string   `json:"displayName"`
	Logo          string   `json:"logo"`
	LogoDark      string   `json:"logoDark"`
	Color         string   `json:"color"`
	Signer        string   `json:"signer"`
	Architectures []string `json:"architectures"`
	Preview       bool     `json:"preview"`
}

type moveItem struct {
	moveEntry
	Listed *listedFields `json:"listed"`
}

// listMoves emits the systems of the Move catalog, each joined with its
// listing in the signed Bootables catalog. Every app gets the same list.
func listMoves(ctx context.Context, em *protocol.Emitter) error {
	var doc struct {
		Entries []struct {
			moveEntry
			Held string `json:"held"`
		} `json:"entries"`
	}
	if err := json.Unmarshal(moveCatalog, &doc); err != nil {
		return err
	}
	raw, err := bootablesCatalog(ctx, "")
	if err != nil {
		return err
	}
	listings, err := bootables.Describe(raw)
	if err != nil {
		return unreadableCatalog(err, "")
	}
	items := make([]moveItem, 0, len(doc.Entries))
	for _, e := range doc.Entries {
		if e.Held != "" {
			continue
		}
		item := moveItem{moveEntry: e.moveEntry}
		if l, err := bootables.ParseListing(e.Listing); err == nil {
			if d, ok := listings[l]; ok {
				item.Listed = &listedFields{d.DisplayName, d.Logo, d.LogoDark, d.Color, d.Signer, d.Architectures, d.Experimental}
			}
		}
		items = append(items, item)
	}
	em.Emit(struct {
		Event string     `json:"event"`
		Moves []moveItem `json:"moves"`
	}{"moves", items})
	return nil
}
