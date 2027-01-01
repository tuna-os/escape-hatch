// Command tunaos-media-helper is the Escape Hatch's backend: the
// macOS, Windows and Linux GUIs spawn it and read JSON Lines events. See
// helper/PROTOCOL.md for the contract.
package main

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"runtime/debug"
	"slices"
	"strings"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/buildreq"
	"github.com/tuna-os/media-writer/helper/internal/catalog"
	"github.com/tuna-os/media-writer/helper/internal/drives"
	"github.com/tuna-os/media-writer/helper/internal/engine"
	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
	"github.com/tuna-os/media-writer/helper/internal/registry"
	"github.com/tuna-os/media-writer/helper/internal/writer"
)

// version is the helper's semver; release builds set it with
// -ldflags "-X main.version=1.2.3".
var version = "0.1.0"

const tackleboxModule = "github.com/tuna-os/tacklebox"

const usage = `usage: tunaos-media-helper <command> [flags]

commands:
  version
  catalog [--base-url URL]
  check-image (--image REF [SIGNER] | --bootables OWNER/ID) [--platform linux/amd64|linux/arm64]
  build (--target ID | --request FILE | --image REF [SIGNER] | --bootables OWNER/ID) --out PATH [--platform linux/amd64|linux/arm64] [--workdir DIR] [--flatpaks default|none|id,id] [--base-url URL] [--clean]
  medium --cell REF --out PATH [--resume] [--layout-name NAME]
  listings [--all-platforms]
  moves
  systems
  system --id ID [--out PATH]
  drives [--exclude PATH]
  write --iso PATH --device ID [--fd N] [--no-verify]

SIGNER is --signed-by OWNER/REPO[@BRANCH]
       or --signed-by-key OWNER/REPO@BRANCH:PATH --key-sha256 HEX
       (default for ghcr.io/OWNER/REPO: --signed-by OWNER/REPO)

every command: [--events PATH] [--cancel-file PATH]
`

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

// engineVersion is the tacklebox module version linked into this binary,
// which is the version the shipped engine is built from (same go.mod pin).
func engineVersion() string {
	if bi, ok := debug.ReadBuildInfo(); ok {
		for _, d := range bi.Deps {
			if d.Path == tackleboxModule {
				if d.Replace != nil {
					return d.Replace.Version
				}
				return d.Version
			}
		}
	}
	return "unknown"
}

