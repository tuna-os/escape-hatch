package bootables

import "strings"

// Listed is how Bootables describes a listing, for display only. A build
// still goes through Find and the check of the image signature.
type Listed struct {
	DisplayName string
	// Logo, LogoDark and Color are as in Offer.
	Logo, LogoDark, Color string
	// Signer is who the catalog says signed the image, or "".
	Signer        string
	Architectures []string
	// Experimental: the project itself calls it a preview.
	Experimental bool
}

// Describe returns every listing of a catalog that Verify accepted, also one
// that Offers leaves out. A listing that the catalog has twice is not in it.
func Describe(catalog []byte) (map[Listing]Listed, error) {
	c, err := parseCatalog(catalog)
	if err != nil {
		return nil, err
	}
	seen := map[Listing]int{}
	for _, r := range c.Entries {
		seen[Listing{r.Owner, r.ID}]++
	}
	list := map[Listing]Listed{}
	for _, r := range c.Entries {
		l := Listing{r.Owner, r.ID}
		if seen[l] > 1 {
			continue
		}
		name := cleanText(r.Name)
		if name == "" {
			name = cleanText(r.ID)
		}
		d := Listed{
			DisplayName:   (&Entry{Name: name, Variant: cleanText(r.Variant)}).DisplayName(),
			Logo:          safeLogo(r.Logo),
			LogoDark:      safeLogo(r.LogoDark),
			Architectures: []string{},
			Experimental:  r.Experimental,
		}
		if colorRE.MatchString(r.Color) {
			d.Color = strings.ToLower(r.Color)
		}
		for _, a := range r.Architectures {
			d.Architectures = append(d.Architectures, cleanText(a))
		}
		if r.EscapeHatch != nil && r.EscapeHatch.Signer != nil {
			if s, err := parseSigner(r.EscapeHatch.Signer); err == nil {
				d.Signer = s.Spec()
			}
		}
		list[l] = d
	}
	return list, nil
}
