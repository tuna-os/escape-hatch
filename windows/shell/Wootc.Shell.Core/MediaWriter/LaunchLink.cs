using System.Text.RegularExpressions;

namespace Wootc.Shell.Core.MediaWriter;

// What a link or --target asks for: a catalog target id and, for a prepared
// installer image, its cell and optional manifest digest ("" when absent).
// A Bootables link names only a listing (OWNER/ID) and leaves TargetId "".
// So does a link to a system that is not a bootc image (its catalog id).
public sealed record LaunchRequest(string TargetId, string Cell = "", string Digest = "", string Bootables = "", string System = "");

// What a migrate link or --migrate asks for: the image to move to and the
// switch mode to pre-select ("keep" when absent). It carries no digest: the
// catalogue's own reference is what gets installed, so the new system
// follows that tag for its updates.
public sealed record MigrateRequest(string Image, string Switch = "keep");

// A parsed link: exactly one of Request, Migrate and Refusal is set. A
// refusal is the visible message; nothing is selected from a refused link.
public sealed record LaunchParse(LaunchRequest? Request, MigrateRequest? Migrate, string? Refusal)
{
    public static LaunchParse Accept(LaunchRequest request) => new(request, null, null);
    public static LaunchParse AcceptMigrate(MigrateRequest request) => new(null, request, null);
    public static LaunchParse Refuse(string message) => new(null, null, message);
}

// helper/PROTOCOL.md "Opening the app on a target" and "Migrating this
// computer from a link":
//   tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64[&cell=REF&digest=sha256:…]
//   tunaos-media-writer://build?bootables=OWNER%2FID
//   tunaos-media-writer://build?system=vanilla-os
//   Wootc.Shell.exe --target yellowfin:gnome:linux/amd64
//   tunaos-media-writer://migrate?image=ohio[&switch=replace]
//   Wootc.Shell.exe --migrate ohio
// The setup registers the scheme so Windows passes the link as the only
// argument. Only the form is checked here; whether the catalog offers the
// target or the image, whether a Bootables listing is signed, and whether
// a write is running, is the flow's decision. A build link has exactly one
// target, one Bootables listing or one system, never two of them.
public static partial class LaunchLink
{
    public const string Scheme = "tunaos-media-writer";
    public const string NotABuildLink = "This link cannot be opened. An Escape Hatch link is tunaos-media-writer://build with exactly one target, one Bootables listing or one system.";
    public const string NotAMigrateLink = "This link cannot be opened. An Escape Hatch link is tunaos-media-writer://migrate with exactly one image.";
    public const string BadCell = "This link cannot be opened. It names the installer image or its digest more than once, or names an image that is not a registry reference such as ghcr.io/tuna-os/name:tag.";
    public const string BadDigest = "This link cannot be opened. Its image digest is not sha256: followed by 64 hexadecimal digits, or it names no image.";
    public const string BadSwitch = "This link cannot be opened. Its switch is not keep, replace or try.";
    public const string MigrateDigest = "This link cannot be opened. A migrate link names a system, never a digest. The catalogue decides what is installed.";

    public const string ForeignCell = "This link cannot be opened. Its installer image is not in the registry and organization of the catalog image of that system.";

    public static string BadListing(string listing) => $"This link cannot be opened. \"{listing}\" is not a Bootables listing such as owner/name.";

    public static string BadSystem(string id) => $"This link cannot be opened. \"{id}\" is not the id of a system such as vanilla-os.";

    public static string BadTarget(string id) => $"This link cannot be opened. \"{id}\" is not a catalog target such as yellowfin:gnome:linux/amd64.";

    public static string BadMigrate(string image) => $"This link cannot be opened. \"{image}\" is not a migrate-catalog entry id, a listing or an image reference such as ghcr.io/tuna-os/ohio:stable.";