func run(args []string, stdout, stderr io.Writer) int {
	usageErr := func(format string, a ...any) int {
		fmt.Fprint(stderr, usage)
		protocol.NewEmitter(stdout).Error(protocol.Errorf(protocol.KindUsage, format, a...))
		return protocol.ExitUsage
	}
	if len(args) == 0 {
		return usageErr("No command given.")
	}
	name := args[0]
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.SetOutput(stderr)
	events := fs.String("events", "", "append events to this file instead of stdout")
	cancelFile := fs.String("cancel-file", "", "cancel when this file appears (polled every second)")

	var cmd func(ctx context.Context, em *protocol.Emitter) error
	switch name {
	case "version":
		cmd = func(_ context.Context, em *protocol.Emitter) error {
			em.Emit(struct {
				Event    string `json:"event"`
				Helper   string `json:"helper"`
				Engine   string `json:"engine"`
				Protocol int    `json:"protocol"`
			}{"version", version, engineVersion(), protocol.Version})
			return nil
		}
	case "catalog":
		baseURL := fs.String("base-url", catalog.DefaultBaseURL, "where catalog-snapshot.json, builder-config.json and guided-catalog.json are served")
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			c, err := catalog.Load(ctx, *baseURL, em.Warn)
			if err != nil {
				return protocol.Wrap(protocol.KindNetwork, err, "Could not load the list of images.")
			}
			em.Emit(c.Model())
			return nil
		}
	case "build":
		target := fs.String("target", "", "catalog target ID, e.g. yellowfin:gnome:linux/amd64")
		request := fs.String("request", "", "build-request.json exported from iso.tunaos.org")
		image, sf := signerFlags(fs)
		listing := bootablesFlag(fs)
		platform := platformFlag(fs)
		out := fs.String("out", "", "where to save the ISO")
		workdir := fs.String("workdir", "", "parent directory for temporary files (default: the user cache directory)")
		flatpaks := fs.String("flatpaks", "default", "default | none | comma-separated Flatpak IDs")
		baseURL := fs.String("base-url", catalog.DefaultBaseURL, "catalog location")
		clean := fs.Bool("clean", false, "delete files kept from an earlier failed try before building")
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			sources := 0
			for _, v := range []string{*target, *request, *image, *listing} {
				if v != "" {
					sources++
				}
			}
			if sources != 1 || *out == "" {
				return protocol.Errorf(protocol.KindUsage, "build needs exactly one of --target, --request, --image or --bootables, and --out.")
			}
			if *image == "" && sf.given() {
				return protocol.Errorf(protocol.KindUsage, "--signed-by, --signed-by-key and --key-sha256 go only with --image.")
			}
			if *platform != "" && *image == "" && *listing == "" {
				return protocol.Errorf(protocol.KindUsage, "--platform goes only with --image or --bootables.")
			}
			if err := checkPlatform(*platform); err != nil {
				return err
			}
			if *listing != "" {
				entry, err := resolveBootables(ctx, em, *listing, *platform)
				if err != nil {
					return err
				}
				own, err := catalogTarget(ctx, em, entry.Image, entry.DisplayName(), *platform, *baseURL)
				if err != nil {
					return err
				}
				if own != "" {
					return build(ctx, em, stderr, own, "", *out, *workdir, *flatpaks, *baseURL, *clean)
				}
				return buildCustom(ctx, em, stderr, entry.Image, entry.DisplayName(), entry.Desktop, entry.Digest, *platform, entry.Signer, *out, *workdir, *flatpaks, *baseURL, *clean)
			}
			if *image == "" {
				return build(ctx, em, stderr, *target, *request, *out, *workdir, *flatpaks, *baseURL, *clean)
			}
			signer, err := sf.parse(*image)
			if err != nil {
				return err
			}
			return buildCustom(ctx, em, stderr, *image, "", "", "", *platform, signer, *out, *workdir, *flatpaks, *baseURL, *clean)
		}
	case "check-image":
		image, sf := signerFlags(fs)
		listing := bootablesFlag(fs)
		platform := platformFlag(fs)
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			if err := checkPlatform(*platform); err != nil {
				return err
			}
			if *listing != "" {
				if *image != "" || sf.given() {
					return protocol.Errorf(protocol.KindUsage, "--bootables goes alone: the catalog names the image and its signer.")
				}
				entry, err := resolveBootables(ctx, em, *listing, *platform)
				if err != nil {
					return err
				}
				res, err := checkImage(ctx, stderr, entry.Image, entry.Digest, *platform, entry.Signer)
				if err != nil {
					return err
				}
				em.Emit(signatureEvent(res, *platform))
				return nil
			}
			if *image == "" {
				return protocol.Errorf(protocol.KindUsage, "check-image needs --image or --bootables.")
			}
			signer, err := sf.parse(*image)
			if err != nil {
				return err
			}
			res, err := checkImage(ctx, stderr, *image, "", *platform, signer)
			if err != nil {
				return err
			}
			em.Emit(signatureEvent(res, *platform))
			return nil
		}
	case "medium":
		cell := fs.String("cell", "", "installer cell: registry ref or OCI layout directory")
		out := fs.String("out", "", "where to stage the fetched image")
		resume := fs.Bool("resume", false, "keep the staged file and skip chunks that already match")
		layoutName := fs.String("layout-name", "", "ref name for layouts with several manifests")
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			if *cell == "" || *out == "" {
				return protocol.Errorf(protocol.KindUsage, "medium needs --cell and --out.")
			}
			return medium(ctx, em, stderr, *cell, *out, *resume, *layoutName)
		}
	case "listings":
		all := fs.Bool("all-platforms", false, "also list the listings with only an arm64 build")
		cmd = func(ctx context.Context, em *protocol.Emitter) error { return listListings(ctx, em, *all) }
	case "moves":
		cmd = listMoves
	case "systems":
		cmd = listSystems
	case "system":
		id := fs.String("id", "", "a system of the Bootables catalog that is not a bootc image, e.g. vanilla-os")
		out := fs.String("out", "", "where to save its installer (default: only say what the catalog offers)")
		cmd = func(ctx context.Context, em *protocol.Emitter) error { return fetchSystem(ctx, em, stderr, *id, *out) }
	case "drives":
		exclude := fs.String("exclude", "", "never list the disk holding this path (the ISO)")
		cmd = func(_ context.Context, em *protocol.Emitter) error {
			list, err := drives.List(*exclude)
			if err != nil {
				return err
			}
			em.Emit(drives.Event{Event: "drives", Drives: list})
			return nil
		}
	case "write":
		iso := fs.String("iso", "", "ISO file to write")
		device := fs.String("device", "", "drive id from `drives`")
		fd := fs.Int("fd", -1, "inherited writable+readable descriptor for the device (Linux)")
		noVerify := fs.Bool("no-verify", false, "skip the read-back check")
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			if *iso == "" || *device == "" {
				return protocol.Errorf(protocol.KindUsage, "write needs --iso and --device.")
			}
			d, err := drives.Resolve(*device, *fd >= 0)
			if err != nil {
				return err
			}
			fmt.Fprintf(stderr, "writing %s to %s (%s, %d bytes)\n", *iso, d.Path, d.Name, d.SizeBytes)
			res, err := writer.Run(ctx, writer.Options{ISO: *iso, Device: d, FD: *fd, Verify: !*noVerify, Emitter: em})
			if err != nil {
				return err
			}
			em.Emit(res)
			return nil
		}
	case "-h", "--help", "help":
		fmt.Fprint(stdout, usage)
		return protocol.ExitOK
	default:
		return usageErr("Unknown command %q.", name)
	}

	if err := fs.Parse(args[1:]); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return protocol.ExitOK
		}
		return usageErr("%v", err)
	}
	if fs.NArg() != 0 {
		return usageErr("Unexpected argument %q.", fs.Arg(0))
	}
	em, err := protocol.OpenEmitter(*events, stdout)
	if err != nil {
		fmt.Fprintln(stderr, "error:", err)
		protocol.NewEmitter(stdout).Error(protocol.Wrap(protocol.KindPermission, err, "Could not open the events file."))
		return protocol.ExitFailure
	}
	defer em.Close()
	ctx, stop := protocol.CancelContext(context.Background(), *cancelFile)
	defer stop()
	err = cmd(ctx, em)
	if err != nil && ctx.Err() != nil { // cancellation explains whatever else failed
		err = protocol.Cancelled
	}
	if err != nil {
		fmt.Fprintln(stderr, "error:", err)
		em.Error(err)
	}
	return protocol.ExitCode(err)
}

