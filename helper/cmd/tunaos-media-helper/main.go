// Command tunaos-media-helper is the Escape Hatch's backend: the
// macOS, Windows and Linux GUIs spawn it and read JSON Lines events. See
// helper/PROTOCOL.md for the contract.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"runtime/debug"
	"strings"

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
  check-image --image REF --signed-by OWNER/REPO
  build (--target ID | --request FILE | --image REF --signed-by OWNER/REPO) --out PATH [--workdir DIR] [--flatpaks default|none|id,id] [--base-url URL] [--clean]
  medium --cell REF --out PATH [--resume] [--layout-name NAME]
  drives [--exclude PATH]
  write --iso PATH --device ID [--fd N] [--no-verify]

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
		image := fs.String("image", "", "custom image on ghcr.io, e.g. ghcr.io/owner/name:latest")
		signedBy := fs.String("signed-by", "", "GitHub repository (owner/name) whose main branch must have signed --image")
		out := fs.String("out", "", "where to save the ISO")
		workdir := fs.String("workdir", "", "parent directory for temporary files (default: the user cache directory)")
		flatpaks := fs.String("flatpaks", "default", "default | none | comma-separated Flatpak IDs")
		baseURL := fs.String("base-url", catalog.DefaultBaseURL, "catalog location")
		clean := fs.Bool("clean", false, "delete files kept from an earlier failed try before building")
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			sources := 0
			for _, v := range []string{*target, *request, *image} {
				if v != "" {
					sources++
				}
			}
			if sources != 1 || *out == "" {
				return protocol.Errorf(protocol.KindUsage, "build needs exactly one of --target, --request or --image, and --out.")
			}
			if (*image == "") != (*signedBy == "") {
				return protocol.Errorf(protocol.KindUsage, "--image and --signed-by go together.")
			}
			if *image != "" {
				return buildCustom(ctx, em, stderr, *image, *signedBy, *out, *workdir, *flatpaks, *baseURL, *clean)
			}
			return build(ctx, em, stderr, *target, *request, *out, *workdir, *flatpaks, *baseURL, *clean)
		}
	case "check-image":
		image := fs.String("image", "", "custom image on ghcr.io, e.g. ghcr.io/owner/name:latest")
		signedBy := fs.String("signed-by", "", "GitHub repository (owner/name) whose main branch must have signed it")
		cmd = func(ctx context.Context, em *protocol.Emitter) error {
			if *image == "" || *signedBy == "" {
				return protocol.Errorf(protocol.KindUsage, "check-image needs --image and --signed-by.")
			}
			res, err := checkImage(ctx, stderr, *image, *signedBy)
			if err != nil {
				return err
			}
			em.Emit(signatureEvent(res))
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
		if doc, err = json.Marshal(req); err != nil {
			return err
		}
		compressed = t.CompressedSize
	} else {
		raw, r, err := buildreq.LoadFile(request)
		if err != nil {
			return protocol.Wrap(protocol.KindUsage, err, "The build request file could not be read.")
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
	native, err := buildreq.Native(doc)
	if err != nil {
		return err
	}
	// Check the live overlay against the base before anything is downloaded.
	var reg struct {
		Registry string `json:"registry"`
	}
	_ = json.Unmarshal(native, &reg)
	pinned, pin, err := pinOverlay(ctx, reg.Registry, native)
	if err != nil {
		return err
	}
	if pin.From != "" {
		fmt.Fprintf(stderr, "live overlay %s was built on %s, not %s: building that base\n", pin.Overlay, pin.Base, pin.From)
		em.Info("The newest live session files fit another copy of this image (%s). The app builds that copy.", pin.Base)
	}
	if native, err = buildreq.Native(pinned); err != nil {
		return err
	}
	fmt.Fprintf(stderr, "engine %s (tacklebox %s)\nrequest:\n%s\n", enginePath, engineVersion(), native)
	res, err := engine.Build(ctx, engine.Options{
		Engine: enginePath, Request: native, Out: out, WorkParent: workdir, Clean: clean,
		CompressedSize: compressed, Emitter: em, Stderr: stderr,
	})
	if err != nil {
		return err
	}
	em.Emit(struct {
		Event string `json:"event"`
		engine.Result
	}{"done", res})
	return nil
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

// customRegistry is where custom images are read; tests point it at a fake.
var customRegistry = buildreq.DirectRegistry

// customChecker returns the signature checker; tests replace it with one
// that trusts a local test CA.
var customChecker = func() (*imagesig.Checker, error) {
	return imagesig.NewChecker(engine.SigstoreTrustedRoot())
}

// checkImage resolves a custom image and checks that signedBy's main branch
// signed it (tuna-os/escape-hatch#212). Nothing but manifests and signature
// bundles is downloaded.
func checkImage(ctx context.Context, stderr io.Writer, image, signedBy string) (*imagesig.Resolved, error) {
	signer, err := imagesig.ParseSigner(signedBy)
	if err != nil {
		return nil, protocol.Wrap(protocol.KindUsage, err, "Write the repository that built the image as owner/name, as on GitHub.")
	}
	if _, _, err := imagesig.ParseRef(image); err != nil {
		return nil, protocol.Wrap(protocol.KindUsage, err, "Write the image as ghcr.io/owner/name:tag.")
	}
	checker, err := customChecker()
	if err != nil {
		return nil, setupError(err)
	}
	res, err := checker.Resolve(ctx, registry.New(customRegistry), image, signer)
	switch {
	case err == nil:
		fmt.Fprintf(stderr, "%s: signed by %s (%s), building %s\n", res.Image, signer.URL(), res.SignedDigest, res.PlatformDigest)
		return res, nil
	case ctx.Err() != nil:
		return nil, ctx.Err()
	case registry.IsNotFound(err) || isForbidden(err):
		// ghcr.io refuses a pull token (403) for a repository that does not
		// exist or is private.
		return nil, protocol.Wrap(protocol.KindUsage, err, "This image was not found. Check the name, and that the image is public.")
	case errors.Is(err, registry.PlatformNotFound):
		return nil, protocol.Wrap(protocol.KindUsage, err, "This image has no version for 64-bit PCs (amd64).")
	case errors.Is(err, imagesig.ErrNoSignature):
		return nil, signatureError(err, "unsigned", signer, fmt.Sprintf("This image has no signature. The app builds an image only when %s signed it.", signer))
	}
	var fe *imagesig.FetchError
	if errors.As(err, &fe) {
		return nil, protocol.Wrap(protocol.KindNetwork, err, "Could not check the image on the server. Check your internet connection and try again.")
	}
	var se *imagesig.SetupError
	if errors.As(err, &se) {
		return nil, setupError(err)
	}
	return nil, signatureError(err, "other-signer", signer, fmt.Sprintf("%s did not sign this image on its main branch. The app does not build it.", signer))
}

// signatureError is the `signature` error event: reason is "unsigned" (no
// signature at all) or "other-signer" (signatures exist, none by signer's
// main branch).
func signatureError(err error, reason string, signer imagesig.Signer, message string) error {
	return &protocol.Error{Kind: protocol.KindSignature, Message: message, Err: err,
		Extra: map[string]any{"reason": reason, "signedBy": signer.String()}}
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

// signatureEvent tells the GUI who built the image it is about to use.
func signatureEvent(r *imagesig.Resolved) any {
	return struct {
		Event          string `json:"event"`
		Image          string `json:"image"`
		SignedBy       string `json:"signedBy"`
		SignedByURL    string `json:"signedByUrl"`
		SignedDigest   string `json:"signedDigest"`
		PlatformDigest string `json:"platformDigest"`
	}{"signature", r.Image, r.Signer.String(), r.Signer.URL(), r.SignedDigest, r.PlatformDigest}
}

// buildCustom builds an ISO from a custom image after checkImage, pinned to
// the digest that was checked: the engine fetches that manifest by digest
// and never reads the tag again.
func buildCustom(ctx context.Context, em *protocol.Emitter, stderr io.Writer, image, signedBy, out, workdir, flatpaks, baseURL string, clean bool) error {
	enginePath, err := engine.Locate()
	if err != nil {
		return err
	}
	res, err := checkImage(ctx, stderr, image, signedBy)
	if err != nil {
		return err
	}
	em.Emit(signatureEvent(res))
	em.Info("This image does not come from TunaOS. %s built and signed it.", res.Signer)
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
	req := buildreq.FromForm(c, buildreq.Form{Image: res.Image, Platform: imagesig.Platform, Flatpaks: ids})
	if !req.CustomImage {
		return protocol.Errorf(protocol.KindUsage, "%s is a TunaOS image. Choose it from the list of images instead.", res.Image)
	}
	req.ResolvedInputs = &buildreq.ResolvedInputs{PlatformManifestDigest: res.PlatformDigest, IndexDigest: res.IndexDigest}
	doc, err := json.Marshal(req)
	if err != nil {
		return err
	}
	native, err := buildreq.Native(doc)
	if err != nil {
		return err
	}
	fmt.Fprintf(stderr, "engine %s (tacklebox %s)\nrequest:\n%s\n", enginePath, engineVersion(), native)
	built, err := engine.Build(ctx, engine.Options{
		Engine: enginePath, Request: native, Out: out, WorkParent: workdir, Clean: clean,
		CompressedSize: res.CompressedSize, Emitter: em, Stderr: stderr,
	})
	if err != nil {
		return err
	}
	em.Emit(struct {
		Event string `json:"event"`
		engine.Result
	}{"done", built})
	return nil
}
