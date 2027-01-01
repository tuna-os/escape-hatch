namespace Wootc.Shell.Core;

// How a picked system looks in a vendor-neutral window: its official logo
// and its brand colour, both from its Bootables listing (catalog/README.md,
// "Logos and colours"). The app ships no logo. It loads one from the link,
// and any link that fails these checks, or fails to load, leaves the letter
// tile (BrandIdentity.Monogram) in its place.
public static class ImageLook
{
    // Logo links are https, end in .svg or .png and carry no query: the
    // catalog schema pins them to one commit on raw.githubusercontent.com.
    public const string LogoHost = "raw.githubusercontent.com";
    public const int MaximumLogoBytes = 1024 * 1024;

    // The link to load for this theme: LogoDark on a dark ground when the
    // listing has one, else Logo. Null when there is none or it is not safe.
    public static Uri? LogoFor(ConfigurationImage image, bool dark)
    {
        string link = dark && image.LogoDark.Length != 0 ? image.LogoDark : image.Logo;
        return SafeLogo(link);
    }

    public static Uri? SafeLogo(string link)
    {
        if (string.IsNullOrWhiteSpace(link) || link.Length > 300) return null;
        if (!Uri.TryCreate(link, UriKind.Absolute, out var uri)) return null;
        if (uri.Scheme != Uri.UriSchemeHttps || !uri.IsDefaultPort || uri.Host != LogoHost) return null;
        if (uri.Query.Length != 0 || uri.Fragment.Length != 0 || uri.UserInfo.Length != 0) return null;
        return IsSvg(uri) || IsPng(uri) ? uri : null;
    }

    public static bool IsSvg(Uri logo) => logo.AbsolutePath.EndsWith(".svg", StringComparison.OrdinalIgnoreCase);
    public static bool IsPng(Uri logo) => logo.AbsolutePath.EndsWith(".png", StringComparison.OrdinalIgnoreCase);

    // What a loaded file must look like before the window draws it: a PNG by
    // its signature, an SVG with no script, event handler or outside link.
    public static bool LooksLikeLogo(Uri logo, byte[] body)
    {
        if (body.Length == 0 || body.Length > MaximumLogoBytes) return false;
        if (IsPng(logo))
            return body.Length > 8 && body.AsSpan(0, 8).SequenceEqual(new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A });
        string text;
        try { text = new System.Text.UTF8Encoding(false, true).GetString(body); }
        catch (ArgumentException) { return false; }
        string lower = text.ToLowerInvariant();
        if (!lower.Contains("<svg")) return false;
        foreach (string refused in new[] { "<script", "<foreignobject", "javascript:", "<!entity" })
            if (lower.Contains(refused)) return false;
        if (System.Text.RegularExpressions.Regex.IsMatch(lower, @"\son[a-z]+\s*=")) return false;
        if (System.Text.RegularExpressions.Regex.IsMatch(lower, @"href\s*=\s*[""']\s*(https?:|//|file:)")) return false;
        return true;
    }

    // The listing's brand colour, or null when it has none or it is not #rrggbb.
    public static BrandColor? ColorOf(ConfigurationImage? image) => image is null ? null : ColorOf(image.Color);

    private static BrandColor? ColorOf(string color)
    {
        if (color.Length == 0) return null;
        try { return BrandColor.Parse(color); }
        catch (InvalidDataException) { return null; }
    }

    // The colours of a system's page in the USB writer (#945), or null to keep
    // the window's own: no usable colour, or high contrast. The shades move as
    // in the Mac app (BrandLook.swift), but the link reads on this window's
    // card while the pointer is over it, not on the Mac's white.
    public static PageColors? PageLook(string color, bool dark, bool highContrast)
    {
        if (highContrast || ColorOf(color) is not { } brand) return null;
        var white = new BrandColor(255, 255, 255);
        var black = new BrandColor(0, 0, 0);
        var link = dark ? Readable(brand, new BrandColor(53, 53, 53), white) : Readable(brand, new BrandColor(240, 240, 240), black);
        return new(AccentFor(brand, dark), link);
    }

    // The disc behind a system's letter, in the list and on its page: its
    // colour, or grey as in the Mac app (Brand.swift), dark enough for the
    // white letter. None in high contrast.
    public static BrandColor? LetterTile(string color, bool highContrast) => highContrast ? null
        : Readable(ColorOf(color) ?? new BrandColor(142, 142, 147), new BrandColor(255, 255, 255), new BrandColor(0, 0, 0));

    // The colour, moved toward black or white until it reads on the ground.
    private static BrandColor Readable(BrandColor color, BrandColor ground, BrandColor toward)
    {
        var shade = color;
        for (int step = 1; BrandColor.Contrast(shade, ground) < BrandTheme.BodyContrast && step <= 20; step++)
            shade = Mix(color, toward, step / 20.0);
        return shade;
    }

    // The accent a picked system gives the window, as Windows draws its own
    // accent: a darker shade under white text on a light ground, a lighter
    // shade under black text on a dark ground. The shade moves toward black
    // or white until the label reads at WCAG AA (4.5:1), so a pale yellow or
    // a deep navy stays readable in both themes.
    public static ImageAccent AccentFor(BrandColor color, bool dark)
    {
        var label = dark ? new BrandColor(0, 0, 0) : new BrandColor(255, 255, 255);
        var toward = dark ? new BrandColor(255, 255, 255) : new BrandColor(0, 0, 0);
        var fill = Readable(color, label, toward);
        return new(fill, Mix(fill, toward, 0.1), Mix(fill, toward, 0.2), label);
    }

    public static BrandColor Mix(BrandColor from, BrandColor to, double amount)
    {
        static byte Channel(byte a, byte b, double t) => (byte)Math.Round(a + (b - a) * t);
        amount = Math.Clamp(amount, 0, 1);
        return new(Channel(from.R, to.R, amount), Channel(from.G, to.G, amount), Channel(from.B, to.B, amount));
    }
}

// The Continue button and the screenshots link.
public readonly record struct PageColors(ImageAccent Button, BrandColor Link);

// Fill for the rest, pointer-over and pressed states, and the label on all three.
public readonly record struct ImageAccent(BrandColor Fill, BrandColor PointerOver, BrandColor Pressed, BrandColor Label);