func build(ctx context.Context, em *protocol.Emitter, stderr io.Writer, target, request, out, workdir, flatpaks, baseURL string, clean bool) error {
	enginePath, err := engine.Locate()
	if err != nil {
		return err
	}
	var doc []byte
	var compressed int64
	if target != "" {
		c, err := catalog.Load(ctx, baseURL, em.Warn)
		if err != nil {
			return protocol.Wrap(protocol.KindNetwork, err, "Could not load the list of images.")
		}
		if note, held := c.WithheldNote(target); held {
			return protocol.Errorf(protocol.KindUsage, "%s is not offered. %s", target, note)
		}
		t, ok := c.Lookup(target)
		if !ok {
			return protocol.Errorf(protocol.KindUsage, "%s is not an available image.", target)
		}
		ids, err := buildreq.FlatpakChoice(c, t.Desktop, flatpaks)
		if err != nil {
			return protocol.Wrap(protocol.KindUsage, err, "The app list is not valid.")
		}
		req, _, err := buildreq.FromTarget(c, target, ids)
		if err != nil {
			return protocol.Wrap(protocol.KindUsage, err, "This image cannot be built.")
		}
		// A target with a pinned installer image stages the prepared
		// image instead of building one; targets without a pin keep the
		// old builder.
		if req.Cell != "" {
			return medium(ctx, em, stderr, req.Cell, out, true, "")
		}
		if doc, err = json.Marshal(req); err != nil {
			return err
		}
		compressed = t.CompressedSize
	} else {
		raw, r, err := buildreq.LoadFile(request)
		if err != nil {
			return protocol.Wrap(protocol.KindUsage, err, "The build request file could not be read.")
		}
		if r.CustomImage && r.Cell == "" {
			return protocol.Errorf(protocol.KindUsage, "A build request file cannot name who signed a custom image. Use build --image REF with --signed-by or --signed-by-key instead.")
		}
		doc = raw
		if flatpaks != "default" {
			ids, err := buildreq.FlatpakChoice(nil, "", flatpaks)
			if err != nil {
				return protocol.Wrap(protocol.KindUsage, err, "The app list is not valid.")
			}
			if doc, err = buildreq.SetFlatpaks(doc, ids); err != nil {
				return err
			}
		}
		// Size the disk check from the catalog when it knows this image.
		if c, err := catalog.Load(ctx, baseURL, func(string, ...any) {}); err == nil && r.Target != nil {
			key := r.Target.Variant + ":" + r.Target.Flavor + ":" + r.Target.Platform
			if e, ok := c.Entry(key); ok && strings.TrimPrefix(e.Publication.Ref, "ghcr.io/") == strings.TrimPrefix(r.Image, "ghcr.io/") {
				compressed = e.Facts.CompressedSize
			}
		}
		// A request that names a cell stages a prepared image instead of
		// building one; requests without a cell keep the old builder.
		if r.Cell != "" {
			return medium(ctx, em, stderr, r.Cell, out, true, "")
		}
	}
	return buildCatalog(ctx, em, stderr, doc, engine.Options{
		Engine: enginePath, Out: out, WorkParent: workdir, Clean: clean,
		CompressedSize: compressed, Emitter: em, Stderr: stderr,
	})
}

// buildCatalog builds a request whose live image comes from the catalog: it
// checks that image's signature and its live overlay, then runs the engine.
func buildCatalog(ctx context.Context, em *protocol.Emitter, stderr io.Writer, doc []byte, o engine.Options) error {
	native, err := checkCatalogInputs(ctx, em, stderr, doc)
	if err != nil {
		return err
	}
	return runEngine(ctx, em, stderr, native, o)
}

// checkCatalogInputs returns the request with its catalog image and live
// overlay checked and pinned.
func checkCatalogInputs(ctx context.Context, em *protocol.Emitter, stderr io.Writer, doc []byte) ([]byte, error) {
	native, err := buildreq.Native(doc)
	if err != nil {
		return nil, err
	}
	// The system image must be signed by the catalog signer before anything
	// is downloaded or built (tuna-os/escape-hatch#342).
	image, platform, index := requestDigests(native)
	checked, err := verifyCatalogImage(ctx, stderr, image, platform, index)
	if err != nil {
		return nil, err
	}
	if platform == "" {
		if native, err = pinPlatform(native, checked); err != nil {
			return nil, err
		}
	}
	// Check the live overlay against the base before anything is downloaded.
	var reg struct {
		Registry string `json:"registry"`
	}
	_ = json.Unmarshal(native, &reg)
	pinned, pin, err := pinOverlay(ctx, reg.Registry, native)
	if err != nil {
		return nil, err
	}
	if pin.From != "" {
		fmt.Fprintf(stderr, "live overlay %s was built on %s, not %s: building that base\n", pin.Overlay, pin.Base, pin.From)
		em.Info("The newest live session files fit another copy of this image (%s). The app builds that copy.", pin.Base)
	}
	if native, err = buildreq.Native(pinned); err != nil {
		return nil, err
	}
	// The overlay check may have moved the base: check the one that is built.
	if _, final, fidx := requestDigests(native); final != "" && final != checked {
		if _, err := verifyCatalogImage(ctx, stderr, image, final, fidx); err != nil {
			return nil, err
		}
	}
	return native, nil
}

// runEngine builds a checked request and reports the result.
func runEngine(ctx context.Context, em *protocol.Emitter, stderr io.Writer, native []byte, o engine.Options) error {
	fmt.Fprintf(stderr, "engine %s (tacklebox %s)\nrequest:\n%s\n", o.Engine, engineVersion(), native)
	o.Request = native
	res, err := engine.Build(ctx, o)
	if err != nil {
		return err
	}
	em.Emit(struct {
		Event string `json:"event"`
		engine.Result
	}{"done", res})
	return nil
}

// pinPlatform pins the checked platform digest of a request that had none,
// when it has a resolvedInputs object to hold it.
func pinPlatform(doc []byte, digest string) ([]byte, error) {
	var m map[string]any
	if err := json.Unmarshal(doc, &m); err != nil {
		return nil, err
	}
	if ri, ok := m["resolvedInputs"].(map[string]any); ok {
		ri["platformManifestDigest"] = digest
		return json.MarshalIndent(m, "", "  ")
	}
	return doc, nil
}

