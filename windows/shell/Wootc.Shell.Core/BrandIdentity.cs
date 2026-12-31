using System.Text.Json;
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
// shown for systems are their official logos, loaded from the links in their
// Bootables listings (ImageLook), with a monogram drawn from the name until a
// logo loads or when it cannot; the app ships no other project's logo
// (docs/winui-shell.md, "Vendor-neutral identity").
public static class BrandIdentity
{
    // What a vendor-neutral header says before a system is picked.
    public const string NeutralSubtitle = "Try Linux beside Windows";

    // What it says on the USB writer's screens. The stick may be for another
    // computer, and the system picked for a move is not what goes on it.
    public const string StickSubtitle = "Put a system on a USB stick";

    public static bool IsVendorNeutral(Branding brand) => brand.Catalog.Count == 0;

    // The line under the product name.
    public static string Subtitle(Branding brand, ConfigurationImage? picked, bool makingStick = false) =>
        !IsVendorNeutral(brand) ? brand.Name
        : makingStick ? StickSubtitle
        : picked is not null && MigrateFlow.ImageTitle(picked) is { Length: > 0 } title ? title
        : NeutralSubtitle;

    // The title bar's subtitle: the picked system, for a vendor-neutral brand.
    public static string TitleBarSubtitle(Branding brand, ConfigurationImage? picked, bool makingStick = false) =>
        IsVendorNeutral(brand) && picked is not null && !makingStick ? MigrateFlow.ImageTitle(picked) : "";

    // The system an install or a done page is about: a vendor's own build
    // says its own name; a vendor-neutral one says the picked system, or the
    // brand's name while no system is known.
    public static string SystemName(Branding brand, ConfigurationImage? image) =>
        IsVendorNeutral(brand) && image is not null && MigrateFlow.ImageTitle(image) is { Length: > 0 } title ? title : brand.Name;

    // What a vendor-neutral build calls Linux on screens that may not know
    // which system is installed: the manage page, the virtual machine page
    // and the done page's way back, which names the manage page's button.
    public const string NeutralSystemName = "Linux";

    // The brand that a screen's text is written with. A vendor's own build
    // is unchanged. A vendor-neutral build names the picked system, or
    // "Linux" when the screen does not know it, so no screen calls Bluefin
    // TunaOS. Only screen text uses it: the brand file itself, the engine and
    // the boot menu keep the brand as it is.
    public static Branding ForScreens(Branding brand, ConfigurationImage? image)
    {
        if (!IsVendorNeutral(brand)) return brand;
        var copy = JsonSerializer.Deserialize<Branding>(JsonSerializer.Serialize(brand))!;
        copy.Name = image is not null && MigrateFlow.ImageTitle(image) is { Length: > 0 } title ? title : NeutralSystemName;
        return copy;
    }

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
