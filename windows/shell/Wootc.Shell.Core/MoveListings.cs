using Wootc.Shell.Core.MediaWriter;

namespace Wootc.Shell.Core;

// The Move list's Bootables names, looks and Preview marks, from the helper's
// `moves` command (helper/PROTOCOL.md). They change only how a system looks:
// the engine's list still decides which systems are offered, their order and
// everything that is installed.
public static class MoveListings
{
    // Empty when the helper is missing, fails or cannot reach the signed
    // catalog. The list then stays as it is.
    public static async Task<IReadOnlyList<HelperMove>> ReadAsync(IMediaHelper helper, CancellationToken cancellationToken)
    {
        try
        {
            var outcome = await helper.RunAsync(["moves"], false, _ => { }, cancellationToken);
            return outcome.Succeeded && outcome.Result is HelperMoves listed ? listed.Moves : [];
        }
        // A list without Bootables names is never worth a failed window.
        catch (Exception) { return []; }
    }

    // Names stay as they are while a plan is reviewed or installed.
    public static bool MayRename(MigratePage page) => page is not (MigratePage.Review or MigratePage.Progress or MigratePage.Done);

    // An item applies only to the image with its id, listing and Windows image
    // ref, so an organization's own image list is left alone.
    public static IReadOnlyList<ConfigurationImage> Overlay(IReadOnlyList<ConfigurationImage> images, IReadOnlyList<HelperMove> moves)
    {
        var shown = images.Select(image => moves.FirstOrDefault(move => image.Listing.Length != 0 &&
                move.Id == image.Id && move.Listing == image.Listing && move.WindowsImageRef == image.ImageRef)?.Listed is { } listed
            ? With(image, listed) : image).ToArray();
        // A name that falls back can meet another listed name, so look again.
        while (true)
        {
            var taken = shown.GroupBy(MigrateFlow.ImageTitle).Where(group => group.Count() > 1).SelectMany(group => group)
                .Where(image => image.ListedName.Length != 0).Select(image => image.Id).ToHashSet();
            if (taken.Count == 0) return Array.AsReadOnly(shown);
            shown = shown.Select(image => taken.Contains(image.Id) ? image with { ListedName = "" } : image).ToArray();
        }
    }

    private static ConfigurationImage With(ConfigurationImage image, HelperListed listed) => image with
    {
        // A TunaOS system keeps the title of "Display names" (catalog/README.md).
        ListedName = image.ImageRef.StartsWith(MigrateFlow.TunaOSRegistry, StringComparison.Ordinal) || string.IsNullOrWhiteSpace(listed.DisplayName) ? "" : listed.DisplayName,
        Logo = ImageLook.SafeLogo(listed.Logo) is null ? image.Logo : listed.Logo,
        LogoDark = ImageLook.SafeLogo(listed.LogoDark) is null ? image.LogoDark : listed.LogoDark,
        Color = ImageLook.ColorOf(image with { Color = listed.Color }) is null ? image.Color : listed.Color,
        Preview = listed.Preview,
    };
}
