using Wootc.Shell.Core.MediaWriter;

namespace Wootc.Shell.Gallery;

// The screen gallery's media helper: a recorded catalog with two tested
// images and an untested one, a short Bootables list, two recorded USB sticks
// and the Move list's two listings. A build or a write
// only replays progress: it starts no process and touches no disk or file.
public sealed class GalleryMediaHelper : IMediaHelper
{
    private static readonly HelperDrives Sticks = new(
    [
        new("gallery-stick-1", @"\\.\PhysicalDrive1", "SanDisk Ultra", 30_752_000_000, "usb", true, ["E:"], false),
        new("gallery-stick-2", @"\\.\PhysicalDrive2", "Kingston DataTraveler 3.0", 61_530_000_000, "usb", true, [], false),
    ]);
    private const long ImageBytes = 3_220_000_000;
    // How long each stage stays on screen, so that it can be captured.
    private readonly TimeSpan hold;

    public GalleryMediaHelper(TimeSpan? hold = null) => this.hold = hold ?? TimeSpan.FromSeconds(8);

    private static readonly CatalogTarget Tested = new("yellowfin:gnome:linux/amd64", "yellowfin", "gnome", "linux/amd64", "standard", "generic",
        "ghcr.io/tuna-os/yellowfin:gnome", 1, "passed", "This system passed its installation test on 21 December 2026.");
    private static readonly HelperCatalog Recorded = new("", Tested.Id,
        [new("gnome", "GNOME"), new("xfce", "XFCE")], [new("yellowfin", "AlmaLinux Kitten 10"), new("skipjack", "CentOS Stream 10")],
        [
            Tested,
            Tested with { Id = "skipjack:gnome:linux/amd64", Base = "skipjack", Image = "ghcr.io/tuna-os/skipjack:gnome" },
            Tested with { Id = "skipjack:xfce:linux/amd64", Base = "skipjack", Desktop = "xfce", Image = "ghcr.io/tuna-os/skipjack:xfce", Tested = "untested", TestNote = "No test has installed this system." },
        ], [], "2026-12-22T06:00:00Z");

    // No logo links: the gallery draws the letters and downloads nothing.
    private static readonly HelperListings Listed = new(
    [
        new("ublue-os/bazzite", "Bazzite", "", "Bazzite", "A desktop for games.", "", "kde", "KDE Plasma", "Fedora",
            "universal-blue", "Universal Blue", "Images built on Fedora.", false, true, "", "", "#6841ea", ["amd64", "arm64"]),
        new("ublue-os/bluefin", "Bluefin", "", "Bluefin", "A desktop for daily work and for developers.", "", "gnome", "GNOME", "Fedora",
            "universal-blue", "Universal Blue", "Images built on Fedora.", false, false, "", "", ""),
        new("tuna-os/yellowfin-gnome", "Yellowfin", "GNOME", "Yellowfin GNOME", "Modern GNOME desktop with long-term support.", "", "gnome", "GNOME", "AlmaLinux Kitten 10",
            "tunaos", "TunaOS", "One set of desktops on many bases.", false, false, "", "", "#2f9e8f"),
        new("tuna-os/marlin-gnome", "Marlin", "GNOME", "Marlin GNOME", "GNOME on Arch Linux.", "", "gnome", "GNOME", "Arch Linux",
            "tunaos", "TunaOS", "One set of desktops on many bases.", true, false, "", "", ""),
    ]);

    // Bootables listings for two systems of the recorded configuration, one of
    // them a preview, so that the screen gallery shows the tag.
    private static readonly HelperMoves Listings = new(
    [
        new("bluefin", "ublue-os/bluefin", "ghcr.io/ublue-os/bluefin:stable", new("Bluefin", "", "", "#3550ec", true)),
        new("aurora", "ublue-os/aurora", "ghcr.io/ublue-os/aurora:stable", new("Aurora", "", "", "#2eb9df", false)),
    ]);

    public async Task<HelperOutcome> RunAsync(IReadOnlyList<string> arguments, bool elevated, Action<HelperEvent> onEvent, CancellationToken cancellationToken)
    {
        HelperEvent? answer;
        try
        {
            answer = arguments[0] switch
        {
                "catalog" => Recorded,
                "drives" => Sticks,
                "systems" => new HelperSystems([]),
                "listings" => Listed,
                "moves" => Listings,
                // Only an image that the person typed; no listing passes here.
                "check-image" when arguments[1] == "--image" => new HelperSignature(CustomImage.FullReference(arguments[2]), CustomImage.SignerRepository(arguments[4]), "keyless", "", "sha256:gallery"),
                "build" => await Replay(new HelperProgress("erofs", 45, 100, "steps", "Building the system image"), new HelperDone("staged.iso", null, ImageBytes, null, null, true)),
                "write" => await Replay(new HelperProgress("write", 2_834_000_000, ImageBytes, "bytes", "Writing to the USB drive"), new HelperDone(null, @"\\.\PhysicalDrive1", ImageBytes, null, null, true)),
                _ => null,
            };
        }
        catch (OperationCanceledException) { return new HelperOutcome(HelperOutcomeKind.Cancelled, null, null, "cancelled", "Cancelled."); }
        return answer is null
            ? new HelperOutcome(HelperOutcomeKind.Failed, 1, null, "usage", "The screen gallery does not do this.")
            : new HelperOutcome(HelperOutcomeKind.Succeeded, 0, answer, "", "");

        async Task<HelperEvent> Replay(HelperProgress progress, HelperDone done)
        {
            onEvent(progress);
            await Task.Delay(hold, cancellationToken);
            return done;
        }
    }
}