// pinOverlay is the live-overlay preflight; tests replace it so they never
// reach a registry.
var pinOverlay = func(ctx context.Context, registryURL string, doc []byte) ([]byte, buildreq.OverlayPin, error) {
	if registryURL == "" {
		registryURL = buildreq.DirectRegistry
	}
	return buildreq.PinLiveOverlay(ctx, registry.New(registryURL), doc)
}

// medium fetches a prepared installer cell with the write-medium engine,
// verifies it (every chunk, the whole stream, the read-back) and stages it
// as a file the `write` subcommand turns into a bootable stick.
func medium(ctx context.Context, em *protocol.Emitter, stderr io.Writer, cell, out string, resume bool, layoutName string) error {
	enginePath, err := engine.LocateWriteMedium()
	if err != nil {
		return err
	}
	fmt.Fprintf(stderr, "engine %s\ncell: %s\n", enginePath, cell)
	res, err := engine.FetchMedium(ctx, engine.MediumOptions{
		Engine: enginePath, Cell: cell, Out: out,
		Resume: resume, LayoutName: layoutName, Emitter: em, Stderr: stderr,
	})
	if err != nil {
		return err
	}
	em.Emit(struct {
		Event string `json:"event"`
		engine.MediumResult
	}{"done", res})
	return nil
}

// signerFlagSet holds the flags that name who must have signed --image.
type signerFlagSet struct {
	signedBy, signedByKey, keySHA256 *string
}

func signerFlags(fs *flag.FlagSet) (*string, signerFlagSet) {
	image := fs.String("image", "", "custom image on "+imagesig.HostList()+", e.g. ghcr.io/owner/name:latest")
	return image, signerFlagSet{
		signedBy:    fs.String("signed-by", "", "GitHub repository (owner/name, or owner/name@branch) whose workflow on that branch (main by default) must have signed --image without a key (default: the repository with the name of a ghcr.io/owner/name image)"),
		signedByKey: fs.String("signed-by-key", "", "owner/name@branch:path of the cosign public key in a GitHub repository that must have signed --image"),
		keySHA256:   fs.String("key-sha256", "", "SHA-256 (hex) that the key file of --signed-by-key must have"),
	}
}

func (f signerFlagSet) given() bool {
	return *f.signedBy != "" || *f.signedByKey != "" || *f.keySHA256 != ""
}

// parse reads the signer of image: --signed-by, or --signed-by-key with
// --key-sha256, or without any of them the repository with the image's name.
func (f signerFlagSet) parse(image string) (imagesig.Signer, error) {
	switch {
	case *f.signedBy != "" && (*f.signedByKey != "" || *f.keySHA256 != ""):
		return imagesig.Signer{}, protocol.Errorf(protocol.KindUsage, "Give --signed-by or --signed-by-key, not both.")
	case *f.signedBy != "":
		s, err := imagesig.ParseSigner(*f.signedBy)
		if err != nil {
			return s, protocol.Wrap(protocol.KindUsage, err, "Write the repository that built the image as owner/name, or owner/name@branch, as on GitHub.")
		}
		return s, nil
	case !f.given():
		s, err := imagesig.DefaultSigner(image)
		if err != nil {
			return s, protocol.Wrap(protocol.KindUsage, err, "Name the GitHub repository that built the image with --signed-by or --signed-by-key. Only an image like ghcr.io/owner/name can go without.")
		}
		return s, nil
	case *f.signedByKey == "" || *f.keySHA256 == "":
		return imagesig.Signer{}, protocol.Errorf(protocol.KindUsage, "--signed-by-key and --key-sha256 go together.")
	}
	s, err := imagesig.ParseKeySigner(*f.signedByKey, *f.keySHA256)
	if err != nil {
		return s, protocol.Wrap(protocol.KindUsage, err, "Write the key as owner/name@branch:path, as on GitHub, with its SHA-256.")
	}
	return s, nil
}

// customRegistry is the address the helper reads a custom image's registry
// at; tests point it at a fake.
var customRegistry = func(host string) string { return "https://" + host }

// customKeyBase is where key files are read; tests point it at a fake.
var customKeyBase = imagesig.RawBase

// customChecker returns the signature checker; tests replace it with one
// that trusts a local test CA.
var customChecker = func() (*imagesig.Checker, error) {
	return imagesig.NewChecker(engine.SigstoreTrustedRoot())
}

// checkImage resolves a custom image and checks that signer signed it
// (tuna-os/escape-hatch#212, #236). Nothing but manifests, signatures and
// the signer's key file is downloaded. A pin ("" for none) is the manifest
// digest to check instead of the one the tag names now. platform is the
// value of --platform.
func checkImage(ctx context.Context, stderr io.Writer, image, pin, platform string, signer imagesig.Signer) (*imagesig.Resolved, error) {
	host, _, _, err := imagesig.ParseRef(image)
	if err != nil {
		return nil, protocol.Wrap(protocol.KindUsage, err, "Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag.")
	}
	checker, err := customChecker()
	if err != nil {
		return nil, setupError(err)
	}
	checker.KeyBase = customKeyBase
	checker.Platform = platform
	var res *imagesig.Resolved
	if pin != "" {
		res, err = checker.ResolvePinned(ctx, registry.New(customRegistry(host)), image, pin, signer)
	} else {
		res, err = checker.Resolve(ctx, registry.New(customRegistry(host)), image, signer)
	}
	if err == nil {
		fmt.Fprintf(stderr, "%s: signed by %s (%s), building %s\n", res.Image, signer.Spec(), res.SignedDigest, res.PlatformDigest)
		return res, nil
	}
	if platform != "" && errors.Is(err, registry.PlatformNotFound) {
		return nil, &protocol.Error{Kind: protocol.KindUsage, Err: err,
			Message: fmt.Sprintf("This image has no version for %s.", computers(platform)),
			Extra:   map[string]any{"reason": "no-" + architecture(platform)}}
	}
	return nil, signatureFailure(ctx, err, signer)
}

