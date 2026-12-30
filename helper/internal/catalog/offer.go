package catalog

import (
	"strings"
	"time"
)

// Offer is an entry's `offer.app`: tunaOS computes it from the test results
// (scripts/lib/catalog_offer.py there). It judges the system, not the
// installer that this app writes; judge adds that part.
type Offer struct {
	State       string     `json:"state"`
	Reason      string     `json:"reason"`
	Evidence    *Result    `json:"evidence"`
	Related     *Related   `json:"related"`
	ImageDigest string     `json:"imageDigest"`
	Installer   *Installed `json:"installer"`
}

// Installed is what the target's live overlay says of itself.
type Installed struct {
	BaseDigest string `json:"baseDigest"`
}

// Result is one test result. Test is "image-installer" (the nightly run with
// an installer medium) or "browser-receipt".
type Result struct {
	Test         string `json:"test"`
	Result       string `json:"result"`
	Date         string `json:"date"`
	Run          string `json:"run"`
	TestedDigest string `json:"testedDigest"`
}

// Related is a result of another target, which this one does not inherit.
type Related struct {
	TargetKey string `json:"targetKey"`
	Result
}

// Offer states, of which untested is also a Target.Tested value. An entry without `offer` comes from a snapshot made before
// tunaOS computed one: it is offered as before, and nothing is claimed.
const (
	offered  = "offered"
	untested = "untested"
	withheld = "withheld"

	passed = "passed" // Target.Tested
)

// offerOf returns the entry's offer; ok is false when the snapshot has none.
// A state this helper does not know is never read as a pass.
func offerOf(e *Entry) (o Offer, ok bool) {
	if e.Offer == nil || e.Offer.App == nil {
		return Offer{}, false
	}
	o = *e.Offer.App
	if o.State != offered && o.State != withheld {
		o.State = untested
	}
	return o, true
}

// ownReceipt reports the date of the entry's browser receipt when it proves
// the installer that this app builds: from the same pinned inputs, for this
// target. A receipt always comes from a run on linux/amd64 without an NVIDIA
// driver, so an inherited one, or one on another platform, proves neither.
func ownReceipt(e *Entry) (date string, ok bool) {
	if _, inherits := e.Qualification["inheritedFrom"]; inherits || e.Target.Platform != "linux/amd64" || Qualification(e).Status != "qualified" {
		return "", false
	}
	date, _ = e.Qualification["qualifiedAt"].(string)
	date, _, _ = strings.Cut(date, "T")
	return date, true
}

// judge returns Target.Tested and Target.TestNote for an entry that is not
// withheld. A result counts only for the installer that was tested. The
// nightly run uses a prepared installer image, so its pass counts only when
// the app writes such an image. Its receipt covers only an installer that the
// app builds.
func (o Offer) judge(e *Entry, prepared bool) (tested, note string) {
	if o.State != offered {
		return untested, o.Note(e.Target.Platform)
	}
	if prepared {
		if o.Evidence != nil && o.Evidence.Test == "image-installer" {
			return passed, o.Note(e.Target.Platform)
		}
	} else if date, ok := ownReceipt(e); ok {
		return passed, "An installer made from the same files passed its installation test on " + day(date) + "."
	}
	note = "No test has used the installer that this app writes."
	if o.Evidence != nil {
		note += " The system passed with another installer on " + day(o.Evidence.Date) + "."
	}
	return untested, note
}

// day writes an ISO date the way a person reads it: 21 December 2026.
func day(iso string) string {
	t, err := time.Parse("2006-01-02", iso)
	if err != nil {
		return iso
	}
	return t.Format("2 January 2006")
}

// platformWords says which computers a platform is for.
func platformWords(platform string) string {
	switch platform {
	case "linux/arm64":
		return "ARM computers"
	case "linux/amd64/v2":
		return "older 64-bit PCs (x86-64-v2)"
	}
	return "64-bit Intel and AMD PCs"
}

// Note is the sentence the apps show for the state: which nightly test passed,
// or why there is no pass.
func (o Offer) Note(platform string) string {
	switch o.State {
	case offered:
		if o.Evidence == nil {
			return ""
		}
		note := "This system passed its installation test on " + day(o.Evidence.Date) + "."
		installs := o.ImageDigest
		if o.Installer != nil && o.Installer.BaseDigest != "" {
			installs = o.Installer.BaseDigest
		}
		if o.Evidence.TestedDigest != installs {
			note += " The test ran on another build of it."
		}
		return note
	case withheld:
		if o.Reason == "installer-predates-tpm-fix" {
			return "Its installer is out of date: it cannot set up automatic disk unlock with the TPM."
		}
		if o.Evidence != nil {
			return "It failed its installation test on " + day(o.Evidence.Date) + "."
		}
		return "It failed its installation test."
	}
	var note string
	switch o.Reason {
	case "platform-not-tested":
		note = "No test has installed this system on " + platformWords(platform) + "."
	case "nvidia-not-tested":
		note = "No test has installed this system with the NVIDIA driver."
	case "result-too-old":
		note = "Its last installation test is too old to count."
		if o.Evidence != nil {
			note = "Its last installation test passed on " + day(o.Evidence.Date) + ", on an older build."
		}
	case "installer-undetermined":
		note = "The last check could not read which installer this system uses."
	default:
		note = "No test has installed this system."
	}
	if r := o.Related; r != nil {
		about := "The same system without the driver"
		if parts := strings.SplitN(r.TargetKey, ":", 3); len(parts) == 3 && parts[2] != platform {
			about = "The version for " + platformWords(parts[2])
		}
		if r.Result.Result == "pass" {
			note += " " + about + " passed on " + day(r.Date) + "."
		} else {
			note += " " + about + " failed on " + day(r.Date) + "."
		}
	}
	return note
}

// variant names what sets a target apart from the standard image for a
// 64-bit PC: "NVIDIA, ARM64". Empty for that image.
func (c *Catalog) variant(edition, hardware, platform string) string {
	var parts []string
	add := func(facet, id, standard string) {
		if id == "" || id == standard {
			return
		}
		_, labels := c.facet(facet)
		if l := labels[id].Label; l != "" {
			id = l
		}
		for _, p := range parts {
			if p == id {
				return // "Apple Silicon" is an edition and a computer type
			}
		}
		parts = append(parts, id)
	}
	add("edition", edition, "standard")
	add("hardware", hardware, "generic")
	add("platform", platform, "linux/amd64")
	return strings.Join(parts, ", ")
}
