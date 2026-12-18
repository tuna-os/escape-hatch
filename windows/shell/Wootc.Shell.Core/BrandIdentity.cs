using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// Whose name and mark the window wears.
//
// A brand that names its own catalog (brand.json "catalog") is one vendor's
// installer, such as the Bluefin build: it wears that vendor's name, mark and
// palette on every screen.
//
// A brand with no catalog of its own offers every system it is given (the
// Escape Hatch and wootc builds). It wears no distribution's name or mark: the
// header names the app and says what it does, and once a person picks a
// system, the header and the title bar take on that system's name. The marks
// shown for systems are monograms drawn from their names; the app ships no
// other project's logo (docs/winui-shell.md, "Vendor-neutral identity").
public static class BrandIdentity
{
    // What a vendor-neutral header says before a system is picked.
    public const string NeutralSubtitle = "Try Linux beside Windows";

    public static bool IsVendorNeutral(Branding brand) => brand.Catalog.Count == 0;

    // The line under the product name.
    public static string Subtitle(Branding brand, ConfigurationImage? picked) =>
        !IsVendorNeutral(brand) ? brand.Name
        : picked is not null && MigrateFlow.ImageTitle(picked) is { Length: > 0 } title ? title
        : NeutralSubtitle;

    // The title bar's subtitle: the picked system, for a vendor-neutral brand.
    public static string TitleBarSubtitle(Branding brand, ConfigurationImage? picked) =>
        IsVendorNeutral(brand) && picked is not null ? MigrateFlow.ImageTitle(picked) : "";

    // The system an install or a done page is about: a vendor's own build
    // says its own name; a vendor-neutral one says the picked system, or the
    // brand's name while no system is known.
    public static string SystemName(Branding brand, ConfigurationImage? image) =>
        IsVendorNeutral(brand) && image is not null && MigrateFlow.ImageTitle(image) is { Length: > 0 } title ? title : brand.Name;

    // A one-character mark for a system: the first letter or digit of its
    // displayed name, upper case. "" when the name has none.
    public static string Monogram(string name)
    {
        foreach (var rune in name.EnumerateRunes())
            if (System.Text.Rune.IsLetterOrDigit(rune)) return System.Text.Rune.ToUpperInvariant(rune).ToString();
        return "";
    }

    public static string Monogram(ConfigurationImage image) => Monogram(MigrateFlow.ImageTitle(image));
}