// signatureFailure maps a failed signature check to the error the helper
// reports, the same for --image and for catalog images.
func signatureFailure(ctx context.Context, err error, signer imagesig.Signer) error {
	var ke *imagesig.KeyError
	var me *imagesig.MalformedError
	switch {
	case ctx.Err() != nil:
		return ctx.Err()
	case errors.As(err, &ke):
		return keyError(err, ke.Reason, signer)
	case registry.IsNotFound(err) || isForbidden(err):
		// ghcr.io refuses a pull token (403) for a repository that does not
		// exist or is private.
		return protocol.Wrap(protocol.KindUsage, err, "This image was not found. Check the name, and that the image is public.")
	case errors.Is(err, registry.PlatformNotFound):
		return protocol.Wrap(protocol.KindUsage, err, "This image has no version for 64-bit PCs (amd64).")
	case errors.As(err, &me):
		// Before "other-signer": the signature that cannot be read can be
		// the one that signer made.
		return protocol.Wrap(protocol.KindNetwork, err, "The server sent a signature of this image that the app cannot read. Try again later.")
	case errors.Is(err, imagesig.ErrNoSignature):
		return signatureError(err, "unsigned", signer, fmt.Sprintf("This image has no signature. The app builds an image only when %s signed it.", signer))
	}
	var fe *imagesig.FetchError
	if errors.As(err, &fe) {
		return protocol.Wrap(protocol.KindNetwork, err, "Could not check the image on the server. Check your internet connection and try again.")
	}
	var se *imagesig.SetupError
	if errors.As(err, &se) {
		return setupError(err)
	}
	msg := fmt.Sprintf("%s did not sign this image on its %s branch. The app does not build it.", signer, signer.Branch)
	if signer.Key != nil {
		msg = fmt.Sprintf("The key %s in %s (branch %s) did not sign this image. The app does not build it.", signer.Key.Path, signer, signer.Branch)
	}
	return signatureError(err, "other-signer", signer, msg)
}

// catalogVerify checks that signer signed the manifest digest of image (or
// the index that lists it, indexDigest, when that is the signed one). Tests
// replace it so they never reach a registry. digest "" means the manifest
// the tag names now; the digest it checked is returned.
var catalogVerify = func(ctx context.Context, image, digest, indexDigest string, signer imagesig.Signer) (string, error) {
	host, repo, _, err := imagesig.ParseRef(image)
	if err != nil {
		return "", protocol.Wrap(protocol.KindUsage, err, "This build request names an image the app cannot check.")
	}
	checker, err := customChecker()
	if err != nil {
		return "", &imagesig.SetupError{Err: err}
	}
	cl := registry.New(customRegistry(host))
	if digest == "" {
		r, err := checker.Resolve(ctx, cl, image, signer)
		if err != nil {
			return "", err
		}
		return r.PlatformDigest, nil
	}
	err = checker.Verify(ctx, cl, host, repo, digest, signer)
	// A fault of the registry or of the check itself is the cause to report,
	// from either manifest, as in Checker.Resolve.
	isFault := func(err error) bool {
		var fe *imagesig.FetchError
		var se *imagesig.SetupError
		return errors.As(err, &fe) || errors.As(err, &se)
	}
	if err == nil || indexDigest == "" || isFault(err) {
		return digest, err
	}
	// Only the index may be signed. It counts only when it lists digest. An
	// index that cannot be read, also a missing one, comes before err: it may
	// be the one that signer signed.
	idx, top, merr := cl.Manifest(ctx, repo, indexDigest)
	if merr != nil {
		return digest, imagesig.RegistryFault("index", indexDigest, merr)
	}
	if top != indexDigest || !slices.ContainsFunc(idx.Manifests, func(d registry.Descriptor) bool { return d.Digest == digest }) {
		return digest, err
	}
	ierr := checker.Verify(ctx, cl, host, repo, indexDigest, signer)
	if ierr == nil || isFault(ierr) {
		return digest, ierr
	}
	return digest, imagesig.JoinFailures(ierr, err)
}

// verifyCatalogImage refuses an unsigned or wrongly signed catalog image
// before anything is downloaded. It returns the platform digest checked.
func verifyCatalogImage(ctx context.Context, stderr io.Writer, image, digest, indexDigest string) (string, error) {
	if !strings.Contains(strings.SplitN(image, "/", 2)[0], ".") {
		image = "ghcr.io/" + image
	}
	got, err := catalogVerify(ctx, image, digest, indexDigest, imagesig.CatalogSigner)
	if err != nil {
		var pe *protocol.Error
		if errors.As(err, &pe) {
			return "", err
		}
		return "", signatureFailure(ctx, err, imagesig.CatalogSigner)
	}
	fmt.Fprintf(stderr, "%s: signed by %s (%s)\n", image, imagesig.CatalogSigner.Spec(), got)
	return got, nil
}

// requestDigests reads the pinned platform and index digests of a request.
func requestDigests(doc []byte) (image, platform, index string) {
	var r buildreq.Request
	if json.Unmarshal(doc, &r) != nil {
		return "", "", ""
	}
	if r.ResolvedInputs != nil {
		platform, index = r.ResolvedInputs.PlatformManifestDigest, r.ResolvedInputs.IndexDigest
	}
	return r.Image, platform, index
}

