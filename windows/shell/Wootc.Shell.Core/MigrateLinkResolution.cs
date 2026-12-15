using Wootc.Shell.Core.MediaWriter;

namespace Wootc.Shell.Core;

// Which offered image a migrate link names, and the exact ref the install
// pulls for it. An entry id names the image; an OCI ref names the image
// whose ref it is. A digest pin (from `digest=` or from a `@sha256:` ref)
// names the same image by its repository, and the install then pulls the
// pinned digest instead of the tag. A ref that names no offered image is
// refused: the catalog, not the link, decides what this PC may move to.
// Mirrors the Linux app's `migrate.resolve_linked_image`.
public static class MigrateLinkResolution
{
    public static (ConfigurationImage Image, string EffectiveRef)? Resolve(MigrateRequest link, IReadOnlyList<ConfigurationImage> images)
    {
        foreach (var image in images)
        {
            if (image.Id == link.Image)
            {
                string pin = Pin(link.Digest);
                if (pin.Length != 0 && OciParts(image.ImageRef) is { } parts)
                    return (image, $"{parts.Host}{parts.Path}@sha256:{pin}");
                return (image, image.ImageRef);
            }
            if (OciParts(link.Image) is not { } linkParts || OciParts(image.ImageRef) is not { } imageParts) continue;
            if ((linkParts.Host, linkParts.Path) != (imageParts.Host, imageParts.Path)) continue;
            string pinForRef = link.Digest.Length != 0 ? Pin(link.Digest) : linkParts.Digest;
            if (linkParts.Tag.Length != 0 && linkParts.Tag != imageParts.Tag && pinForRef.Length == 0) continue;
            if (pinForRef.Length != 0) return (image, $"{linkParts.Host}{linkParts.Path}@sha256:{pinForRef}");
            return (image, image.ImageRef);
        }
        return null;
    }

    // The bare hex of a "sha256:…" digest pin, or "" when there is none.
    private static string Pin(string digest) =>
        digest.StartsWith("sha256:", StringComparison.Ordinal) ? digest["sha256:".Length..] : "";

    // (host, path, tag, digest) of an OCI ref, or null when it has no such
    // shape. Exactly one of tag and digest is set.
    public static (string Host, string Path, string Tag, string Digest)? OciParts(string reference)
    {
        string rest = reference;
        string digest = "";
        int at = rest.IndexOf('@');
        if (at >= 0)
        {
            string after = rest[(at + 1)..];
            if (!after.StartsWith("sha256:", StringComparison.Ordinal) || after.Length != 7 + 64 ||
                !after[7..].All(character => character is >= '0' and <= '9' or >= 'a' and <= 'f' or >= 'A' and <= 'F')) return null;
            digest = after[7..];
            rest = rest[..at];
        }
        string tag = "";
        int slash = rest.LastIndexOf('/');
        int colon = rest.LastIndexOf(':');
        if (slash >= 0 && colon > slash)
        {
            string after = rest[(colon + 1)..];
            if (after.Length == 0 || after.Length > 128 || !IsTagStart(after[0]) ||
                !after.All(character => char.IsAsciiLetterOrDigit(character) || character is '_' or '.' or '-')) return null;
            tag = after;
            rest = rest[..colon];
        }
        if (digest.Length == 0 && tag.Length == 0) return null;
        string[] segments = rest.Split('/');
        if (segments.Length < 2 || segments.Any(segment => segment.Length == 0) ||
            !IsHost(segments[0]) || !segments.Skip(1).All(IsPathSegment)) return null;
        return (segments[0], "/" + string.Join("/", segments.Skip(1)), tag, digest);
    }

    private static bool IsTagStart(char character) =>
        char.IsAsciiLetterOrDigit(character) || character == '_';

    // [a-z0-9.-]+ with an optional :port of 1–5 digits.
    private static bool IsHost(string value)
    {
        string[] parts = value.Split(':');
        if (parts.Length > 2 || parts[0].Length == 0 ||
            !parts[0].All(character => IsLowerAlnum(character) || character is '.' or '-')) return false;
        if (parts.Length == 2)
            return parts[1].Length is >= 1 and <= 5 && parts[1].All(character => character is >= '0' and <= '9');
        return true;
    }

    // [a-z0-9]+(?:[._-][a-z0-9]+)* — one path segment of a registry ref.
    private static bool IsPathSegment(string part)
    {
        if (part.Length == 0 || !IsLowerAlnum(part[0])) return false;
        bool afterSeparator = false;
        foreach (char character in part.Skip(1))
        {
            if (IsLowerAlnum(character))
            {
                afterSeparator = false;
                continue;
            }
            if (character is '.' or '_' or '-' && !afterSeparator)
            {
                afterSeparator = true;
                continue;
            }
            return false;
        }
        return !afterSeparator;
    }

    private static bool IsLowerAlnum(char character) =>
        character is >= 'a' and <= 'z' or >= '0' and <= '9';
}