    // The launch request in the process arguments, or null when there is
    // none. The first link or --target/--migrate wins.
    public static LaunchParse? FromArguments(IReadOnlyList<string> arguments)
    {
        for (int index = 0; index < arguments.Count; index++)
        {
            string argument = arguments[index];
            if (argument.StartsWith(Scheme + ":", StringComparison.OrdinalIgnoreCase)) return Parse(argument);
            if (argument.StartsWith("--target=", StringComparison.Ordinal)) return FromTarget(argument["--target=".Length..]);
            if (argument == "--target")
                return index + 1 < arguments.Count ? FromTarget(arguments[index + 1]) : LaunchParse.Refuse(BadTarget(""));
            if (argument.StartsWith("--migrate=", StringComparison.Ordinal)) return FromMigrate(argument["--migrate=".Length..]);
            if (argument == "--migrate")
                return index + 1 < arguments.Count ? FromMigrate(arguments[index + 1]) : LaunchParse.Refuse(BadMigrate(""));
        }
        return null;
    }

    public static LaunchParse FromTarget(string id) =>
        IsTargetId(id) ? LaunchParse.Accept(new LaunchRequest(id)) : LaunchParse.Refuse(BadTarget(id));

    public static LaunchParse FromMigrate(string image) =>
        IsMigrateImage(image) ? LaunchParse.AcceptMigrate(new MigrateRequest(image)) : LaunchParse.Refuse(BadMigrate(image));