// keyError is the `signature` error for a key that the helper could not
// use: missing from the repository, changed, or of a kind it does not take.
func keyError(err error, reason string, signer imagesig.Signer) error {
	var msg string
	switch reason {
	case imagesig.KeyMissing:
		msg = fmt.Sprintf("%s has no key file %s on its %s branch. The app does not build this image.", signer, signer.Key.Path, signer.Branch)
	case imagesig.KeyChanged:
		msg = fmt.Sprintf("The key file %s in %s (branch %s) is not the expected key. The app does not build this image.", signer.Key.Path, signer, signer.Branch)
	default:
		msg = fmt.Sprintf("The app cannot use the key file %s in %s. The app does not build this image.", signer.Key.Path, signer)
	}
	return signatureError(err, reason, signer, msg)
}

// signatureError is the `signature` error event. reason is "unsigned" (no
// signature at all), "other-signer" (signatures exist, none by signer), or
// for a key signer "no-key", "key-changed" or "bad-key".
func signatureError(err error, reason string, signer imagesig.Signer, message string) error {
	extra := signerFields(signer)
	extra["reason"] = reason
	return &protocol.Error{Kind: protocol.KindSignature, Message: message, Err: err, Extra: extra}
}

// signerFields name the signer in `signature` events and errors.
func signerFields(s imagesig.Signer) map[string]any {
	f := map[string]any{"signedBy": s.String(), "signedByUrl": s.URL(), "branch": s.Branch, "method": "keyless"}
	if s.Key != nil {
		f["method"] = "key"
		f["keyPath"], f["keyUrl"], f["keySha256"] = s.Key.Path, s.KeyURL(), s.Key.SHA256
	}
	return f
}

// setupError reports a fault in the helper's own signature check. The image
// and the signer are not at fault, so it is not a `signature` error.
func setupError(err error) error {
	return protocol.Wrap(protocol.KindEngine, err, "The app could not start its signature check. Install the app again.")
}

func isForbidden(err error) bool {
	var se *registry.StatusError
	return errors.As(err, &se) && se.Status == 403
}

// customImageInstaller is the `installer` field of the `bootables` and
// `signature` events: whether a build of an image that is not in the catalog
// puts the TunaOS installer on the stick (#1000). The apps choose their words
// by it. TunaOS publishes the live overlay that the installer comes from for
// amd64 only (catalog of 2026-12-31), so an ARM stick only starts the system.
func customImageInstaller(platform string) bool {
	return architecture(platform) == "amd64"
}

// signatureEvent tells the GUI who built the image it is about to use.
func signatureEvent(r *imagesig.Resolved, platform string) any {
	ev := signerFields(r.Signer)
	ev["event"], ev["image"], ev["signedDigest"], ev["platformDigest"] = "signature", r.Image, r.SignedDigest, r.PlatformDigest
	ev["installer"] = customImageInstaller(platform)
	return ev
}

// catalogTarget is the target of the TunaOS catalog that image is, or "" when
// it is no image of that catalog. A Bootables listing of a TunaOS image is
// built as that target: the target brings the live session and the installer.
// It refuses an image that the catalog knows but does not offer; name is what
// the message calls it.
func catalogTarget(ctx context.Context, em *protocol.Emitter, image, name, platform, baseURL string) (string, error) {
	c, err := catalog.Load(ctx, baseURL, em.Warn)
	if err != nil {
		return "", protocol.Wrap(protocol.KindNetwork, err, "Could not load the list of images.")
	}
	req := buildreq.FromForm(c, buildreq.Form{Image: image, Platform: cmp.Or(platform, imagesig.Platform)})
	if req.CustomImage || req.Target == nil {
		return "", nil
	}
	id := req.Target.Variant + ":" + req.Target.Flavor + ":" + req.Target.Platform
	if _, held := c.WithheldNote(id); held {
		return id, nil // build says why
	}
	if _, ok := c.Lookup(id); !ok {
		return "", protocol.Errorf(protocol.KindUsage, "%s cannot be put on a USB stick yet. Choose a different system.", name)
	}
	return id, nil
}

