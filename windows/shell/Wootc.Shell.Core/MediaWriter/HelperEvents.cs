using System.Text.Json;

namespace Wootc.Shell.Core.MediaWriter;

// The JSON Lines events of tunaos-media-helper (helper/PROTOCOL.md). Every
// field the writer does not use is ignored, and so is any event it does not
// know: a newer helper may add both.
public abstract record HelperEvent;
public sealed record HelperProgress(string Phase, long Current, long Total, string Unit, string Message) : HelperEvent
{
    // Null while the total is unknown (the helper sends 0).
    public double? Fraction => Total > 0 ? Math.Clamp((double)Current / Total, 0, 1) : null;
}
public sealed record HelperLog(string Level, string Message) : HelperEvent;
public sealed record HelperError(string Kind, string Message) : HelperEvent;
// One shape for every subcommand's done: medium and build name the staged
// file, write names the device. Absent fields stay null.
public sealed record HelperDone(string? Path, string? Device, long Bytes, string? Sha256, string? Manifest, bool? Verified) : HelperEvent;
public sealed record HelperDrive(string Id, string Path, string Name, long SizeBytes, string Bus, bool Removable, IReadOnlyList<string> Mounted, bool SystemDisk);
public sealed record HelperDrives(IReadOnlyList<HelperDrive> Drives) : HelperEvent;
public sealed record CatalogLabel(string Id, string Label);
public sealed record CatalogTarget(string Id, string Base, string Desktop, string Platform, string Edition, string Hardware, string Image, long CompressedSize,
    // Tested: "passed" or "untested", "" when the catalog says nothing about
    // tests. TestNote says what was tested, or why nothing was. Variant is
    // what sets the target apart from the standard image ("NVIDIA").
    string Tested = "", string TestNote = "", string Variant = "")
{
    // A result this app does not know is not a pass.
    public bool Untested => Tested is not ("" or "passed");
}
// A target that failed its test: never offered, Note says why.
public sealed record WithheldTarget(string Id, string Note);
public sealed record HelperCatalog(string SnapshotDigest, string DefaultTarget, IReadOnlyList<CatalogLabel> Desktops, IReadOnlyList<CatalogLabel> Bases, IReadOnlyList<CatalogTarget> Targets,
    IReadOnlyList<WithheldTarget> Withheld, string GeneratedAt) : HelperEvent;
public sealed record HelperVersion(string Helper, string Engine, int Protocol) : HelperEvent;
// check-image and build: who signed the image the helper checked. Method is
// "keyless" or "key"; KeyPath is "" for keyless. Installer is as for
// HelperBootables.
public sealed record HelperSignature(string Image, string SignedBy, string Method, string KeyPath, string PlatformDigest, bool Installer = false) : HelperEvent;
// check-image --bootables and build --bootables: the listing the signed
// Bootables catalog offers, before its image is checked. Installer: the helper
// puts one on the stick; false when the field is missing.
public sealed record HelperBootables(string Listing, string Name, string Variant, string DisplayName, string Image, string Digest, bool Installer = false) : HelperEvent;
// A system of the signed Bootables catalog that is not a bootc image: its
// project's own installer goes on the stick. From is who serves that
// installer; Bytes is about its size, 0 when unknown.
public sealed record HelperSystem(string Id, string Name, string Note, string From, string File, long Bytes) : HelperEvent;
public sealed record HelperSystems(IReadOnlyList<HelperSystem> Systems) : HelperEvent;

// listings: every system of the signed Bootables catalog that the helper builds.
public sealed record HelperListings(IReadOnlyList<Listing> Listings) : HelperEvent;
// moves: the Move catalog joined with the signed Bootables catalog. Only what
// the Move list shows and matches by is read. Listed is null when there is no
// listing for the system.
public sealed record HelperListed(string DisplayName, string Logo, string LogoDark, string Color, bool Preview);
public sealed record HelperMove(string Id, string Listing, string WindowsImageRef, HelperListed? Listed);
public sealed record HelperMoves(IReadOnlyList<HelperMove> Moves) : HelperEvent;

