package main

import (
	"context"
	"errors"
	"fmt"
	"io"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/installer"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// systemFields are what a GUI shows about a system that is not a bootc
// image: the `system` event and the items of the `systems` event.
func systemFields(s bootables.System) map[string]any {
	return map[string]any{
		"id": s.ID, "name": s.Name, "summary": s.Summary, "desktop": s.Desktop, "base": s.Base,
		"experimental": s.Experimental, "note": s.Note, "from": s.From, "file": s.File, "bytes": s.Bytes,
		"logo": s.Logo, "logoDark": s.LogoDark,
	}
}

// listSystems emits the systems of the signed Bootables catalog whose own
// installer the app can write.
func listSystems(ctx context.Context, em *protocol.Emitter) error {
	raw, err := bootablesCatalog(ctx, "")
	if err != nil {
		return err
	}
	list, err := bootables.Systems(raw)
	if err != nil {
		return unreadableCatalog(err, "")
	}
	items := make([]map[string]any, 0, len(list))
	for _, s := range list {
		items = append(items, systemFields(s))
	}
	em.Emit(map[string]any{"event": "systems", "systems": items})
	return nil
}

// listListings emits the listings of the signed Bootables catalog that
// `build --bootables` takes: without allPlatforms, those with an amd64 build.
func listListings(ctx context.Context, em *protocol.Emitter, allPlatforms bool) error {
	raw, err := bootablesCatalog(ctx, "")
	if err != nil {
		return err
	}
	list, err := bootables.Offers(raw, allPlatforms)
	if err != nil {
		return unreadableCatalog(err, "")
	}
	items := make([]map[string]any, 0, len(list))
	for _, o := range list {
		items = append(items, map[string]any{
			"listing": o.Listing.String(), "name": o.Name, "variant": o.Variant, "displayName": o.DisplayName(),
			"summary": o.Summary, "variantNote": o.VariantNote,
			"desktop": o.Desktop, "desktopName": o.DesktopName, "base": o.Base,
			"family": o.FamilyID, "familyName": o.FamilyName, "familySummary": o.FamilySummary,
			"experimental": o.Experimental, "recommended": o.Recommended,
			"logo": o.Logo, "logoDark": o.LogoDark, "color": o.Color,
			"architectures": o.Architectures,
		})
	}
	em.Emit(map[string]any{"event": "listings", "listings": items})
	return nil
}

// installerHTTP downloads installers; tests replace it.
var installerHTTP = installer.NewClient

// fetchSystem emits the `system` event and, with out, downloads the
// project's own installer and compares it with the project's checksum.
func fetchSystem(ctx context.Context, em *protocol.Emitter, stderr io.Writer, spec, out string) error {
	id, err := bootables.ParseSystemID(spec)
	if err != nil {
		return protocol.Wrap(protocol.KindUsage, err, "Name the system as in its address on the Bootables site.")
	}
	raw, err := bootablesCatalog(ctx, id)
	if err != nil {
		return err
	}
	s, err := bootables.FindSystem(raw, id)
	var re *bootables.RefusedError
	switch {
	case errors.As(err, &re):
		return refusedListing(err, re)
	case err != nil:
		return unreadableCatalog(err, id)
	}
	ev := systemFields(*s)
	ev["event"] = "system"
	em.Emit(ev)
	if out == "" {
		return nil
	}
	fmt.Fprintf(stderr, "%s: installer %s from %s\n", s.ID, s.File, s.From)
	em.Info("%s does not come from TunaOS. Its installer comes from %s.", s.Name, s.From)
	res, err := installer.Fetch(ctx, installer.Options{
		Name: s.Name, File: s.File, URLs: s.URLs, SHA256: s.SHA256, SHA256URL: s.SHA256URL, Out: out,
		UserAgent: "tunaos-media-helper/" + version + " (+https://github.com/tuna-os/escape-hatch)",
		HTTP:      installerHTTP(), Emitter: em,
	})
	if err != nil {
		return err
	}
	em.Emit(struct {
		Event string `json:"event"`
		installer.Result
	}{"done", res})
	return nil
}