// buildCustom builds the stick of a custom image after checkImage. The image
// brings no installer. A stick of an image with a desktop starts that system
// and adds the TunaOS installer to it; one without a desktop starts the
// TunaOS installer and carries the image for it (tuna-os/escape-hatch#1000).
// An ARM stick gets no installer, see customImageInstaller.
// The image is pinned to the digest that was checked: the engine fetches that
// manifest by digest and never reads the tag again. name is what the
// installer calls the system; "" for the image's own name. desktop is the
// listing's, "" when nothing says.
func buildCustom(ctx context.Context, em *protocol.Emitter, stderr io.Writer, image, name, desktop, pin, platform string, signer imagesig.Signer, out, workdir, flatpaks, baseURL string, clean bool) error {
	enginePath, err := engine.Locate()
	if err != nil {
		return err
	}
	res, err := checkImage(ctx, stderr, image, pin, platform, signer)
	if err != nil {
		return err
	}
	em.Emit(signatureEvent(res, platform))
	if res.Signer.Key != nil {
		em.Info("This image does not come from TunaOS. %s signed it with the key %s from its %s branch.", res.Signer, res.Signer.Key.Path, res.Signer.Branch)
	} else {
		em.Info("This image does not come from TunaOS. %s built and signed it.", res.Signer)
	}
	c, err := catalog.Load(ctx, baseURL, em.Warn)
	if err != nil {
		return protocol.Wrap(protocol.KindNetwork, err, "Could not load the list of images.")
	}
	// A custom image brings its own apps: add Flatpaks only when asked.
	if flatpaks == "default" {
		flatpaks = "none"
	}
	ids, err := buildreq.FlatpakChoice(c, "", flatpaks)
	if err != nil {
		return protocol.Wrap(protocol.KindUsage, err, "The app list is not valid.")
	}
	req := buildreq.FromForm(c, buildreq.Form{Image: res.Image, Platform: cmp.Or(platform, imagesig.Platform), Flatpaks: ids})
	if !req.CustomImage {
		return protocol.Errorf(protocol.KindUsage, "%s is a TunaOS image. Choose it from the list of images instead.", res.Image)
	}
	req.ResolvedInputs = &buildreq.ResolvedInputs{PlatformManifestDigest: res.PlatformDigest, IndexDigest: res.IndexDigest}
	opts := engine.Options{
		Engine: enginePath, Out: out, WorkParent: workdir, Clean: clean,
		Emitter: em,
	}
	if !customImageInstaller(platform) {
		native, err := nativeRequest(req)
		if err != nil {
			return err
		}
		opts.CompressedSize, opts.Platform, opts.Stderr = res.CompressedSize, platform, stderr
		em.Info("The stick starts %s to try it. TunaOS has no installer for %s yet.", cmp.Or(name, res.Image), computers(platform))
		return runEngine(ctx, em, stderr, native, opts)
	}
	installer, ok := installerTarget(c, cmp.Or(platform, imagesig.Platform))
	if !ok {
		return protocol.Errorf(protocol.KindUsage, "There is no TunaOS installer for %s yet.", computers(platform))
	}
	if desktop != "none" {
		kit, err := installerKit(ctx, em, stderr, c, installer)
		if err != nil {
			return err
		}
		kit.Name = name
		req.InstallerKit = kit
		native, err := nativeRequest(req)
		if err != nil {
			return err
		}
		refused := &refusalSniffer{out: stderr}
		o := opts
		o.CompressedSize, o.PayloadSize = res.CompressedSize, installerKitSize
		o.Platform, o.Stderr = platform, refused
		em.Info("The stick starts %s, with the TunaOS installer in it.", cmp.Or(name, res.Image))
		err = runEngine(ctx, em, stderr, native, o)
		if err == nil || !refused.seen {
			return err
		}
		em.Info("The installer cannot run inside this system.")
	}

	payload, target, err := buildreq.FromTarget(c, installer, ids)
	if err != nil {
		return protocol.Wrap(protocol.KindEngine, err, "Could not prepare the installer.")
	}
	payload.Payload = &buildreq.Payload{
		Image: res.Image, Name: name,
		PlatformManifestDigest: res.PlatformDigest, IndexDigest: res.IndexDigest,
	}
	doc, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	em.Info("The stick starts the TunaOS installer. It puts %s on the computer.", cmp.Or(name, res.Image))
	opts.CompressedSize, opts.PayloadSize, opts.Stderr = target.CompressedSize, res.CompressedSize, stderr
	return buildCatalog(ctx, em, stderr, doc, opts)
}

// nativeRequest is the document that the engine takes for a request.
func nativeRequest(req *buildreq.Request) ([]byte, error) {
	doc, err := json.Marshal(req)
	if err != nil {
		return nil, err
	}
	return buildreq.Native(doc)
}

// installerKitSize is what the installer adds to a download: the Flatpak
// layers of the live overlay, about 2.1 GB on 2026-12-30, with room to grow.
const installerKitSize = 3 << 30

// installerKit pins the live overlay of the installer target, after checking
// the signature of the image it was built on.
func installerKit(ctx context.Context, em *protocol.Emitter, stderr io.Writer, c *catalog.Catalog, target string) (*buildreq.InstallerKit, error) {
	req, _, err := buildreq.FromTarget(c, target, nil)
	if err != nil {
		return nil, protocol.Wrap(protocol.KindEngine, err, "Could not prepare the installer.")
	}
	doc, err := json.Marshal(req)
	if err != nil {
		return nil, err
	}
	native, err := checkCatalogInputs(ctx, em, stderr, doc)
	if err != nil {
		return nil, err
	}
	var checked buildreq.Request
	if err := json.Unmarshal(native, &checked); err != nil {
		return nil, err
	}
	ri := checked.ResolvedInputs
	_, source, found := strings.Cut(checked.Image, "/")
	if !found || ri == nil || ri.LiveOverlayDigest == "" || ri.LiveOverlayBaseDigest == "" {
		return nil, protocol.Errorf(protocol.KindEngine, "The TunaOS installer is not published for this kind of computer.")
	}
	return &buildreq.InstallerKit{Source: source, OverlayDigest: ri.LiveOverlayDigest, BaseDigest: ri.LiveOverlayBaseDigest}, nil
}

// refusalSniffer notes the engine's refusal to add the installer to an image,
// which the TunaOS stick can still install.
type refusalSniffer struct {
	out  io.Writer
	seen bool
}

func (r *refusalSniffer) Write(p []byte) (int, error) {
	if bytes.Contains(p, []byte("installer kit: the image ")) {
		r.seen = true
	}
	return r.out.Write(p)
}

// installerTarget picks the catalog image that runs the installer of a
// custom image's stick: a standard GNOME image that the app builds itself
// (a prepared installer image takes no other system), tested ones first,
// then the base that the catalog opens on.
func installerTarget(c *catalog.Catalog, platform string) (string, bool) {
	model := c.Model()
	def, _ := c.Lookup(model.DefaultTarget)
	best, id := 0, ""
	for _, t := range model.Targets {
		if t.Desktop != "gnome" || t.Platform != platform || (t.Variant != "" && t.Variant != "ARM64") || t.Installer != nil {
			continue
		}
		if _, listed := c.Entry(t.ID); !listed {
			continue
		}
		score := 1
		if t.Tested != "untested" {
			score += 4
		}
		if t.Base == def.Base {
			score += 2
		}
		if score > best {
			best, id = score, t.ID
		}
	}
	return id, id != ""
}

