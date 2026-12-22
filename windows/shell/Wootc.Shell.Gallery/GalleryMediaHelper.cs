using Wootc.Shell.Core.MediaWriter;

namespace Wootc.Shell.Gallery;

// The screen gallery's media helper: a recorded catalog with a tested and
// two untested images. It lists no USB stick and refuses every job, so the
// gallery cannot build or write anything.
public sealed class GalleryMediaHelper : IMediaHelper
{
    private static readonly CatalogTarget Tested = new("yellowfin:gnome:linux/amd64", "yellowfin", "gnome", "linux/amd64", "standard", "generic",
        "ghcr.io/tuna-os/yellowfin:gnome", 1, "passed", "This system passed its installation test on 21 December 2026.");
    private static readonly HelperCatalog Recorded = new("", Tested.Id,
        [new("gnome", "GNOME"), new("xfce", "XFCE")], [new("yellowfin", "AlmaLinux Kitten 10"), new("skipjack", "CentOS Stream 10")],
        [
            Tested,
            Tested with { Id = "skipjack:gnome:linux/amd64", Base = "skipjack", Image = "ghcr.io/tuna-os/skipjack:gnome" },
            Tested with { Id = "skipjack:xfce:linux/amd64", Base = "skipjack", Desktop = "xfce", Image = "ghcr.io/tuna-os/skipjack:xfce", Tested = "untested", TestNote = "No test has installed this system." },
            Tested with
            {
                Id = "yellowfin:gnome-nvidia:linux/amd64", Hardware = "nvidia", Image = "ghcr.io/tuna-os/yellowfin:gnome-nvidia", Tested = "untested", Variant = "NVIDIA",
                TestNote = "No test has installed this system with the NVIDIA driver. The same system without the driver passed on 21 December 2026.",
            },
        ], [], "2026-12-22T06:00:00Z");

    public Task<HelperOutcome> RunAsync(IReadOnlyList<string> arguments, bool elevated, Action<HelperEvent> onEvent, CancellationToken cancellationToken)
    {
        HelperEvent? answer = arguments[0] switch
        {
            "catalog" => Recorded,
            "drives" => new HelperDrives([]),
            "systems" => new HelperSystems([]),
            _ => null,
        };
        return Task.FromResult(answer is null
            ? new HelperOutcome(HelperOutcomeKind.Failed, 1, null, "usage", "The screen gallery does not write anything.")
            : new HelperOutcome(HelperOutcomeKind.Succeeded, 0, answer, "", ""));
    }
}
