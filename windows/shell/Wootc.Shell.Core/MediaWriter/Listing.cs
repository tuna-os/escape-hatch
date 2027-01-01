namespace Wootc.Shell.Core.MediaWriter;

// A system of the signed Bootables catalog (bootables.org), as `listings`
// reports it (helper/PROTOCOL.md item 8). Id is OWNER/ID; Variant is "" for
// the standard version. The rules below are a port of
// macos/.../MediaWriterCore/Listing.swift; keep the two in step.
public sealed record Listing(string Id, string Name, string Variant, string DisplayName, string Summary, string VariantNote,
    string Desktop, string DesktopName, string Base, string Family, string FamilyName, string FamilySummary,
    bool Experimental, bool Recommended, string Logo, string LogoDark, string Color, IReadOnlyList<string>? Architectures = null)
{
    // The computers that a stick of it can be for, as --platform values. A
    // helper that names none builds the Intel and AMD version.
    public IReadOnlyList<string> Platforms =>
        new[] { "amd64", "arm64" }.Where(name => Architectures?.Contains(name) == true).Select(name => "linux/" + name).ToArray()
            is { Length: > 0 } found ? found : ["linux/amd64"];

    // Its page on bootables.org.
    public Uri Page => new($"https://bootables.org/image.html?id={Uri.EscapeDataString(Id[(Id.LastIndexOf('/') + 1)..])}");

    public string Facts => string.Join(" · ", new[] { DesktopName, Base }.Where(fact => fact.Length != 0));
}

// One system with its versions, the standard one first.
public sealed record SystemGroup(IReadOnlyList<Listing> Versions)
{
    public Listing First => Versions[0];
}

// A project and its systems, as bootables.org groups them.
public sealed record SystemFamily(string Id, string Name, string Summary, IReadOnlyList<SystemGroup> Systems);

// What the list shows: the suggested systems first, and only there.
public sealed record ShownSystems(IReadOnlyList<SystemGroup> NewHere, IReadOnlyList<SystemFamily> Families);

public static class SystemList
{
    // The desktops to show, project by project. desktop is an id or "",
    // search words that must all occur. Servers and base images are not
    // desktops and stay out, as on the site's front page.
    public static IReadOnlyList<SystemFamily> Families(IReadOnlyList<Listing> listings, string desktop = "", string search = "")
    {
        string[] words = search.Split(' ', StringSplitOptions.RemoveEmptyEntries);
        bool Matches(Listing listing)
        {
            string text = string.Join(" ", listing.DisplayName, listing.FamilyName, listing.DesktopName, listing.Base, listing.Summary);
            return words.All(word => text.Contains(word, StringComparison.CurrentCultureIgnoreCase));
        }
        return listings
            .Where(listing => listing.Desktop != "none" && (desktop.Length == 0 || listing.Desktop == desktop) && Matches(listing))
            .GroupBy(listing => listing.Family)
            .Select(family => new SystemFamily(family.Key, family.First().FamilyName, family.First().FamilySummary,
                family.GroupBy(listing => listing.Name)
                    .Select(system => new SystemGroup(Ranked(system)))
                    .OrderBy(system => Rank(system.First))
                    .ThenBy(system => system.First.Name, StringComparer.CurrentCultureIgnoreCase)
                    .ToArray()))
            .ToArray();
    }

    public static ShownSystems Shown(IReadOnlyList<Listing> listings, string desktop, string search)
    {
        var found = Families(listings, desktop, search);
        if (desktop.Length != 0 || search.Trim().Length != 0) return new([], found);
        var newHere = found.SelectMany(family => family.Systems).Where(system => system.First.Recommended).ToArray();
        return new(newHere, found
            .Select(family => family with { Systems = family.Systems.Where(system => !system.First.Recommended).ToArray() })
            .Where(family => family.Systems.Count != 0).ToArray());
    }

    // Every version of the system that this listing belongs to.
    public static IReadOnlyList<Listing> Versions(string id, IReadOnlyList<Listing> listings) =>
        listings.FirstOrDefault(listing => listing.Id == id) is { } one
            ? Ranked(listings.Where(listing => listing.Family == one.Family && listing.Name == one.Name))
            : [];

    // The id on the row of this listing's system, or null when none is shown.
    // A filter may show the system by another of its versions.
    public static string? RowOf(string id, IReadOnlyList<Listing> listings, ShownSystems shown)
    {
        var versions = Versions(id, listings).Select(version => version.Id).ToHashSet(StringComparer.Ordinal);
        return shown.NewHere.Concat(shown.Families.SelectMany(family => family.Systems))
            .FirstOrDefault(system => versions.Contains(system.First.Id))?.First.Id;
    }

    // The desktops to filter by, by name.
    public static IReadOnlyList<CatalogLabel> Desktops(IReadOnlyList<Listing> listings) => listings
        .Where(listing => listing.Desktop is not ("none" or ""))
        .GroupBy(listing => listing.Desktop)
        .Select(desktop => new CatalogLabel(desktop.Key, desktop.First().DesktopName))
        .OrderBy(desktop => desktop.Label, StringComparer.CurrentCultureIgnoreCase)
        .ToArray();

    // Suggested first, previews last.
    private static int Rank(Listing listing) => listing.Recommended ? 0 : listing.Experimental ? 2 : 1;

    // The standard version, then the one Bootables says to start with, before
    // the rest.
    private static Listing[] Ranked(IEnumerable<Listing> versions) => versions
        .OrderBy(Rank)
        .ThenBy(listing => listing.Variant.Length == 0 ? 0 : listing.VariantNote.StartsWith("Start here", StringComparison.Ordinal) ? 1 : 2)
        .ThenBy(listing => listing.Variant, StringComparer.Ordinal)
        .ToArray();
}