func bootablesFlag(fs *flag.FlagSet) *string {
	return fs.String("bootables", "", "Bootables listing (owner/id): the signed Bootables catalog names the image and who must have signed it")
}

func platformFlag(fs *flag.FlagSet) *string {
	return fs.String("platform", "", "processor type to build --image or --bootables for: linux/amd64 (default) or linux/arm64")
}

func checkPlatform(platform string) error {
	switch platform {
	case "", "linux/amd64", "linux/arm64":
		return nil
	}
	return protocol.Errorf(protocol.KindUsage, "--platform is linux/amd64 or linux/arm64, not %q.", platform)
}

// architecture is "amd64" or "arm64"; "" is the default platform.
func architecture(platform string) string {
	return strings.TrimPrefix(cmp.Or(platform, imagesig.Platform), "linux/")
}

// computers names the computers of a platform in a message.
func computers(platform string) string {
	if architecture(platform) == "arm64" {
		return "ARM computers (arm64)"
	}
	return "64-bit PCs (amd64)"
}

// bootablesFetcher downloads the Bootables catalog; tests replace it.
var bootablesFetcher = func() bootables.Fetcher {
	return bootables.Fetcher{UserAgent: "tunaos-media-helper/" + version + " (+https://github.com/tuna-os/escape-hatch)"}
}

// resolveBootables reads one listing from the signed Bootables catalog
// (tuna-os/escape-hatch#226) and emits the `bootables` event. The catalog
// decides only which image digest and which signer to expect: the caller
// checks the image signature after this.
func resolveBootables(ctx context.Context, em *protocol.Emitter, spec, platform string) (*bootables.Entry, error) {
	listing, err := bootables.ParseListing(spec)
	if err != nil {
		return nil, protocol.Wrap(protocol.KindUsage, err, "Write the Bootables listing as owner/name, as in its address on the Bootables site.")
	}
	raw, err := bootablesCatalog(ctx, spec)
	if err != nil {
		return nil, err
	}
	entry, err := bootables.Find(raw, listing, architecture(platform))
	var re *bootables.RefusedError
	switch {
	case errors.As(err, &re):
		return nil, refusedListing(err, re)
	case err != nil:
		return nil, unreadableCatalog(err, spec)
	}
	em.Emit(map[string]any{
		"event": "bootables", "listing": entry.Listing.String(), "name": entry.Name, "variant": entry.Variant,
		"displayName": entry.DisplayName(), "image": entry.Image, "digest": entry.Digest,
		"installer": customImageInstaller(platform),
	})
	return entry, nil
}

// bootablesCatalog downloads the Bootables catalog and checks its signature.
// listing is what the caller wants from it, for the error; "" for all of it.
func bootablesCatalog(ctx context.Context, listing string) ([]byte, error) {
	raw, bundleJSON, err := bootablesFetcher().Fetch(ctx)
	var ce *bootables.CatalogError
	switch {
	case ctx.Err() != nil:
		return nil, ctx.Err()
	case errors.As(err, &ce):
		return nil, catalogError(err, listing)
	case err != nil:
		return nil, protocol.Wrap(protocol.KindNetwork, err, "Could not download the Bootables catalog. Check your internet connection and try again.")
	}
	checker, err := customChecker()
	if err != nil {
		return nil, setupError(err)
	}
	if err := bootables.Verify(raw, bundleJSON, checker.Roots, checker.Options); err != nil {
		var se *bootables.SetupError
		if errors.As(err, &se) {
			return nil, setupError(err)
		}
		return nil, catalogError(err, listing)
	}
	return raw, nil
}

// catalogError is the `signature` error for a Bootables catalog that does
// not verify. Nothing from that catalog is used.
func catalogError(err error, listing string) error {
	return &protocol.Error{Kind: protocol.KindSignature, Err: err,
		Message: "The Bootables catalog does not have a valid signature from Bootables. The app opens nothing from it.",
		Extra:   map[string]any{"reason": "catalog", "listing": listing}}
}

func unreadableCatalog(err error, listing string) error {
	return &protocol.Error{Kind: protocol.KindUsage, Err: err,
		Message: "This app cannot read the Bootables catalog. Update the app and try again.",
		Extra:   map[string]any{"reason": "catalog-version", "listing": listing}}
}

// refusedListing is the `usage` error for a listing that the catalog does
// not offer to Escape Hatch.
func refusedListing(err error, re *bootables.RefusedError) error {
	l := re.Listing.String()
	var msg string
	switch re.Reason {
	case bootables.ReasonUnknown:
		msg = fmt.Sprintf("Bootables has no listing %s.", l)
	case bootables.ReasonHidden:
		msg = fmt.Sprintf("Bootables hides %s because its image did not pass the Bootables check for a long time. The app does not open it.", l)
	case bootables.ReasonCheckFailed:
		msg = fmt.Sprintf("The latest Bootables check of %s did not pass. The app does not open it.", l)
	case bootables.ReasonNoAMD64:
		msg = fmt.Sprintf("%s has no image for %s.", l, computers("linux/amd64"))
	case bootables.ReasonNoARM64:
		msg = fmt.Sprintf("%s has no image for %s.", l, computers("linux/arm64"))
	default:
		msg = fmt.Sprintf("Bootables does not offer %s for Escape Hatch.", l)
	}
	return &protocol.Error{Kind: protocol.KindUsage, Err: err, Message: msg,
		Extra: map[string]any{"reason": re.Reason, "listing": l}}
}
