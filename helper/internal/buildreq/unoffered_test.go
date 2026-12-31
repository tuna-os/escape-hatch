package buildreq

import (
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/catalog"
)

// An app must know each image that `build --bootables` refuses: FromForm does
// not treat it as custom. The catalog event has it as a target or in
// `unoffered`.
func TestTheCatalogEventNamesEveryImageTheCustomBuildRefuses(t *testing.T) {
	c, err := catalog.EmbeddedCatalog()
	if err != nil {
		t.Fatal(err)
	}
	ev := c.Model()
	named := map[[2]string]bool{}
	for _, tg := range ev.Targets {
		named[[2]string{tg.Image, tg.Platform}] = true
	}
	for _, u := range ev.Unoffered {
		if named[[2]string{u.Image, u.Platform}] {
			t.Errorf("%s (%s) is a target and unoffered", u.Image, u.Platform)
		}
	}
	for _, u := range ev.Unoffered {
		named[[2]string{u.Image, u.Platform}] = true
	}
	for _, e := range c.Snapshot.Targets {
		image, platform := e.Publication.Ref, e.Target.Platform
		if !catalog.SupportedPlatforms[platform] || image == "" {
			continue
		}
		if !FromForm(c, Form{Image: image, Platform: platform}).CustomImage && !named[[2]string{image, platform}] {
			t.Errorf("%s (%s) is refused and the event does not name it", image, platform)
		}
	}
}
