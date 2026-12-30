using System.Text.RegularExpressions;

namespace Wootc.Shell.Core.MediaWriter;

// An image that a person typed, with the GitHub repository that must have
// signed it: the form of both fields, and whether the helper's answer to
// check-image passes. A port of linux/tunaos_media_writer/custom_image.py and
// of Controller.open_image; keep the two in step. The helper
// (helper/internal/imagesig) decides about the image and its signature, and
// these rules are never wider than its own.
public static class CustomImage
{
    // ghcr.io or quay.io, a lowercase path of two or more parts, maybe a tag.
    // No digest: the helper pins the one that it checked. \z, not $, which
    // would let a final newline through.
    private static readonly Regex ImageForm = new(
        @"^(?<host>ghcr\.io|quay\.io)/(?<path>[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)+)(?::(?<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127}))?\z",
        RegexOptions.CultureInvariant);
    private static readonly Regex Owner = new(@"^[A-Za-z0-9][A-Za-z0-9-]{0,38}\z", RegexOptions.CultureInvariant);
    private static readonly Regex Repository = new(@"^[A-Za-z0-9._-]{1,100}\z", RegexOptions.CultureInvariant);
    // A branch name of one part. ":" would name a key file, which this app
    // does not take.
    private static readonly Regex Branch = new(@"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}\z", RegexOptions.CultureInvariant);

    public static bool IsValidImage(string image) => ImageForm.IsMatch(image);

    // OWNER/NAME or OWNER/NAME@BRANCH.
    public static bool IsValidSigner(string signer)
    {
        string[] parts = signer.Split('@', 2);
        string[] names = parts[0].Split('/', 2);
        if (names.Length != 2 || !Owner.IsMatch(names[0]) || names[0].Contains("--", StringComparison.Ordinal)
            || !Repository.IsMatch(names[1]) || names[1] is "." or "..")
            return false;
        return parts.Length == 1 || (Branch.IsMatch(parts[1]) && !parts[1].Contains("..", StringComparison.Ordinal)
            && !parts[1].EndsWith('.') && !parts[1].EndsWith(".lock", StringComparison.Ordinal));
    }

    // The repository with the image's own name, for ghcr.io/OWNER/NAME. "" for
    // any other image: its name does not say who built it.
    public static string DefaultSigner(string image)
    {
        var match = ImageForm.Match(image);
        if (!match.Success || match.Groups["host"].Value != "ghcr.io") return "";
        string path = match.Groups["path"].Value;
        return IsValidSigner(path) ? path : "";
    }

    // A valid image as the helper reports it: always with a tag.
    public static string FullReference(string image)
    {
        var match = ImageForm.Match(image);
        return !match.Success || match.Groups["tag"].Success ? image : image + ":latest";
    }

    // OWNER/NAME of a signer, without its branch.
    public static string SignerRepository(string signer) => signer.Split('@', 2)[0];

    // Exit 0 alone is not a pass: the event must answer what was asked, for an
    // image and a signer that already have the right form.
    public static bool Accepts(HelperSignature? signature, string image, string signer) =>
        signature is { Method: "keyless" }
        && signature.Image == FullReference(image)
        && string.Equals(signature.SignedBy, SignerRepository(signer), StringComparison.OrdinalIgnoreCase)
        && signature.PlatformDigest.Length != 0;
}