    public static LaunchParse Parse(string link)
    {
        string prefix = Scheme + "://";
        if (!link.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return LaunchParse.Refuse(NotABuildLink);
        string rest = link[prefix.Length..];
        int fragment = rest.IndexOf('#');
        if (fragment >= 0) rest = rest[..fragment];
        int question = rest.IndexOf('?');
        string action = question < 0 ? rest : rest[..question];
        if (action.Equals("migrate", StringComparison.OrdinalIgnoreCase) || action.Equals("migrate/", StringComparison.OrdinalIgnoreCase))
            return ParseMigrate(rest, question);
        if (!action.Equals("build", StringComparison.OrdinalIgnoreCase) && !action.Equals("build/", StringComparison.OrdinalIgnoreCase))
            return LaunchParse.Refuse(NotABuildLink);
        var parameters = ParseParameters(rest, question);
        List<string> Values(string name) => parameters.TryGetValue(name, out var values) ? values : [];
        if (parameters.ContainsKey("system"))
        {
            // A system goes alone too: the signed Bootables catalog says
            // where its installer comes from.
            var systems = Values("system");
            if (systems.Count != 1 || systems[0].Length == 0 || new[] { "target", "cell", "digest", "bootables" }.Any(parameters.ContainsKey))
                return LaunchParse.Refuse(NotABuildLink);
            if (!IsSystemId(systems[0])) return LaunchParse.Refuse(BadSystem(systems[0]));
            return LaunchParse.Accept(new LaunchRequest("", System: systems[0]));
        }
        if (parameters.ContainsKey("bootables"))
        {
            // A listing goes alone: the signed Bootables catalog names the
            // image, its digest and its signer.
            var listings = Values("bootables");
            if (listings.Count != 1 || listings[0].Length == 0 || parameters.ContainsKey("target") || parameters.ContainsKey("cell") || parameters.ContainsKey("digest"))
                return LaunchParse.Refuse(NotABuildLink);
            if (!IsListing(listings[0])) return LaunchParse.Refuse(BadListing(listings[0]));
            return LaunchParse.Accept(new LaunchRequest("", Bootables: listings[0]));
        }
        var targets = Values("target");
        if (targets.Count != 1 || targets[0].Length == 0) return LaunchParse.Refuse(NotABuildLink);
        if (!IsTargetId(targets[0])) return LaunchParse.Refuse(BadTarget(targets[0]));
        var cells = Values("cell");
        var digests = Values("digest");
        if (cells.Count > 1 || digests.Count > 1 || cells is [""] || (cells.Count == 1 && !IsCellReference(cells[0]))) return LaunchParse.Refuse(BadCell);
        if (digests.Count == 1 && (cells.Count == 0 || !DigestPattern().IsMatch(digests[0]))) return LaunchParse.Refuse(BadDigest);
        return LaunchParse.Accept(new LaunchRequest(targets[0], cells.Count == 1 ? cells[0] : "", digests.Count == 1 ? digests[0] : ""));
    }

    private static LaunchParse ParseMigrate(string rest, int question)
    {
        var parameters = ParseParameters(rest, question);
        List<string> Values(string name) => parameters.TryGetValue(name, out var values) ? values : [];
        var images = Values("image");
        if (images.Count != 1 || images[0].Length == 0) return LaunchParse.Refuse(NotAMigrateLink);
        if (!IsMigrateImage(images[0])) return LaunchParse.Refuse(BadMigrate(images[0]));
        if (parameters.ContainsKey("digest")) return LaunchParse.Refuse(MigrateDigest);
        var switches = Values("switch");
        if (switches.Count > 1 || (switches.Count == 1 && switches[0] is not ("keep" or "replace" or "try"))) return LaunchParse.Refuse(BadSwitch);
        return LaunchParse.AcceptMigrate(new MigrateRequest(images[0], switches.Count == 1 ? switches[0] : "keep"));
    }

    private static Dictionary<string, List<string>> ParseParameters(string rest, int question)
    {
        var parameters = new Dictionary<string, List<string>>(StringComparer.Ordinal);
        if (question >= 0)
            foreach (string pair in rest[(question + 1)..].Split('&', StringSplitOptions.RemoveEmptyEntries))
            {
                int equals = pair.IndexOf('=');
                string name = Uri.UnescapeDataString(equals < 0 ? pair : pair[..equals]);
                string value = equals < 0 ? "" : Uri.UnescapeDataString(pair[(equals + 1)..]);
                if (!parameters.TryGetValue(name, out var values)) parameters[name] = values = [];
                values.Add(value);
            }
        return parameters;
    }

    // A cell in a link is a registry reference and nothing else: host/path:tag
    // or host/path@sha256:…, at most 1024 characters. A folder on this
    // computer, an option of the engine and a path with ".." are not.
    public static bool IsCellReference(string cell) => cell.Length <= 1024 && CellRefPattern().IsMatch(cell);

    // A link is not a source of trust: any web page can open one. The
    // catalog is. So a link names a prepared image only where the catalog's
    // own image of that target comes from (the registry and organization).
    public static bool CellInNamespace(string cell, string image)
    {
        string[] parts = image.Split('/');
        return parts.Length >= 3 && parts[0].Length != 0 && parts[1].Length != 0 && cell.StartsWith($"{parts[0]}/{parts[1]}/", StringComparison.Ordinal);
    }

    // base:desktop:os/arch[/variant…], lower-case a-z 0-9 . _ -; the os is
    // letters and digits only. The same pattern as the Linux app.
    public static bool IsTargetId(string id) => TargetIdPattern().IsMatch(id);

    // OWNER/ID as Bootables names a listing: a GitHub owner and a listing id.
    public static bool IsListing(string listing) =>
        ListingPattern().Match(listing) is { Success: true } match && !match.Groups["owner"].Value.Contains("--", StringComparison.Ordinal);

    // The id of a system that is not a bootc image, as in the Bootables catalog.
    public static bool IsSystemId(string id) => SystemIdPattern().IsMatch(id);

    // A migrate-catalog entry id ([a-z0-9][a-z0-9._-]*), its Bootables
    // listing (IsListing) or an OCI ref with a
    // tag (registry host, /org/name path, :tag), at most 1024 characters, no
    // "..", no local path. A ref with @sha256: is refused: the catalogue, not
    // the link, decides which build is installed.
    public static bool IsMigrateImage(string image) =>
        image.Length is > 0 and <= 1024 && !image.Contains('@') && (EntryIdPattern().IsMatch(image) || IsListing(image) || CellRefPattern().IsMatch(image));

    [GeneratedRegex(@"\A[a-z0-9][a-z0-9-]{1,62}\z")]
    private static partial Regex SystemIdPattern();

    [GeneratedRegex(@"\A(?<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/[a-z0-9][a-z0-9-]{1,62}\z")]
    private static partial Regex ListingPattern();

    [GeneratedRegex(@"\A[a-z0-9][a-z0-9._-]*:[a-z0-9][a-z0-9._-]*:[a-z0-9]+(?:/[a-z0-9._-]+)+\z")]
    private static partial Regex TargetIdPattern();

    [GeneratedRegex(@"\A[a-z0-9][a-z0-9._-]*\z")]
    private static partial Regex EntryIdPattern();

    [GeneratedRegex(@"\A[a-z0-9.-]+(?::[0-9]{1,5})?((?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+)(?::([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})|@sha256:([0-9a-f]{64}))\z")]
    private static partial Regex CellRefPattern();

    [GeneratedRegex(@"\Asha256:[0-9a-fA-F]{64}\z")]
    private static partial Regex DigestPattern();
}