public static class HelperEventParser
{
    // One line of the events stream. Null for a blank or malformed line, a
    // line that is not an object, and an unknown event.
    public static HelperEvent? Parse(string line)
    {
        if (string.IsNullOrWhiteSpace(line)) return null;
        JsonDocument document;
        try { document = JsonDocument.Parse(line); }
        catch (JsonException) { return null; }
        using (document)
        {
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return null;
            return Text(root, "event") switch
            {
                "progress" => new HelperProgress(Text(root, "phase"), Number(root, "current"), Number(root, "total"), Text(root, "unit"), Text(root, "message")),
                "log" => new HelperLog(Text(root, "level"), Text(root, "message")),
                "error" => new HelperError(Text(root, "kind"), Text(root, "message")),
                "done" => new HelperDone(Optional(root, "path"), Optional(root, "device"), Number(root, "bytes"), Optional(root, "sha256"), Optional(root, "manifest"),
                    root.TryGetProperty("verified", out var verified) && verified.ValueKind is JsonValueKind.True or JsonValueKind.False ? verified.GetBoolean() : null),
                "drives" => new HelperDrives(Objects(root, "drives").Select(Drive).Where(drive => drive.Id.Length != 0).ToArray()),
                "catalog" => new HelperCatalog(Text(root, "snapshotDigest"), Text(root, "defaultTarget"),
                    Objects(root, "desktops").Select(Label).Where(label => label.Id.Length != 0).ToArray(),
                    Objects(root, "bases").Select(Label).Where(label => label.Id.Length != 0).ToArray(),
                    Objects(root, "targets").Select(Target).Where(target => target.Id.Length != 0).ToArray(),
                    Objects(root, "withheld").Select(target => new WithheldTarget(Text(target, "id"), Text(target, "note"))).ToArray(), Text(root, "generatedAt")),
                "signature" => new HelperSignature(Text(root, "image"), Text(root, "signedBy"), Text(root, "method"), Text(root, "keyPath"), Text(root, "platformDigest"), Flag(root, "installer")),
                "bootables" => new HelperBootables(Text(root, "listing"), Text(root, "name"), Text(root, "variant"), Text(root, "displayName"), Text(root, "image"), Text(root, "digest"), Flag(root, "installer")),
                "system" => OtherSystem(root),
                "systems" => new HelperSystems(Objects(root, "systems").Select(OtherSystem).Where(system => system.Id.Length != 0).ToArray()),
                "listings" => new HelperListings(Objects(root, "listings").Select(ListedSystem).Where(listing => listing.Id.Length != 0).ToArray()),
                "moves" => root.TryGetProperty("moves", out var moves) && moves.ValueKind == JsonValueKind.Array
                    ? new HelperMoves(Objects(root, "moves").Select(Move).Where(move => move.Id.Length != 0).ToArray())
                    : null,
                "version" => new HelperVersion(Text(root, "helper"), Text(root, "engine"), (int)Math.Clamp(Number(root, "protocol"), 0, int.MaxValue)),
                _ => null,
            };
        }
    }

    private static HelperDrive Drive(JsonElement drive) => new(Text(drive, "id"), Text(drive, "path"), Text(drive, "name"), Number(drive, "sizeBytes"), Text(drive, "bus"),
        Flag(drive, "removable"),
        drive.TryGetProperty("mounted", out var mounted) && mounted.ValueKind == JsonValueKind.Array
            ? mounted.EnumerateArray().Where(item => item.ValueKind == JsonValueKind.String).Select(item => item.GetString()!).ToArray()
            : Array.Empty<string>(),
        Flag(drive, "systemDisk"));

    private static HelperMove Move(JsonElement move) => new(Text(move, "id"), Text(move, "listing"),
        Text(Object(Object(move, "platforms"), "windows-x86_64"), "imageRef"),
        Object(move, "listed") is { ValueKind: JsonValueKind.Object } listed
            ? new HelperListed(Text(listed, "displayName"), Text(listed, "logo"), Text(listed, "logoDark"), Text(listed, "color"), Flag(listed, "preview"))
            : null);

    // The object of that name, or an empty element.
    private static JsonElement Object(JsonElement parent, string name) =>
        parent.ValueKind == JsonValueKind.Object && parent.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Object ? value : default;

    private static HelperSystem OtherSystem(JsonElement system) => new(Text(system, "id"), Optional(system, "name") is { Length: > 0 } name ? name : Text(system, "id"),
        Text(system, "note"), Text(system, "from"), Text(system, "file"), Math.Max(0, Number(system, "bytes")));

    private static Listing ListedSystem(JsonElement listing) => new(Text(listing, "listing"), Text(listing, "name"), Text(listing, "variant"),
        Text(listing, "displayName"), Text(listing, "summary"), Text(listing, "variantNote"), Text(listing, "desktop"), Text(listing, "desktopName"),
        Text(listing, "base"), Text(listing, "family"), Text(listing, "familyName"), Text(listing, "familySummary"),
        Flag(listing, "experimental"), Flag(listing, "recommended"), Text(listing, "logo"), Text(listing, "logoDark"), Text(listing, "color"),
        listing.TryGetProperty("architectures", out var found) && found.ValueKind == JsonValueKind.Array
            ? found.EnumerateArray().Where(item => item.ValueKind == JsonValueKind.String).Select(item => item.GetString()!).ToArray() : null);

    private static CatalogLabel Label(JsonElement label) => new(Text(label, "id"), Text(label, "label"));

    private static CatalogTarget Target(JsonElement target) => new(Text(target, "id"), Text(target, "base"), Text(target, "desktop"), Text(target, "platform"),
        Text(target, "edition"), Text(target, "hardware"), Text(target, "image"), Number(target, "compressedSize"),
        Text(target, "tested"), Text(target, "testNote"), Text(target, "variant"));

    private static IEnumerable<JsonElement> Objects(JsonElement parent, string name) =>
        parent.TryGetProperty(name, out var array) && array.ValueKind == JsonValueKind.Array
            ? array.EnumerateArray().Where(item => item.ValueKind == JsonValueKind.Object).ToArray()
            : Array.Empty<JsonElement>();

    private static string Text(JsonElement parent, string name) => Optional(parent, name) ?? "";

    private static string? Optional(JsonElement parent, string name) =>
        parent.ValueKind == JsonValueKind.Object && parent.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String ? value.GetString() : null;

    private static long Number(JsonElement parent, string name) =>
        parent.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Number && value.TryGetInt64(out long number) ? number : 0;

    private static bool Flag(JsonElement parent, string name) =>
        parent.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.True;
}
