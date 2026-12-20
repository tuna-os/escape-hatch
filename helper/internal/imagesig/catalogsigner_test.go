package imagesig

import (
	"encoding/json"
	"os"
	"regexp"
	"testing"
)

func TestCatalogSignerMatchesCatalogJSON(t *testing.T) {
	b, err := os.ReadFile("../../../catalog/catalog.json")
	if err != nil {
		t.Fatal(err)
	}
	var c struct {
		TrustedSigners []struct{ Identity, Issuer string } `json:"trustedSigners"`
	}
	if err := json.Unmarshal(b, &c); err != nil || len(c.TrustedSigners) == 0 {
		t.Fatalf("catalog.json: %v", err)
	}
	s := c.TrustedSigners[0]
	want := CatalogSigner.URL() + "/" + CatalogSigner.Workflow + "@" + CatalogSigner.Ref()
	if s.Identity != want || s.Issuer != Issuer {
		t.Fatalf("catalog signer %q (%s), CatalogSigner is %q (%s)", s.Identity, s.Issuer, want, Issuer)
	}
}

func TestWorkflowSignerMatchesOneWorkflow(t *testing.T) {
	re := regexp.MustCompile(CatalogSigner.IdentityRegexp())
	base := "https://github.com/tuna-os/tunaOS/.github/workflows/"
	if !re.MatchString(base + "reusable-build-image.yml@refs/heads/main") {
		t.Error("the catalog workflow is refused")
	}
	for _, id := range []string{
		base + "other.yml@refs/heads/main",
		base + "reusable-build-image.yml@refs/heads/dev",
		base + "reusable-build-image.yml@refs/heads/main2",
		"https://github.com/tuna-os/tunaOS/.github/workflows/xreusable-build-image.yml@refs/heads/main",
		"https://github.com/evil/tunaOS/.github/workflows/reusable-build-image.yml@refs/heads/main",
	} {
		if re.MatchString(id) {
			t.Errorf("%s is accepted", id)
		}
	}
}
