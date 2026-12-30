package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
)

// imageNeedsMok reports whether the embedded catalog requires MOK enrollment.
func imageNeedsMok(ref string) bool {
	catalog, err := catalogForBrand(brandFS, brandID)
	if err != nil {
		return false
	}
	for _, img := range catalog {
		if img.ImageRef == ref {
			return img.MokEnroll != ""
		}
	}
	return false
}

// GetImages resolves enterprise overrides, offline bundles, branding, the
// active release-channel gate and the AllowedImages policy into the catalog
// exposed through Wails.
func (a *App) GetImages() ([]Image, error) {
	return imagesAt(wootcDir())
}

// experimentalImages is what "Show untested systems" (#313) adds on a channel
// that offers only tested images.
func (a *App) experimentalImages() ([]Image, error) {
	return experimentalImagesAt(wootcDir())
}

// experimentalImagesAt lists the brand's own catalog entries that have not
// passed an install test yet. A trusted images.json override, an
// organization's image list or an image bundled with the installer offers
// none, and neither does a channel that already offers them.
func experimentalImagesAt(root string) ([]Image, error) {
	if _, ok := overrideImagesAt(root); ok {
		return nil, nil
	}
	m, err := managedPolicyReader()
	if err != nil {
		return nil, err
	}
	if m.restrictsImages() {
		return nil, nil
	}
	if b := readBundleInfoAt(filepath.Join(root, "bundle")); b != nil && b.Source != "predownload" {
		return nil, nil
	}
	policy := supportPolicyAt(root)
	if policy.ExperimentalImages {
		return nil, nil
	}
	policy.ExperimentalImages = true
	all, err := resolveImageCatalogue(brandFS, brandID, effectiveBrandingAt(root), policy, nil)
	if err != nil {
		return nil, err
	}
	var untested []Image
	for _, img := range all {
		if img.Status != "green" {
			untested = append(untested, img)
		}
	}
	return untested, nil
}

func imagesAt(root string) ([]Image, error) {
	images, err := channelImagesAt(root)
	if err != nil {
		return nil, err
	}
	m, err := managedPolicyReader()
	if err != nil {
		return nil, err
	}
	return m.filterImages(images), nil
}

func channelImagesAt(root string) ([]Image, error) {
	if override, ok := overrideImagesAt(root); ok {
		return override, nil
	}
	return resolveImageCatalogue(brandFS, brandID, effectiveBrandingAt(root), supportPolicyAt(root), readBundleInfoAt(filepath.Join(root, "bundle")))
}

// overrideImagesAt is the enterprise images.json override, when present.
func overrideImagesAt(root string) ([]Image, bool) {
	data, err := os.ReadFile(filepath.Join(root, "images.json"))
	if err != nil {
		return nil, false
	}
	var override []Image
	if json.Unmarshal(data, &override) != nil || len(override) == 0 {
		return nil, false
	}
	return override, true
}

// Resolve the existing catalogue with explicit metadata observations. Both
// legacy and native callers use this policy; callers own trusted reads.
func resolveImageCatalogue(assets fs.FS, id string, brand Branding, policy SupportPolicy, bundle *BundleInfo) ([]Image, error) {
	catalog, err := catalogForBrand(assets, id)
	if err != nil {
		return nil, err
	}

	if b := bundle; b != nil && b.Source != "predownload" {
		for _, img := range catalog {
			if img.ImageRef == b.Image {
				return []Image{img}, nil
			}
		}
		return []Image{{
			ID: "bundled", Name: "Included with this installer", Emoji: "📦",
			ImageRef: b.Image, Status: "green",
			Description: "Included with this installer — no download needed.",
			Bootloader:  "auto",
		}}, nil
	}

	if ids := brand.Catalog; len(ids) > 0 {
		catalog = brandCatalogImages(catalog, ids)
		if len(catalog) == 0 {
			return nil, fmt.Errorf("brand catalog contains no known images")
		}
	}
	if policy.ExperimentalImages {
		return catalog, nil
	}
	green := catalog[:0]
	for _, img := range catalog {
		if img.Status == "green" {
			green = append(green, img)
		}
	}
	return green, nil
}

// A distro may embed its catalog beside its brand without editing the shared
// upstream catalog. A malformed override must not fall back to another distro.
func catalogForBrand(assets fs.FS, id string) ([]Image, error) {
	data, err := fs.ReadFile(assets, "branding/"+id+"/images.json")
	if errors.Is(err, fs.ErrNotExist) {
		// Callers filter in place; never expose the cached canonical slice.
		return append([]Image(nil), embeddedCatalog...), embeddedCatalogErr
	} else if err != nil {
		return nil, err
	}
	var catalog []Image
	if err := json.Unmarshal(data, &catalog); err != nil {
		return nil, fmt.Errorf("parse brand catalog: %w", err)
	}
	if len(catalog) == 0 {
		return nil, fmt.Errorf("brand catalog is empty")
	}
	return catalog, nil
}

// brandCatalogImages preserves the configured brand order and skips stale IDs.
func brandCatalogImages(catalog []Image, ids []string) []Image {
	if len(ids) == 0 {
		return nil
	}
	byID := make(map[string]Image, len(catalog))
	for _, img := range catalog {
		byID[img.ID] = img
	}
	picked := make([]Image, 0, len(ids))
	for _, id := range ids {
		if img, ok := byID[id]; ok {
			picked = append(picked, img)
		}
	}
	return picked
}
