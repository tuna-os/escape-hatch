package bootables

import (
	"net/url"
	"regexp"
	"slices"
	"strings"
)

// LogoHost serves every logo: the catalog pins each one to a commit there.
const LogoHost = "raw.githubusercontent.com"

const maxLinkBytes = 300

var colorRE = regexp.MustCompile(`^#[0-9a-fA-F]{6}$`)

// Offer is a listing as a list shows it. Choosing one still goes through
// Find and the check of the image signature.
type Offer struct {
	Entry
	Summary string
	// VariantNote says who this version is for; may be "".
	VariantNote string
	// Desktop is an id such as "kde", and "none" for a server or base image.
	Desktop, DesktopName, Base          string
	FamilyID, FamilyName, FamilySummary string
	// Experimental: the project itself calls it a preview.
	Experimental bool
	// Recommended: Bootables suggests it as a first desktop.
	Recommended bool
	// Logo, LogoDark (for dark backgrounds) and Color (#rrggbb) are the
	// project's own, or "".
	Logo, LogoDark, Color string
}

// Offers returns every listing that Find accepts, project by
// project in the site's order, from a catalog that Verify accepted. The others
// are left out.
func Offers(catalog []byte) ([]Offer, error) {
	c, err := parseCatalog(catalog)
	if err != nil {
		return nil, err
	}
	seen := map[Listing]int{}
	for _, r := range c.Entries {
		seen[Listing{r.Owner, r.ID}]++
	}
	list := []Offer{}
	for i := range c.Entries {
		r := &c.Entries[i]
		l, err := ParseListing(r.Owner + "/" + r.ID)
		if err != nil || seen[l] > 1 {
			continue
		}
		// The apps build the Intel and AMD version: they pass no --platform.
		e, err := r.entry(l, "amd64")
		if err != nil {
			continue
		}
		o := Offer{
			Entry: *e, Summary: cleanLine(r.Summary), VariantNote: cleanLine(r.VariantNote),
			Desktop: cleanText(r.Desktop), DesktopName: cleanText(r.DesktopName), Base: cleanText(r.Base),
			FamilyID: cleanText(r.Family.ID), FamilyName: cleanText(r.Family.Name), FamilySummary: cleanLine(r.Family.Summary),
			Experimental: r.Experimental, Recommended: r.Recommended, Logo: safeLogo(r.Logo), LogoDark: safeLogo(r.LogoDark),
		}
		if colorRE.MatchString(r.Color) {
			o.Color = strings.ToLower(r.Color)
		}
		list = append(list, o)
	}
	order := map[string]int{}
	for i, f := range c.Families {
		order[f.ID] = i - len(c.Families)
	}
	slices.SortStableFunc(list, func(a, b Offer) int { return order[a.FamilyID] - order[b.FamilyID] })
	return list, nil
}

// safeLogo returns the link when it is one that an app may load, else "".
func safeLogo(link string) string {
	u, err := url.Parse(link)
	if err != nil || len(link) > maxLinkBytes || u.Scheme != "https" || u.Host != LogoHost || u.User != nil ||
		strings.ContainsAny(link, "?#") || !(strings.HasSuffix(u.Path, ".svg") || strings.HasSuffix(u.Path, ".png")) {
		return ""
	}
	return link
}
