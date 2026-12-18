using System.Text;
using System.Text.Json;
using Wootc.Shell.Core;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class ImageLookTests
{
    private const string Pinned = "https://raw.githubusercontent.com/example/project/0123456789abcdef0123456789abcdef01234567/";

    private static ConfigurationImage Image(string logo = "", string logoDark = "", string color = "") =>
        new("example", "Example", "ghcr.io/example/example:stable", "green", true, "", false, "", true,
            Logo: logo, LogoDark: logoDark, Color: color);

    private static string Repository
    {
        get
        {
            for (var directory = new DirectoryInfo(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
                if (File.Exists(Path.Combine(directory.FullName, "shell", "global.json"))) return directory.FullName;
            throw new InvalidOperationException("Repository root not found");
        }
    }

    [Fact]
    public void TheDarkLogoIsUsedOnlyOnADarkGround()
    {
        var image = Image(Pinned + "logo-black.png", Pinned + "logo-white.png");
        Assert.EndsWith("logo-black.png", ImageLook.LogoFor(image, dark: false)!.AbsolutePath);
        Assert.EndsWith("logo-white.png", ImageLook.LogoFor(image, dark: true)!.AbsolutePath);
        Assert.EndsWith("logo.svg", ImageLook.LogoFor(Image(Pinned + "logo.svg"), dark: true)!.AbsolutePath);
        Assert.Null(ImageLook.LogoFor(Image(), dark: false));
    }

    [Theory]
    [InlineData("http://raw.githubusercontent.com/example/project/main/logo.svg")]
    [InlineData("https://example.com/logo.svg")]
    [InlineData("https://raw.githubusercontent.com/example/project/main/logo.svg?token=1")]
    [InlineData("https://raw.githubusercontent.com/example/project/main/logo.gif")]
    [InlineData("https://raw.githubusercontent.com:8443/example/project/main/logo.svg")]
    [InlineData("file:///C:/logo.svg")]
    [InlineData("not a link")]
    public void ALinkThatIsNotAPlainHttpsLogoIsNotLoaded(string link) => Assert.Null(ImageLook.SafeLogo(link));

    [Fact]
    public void OnlyAPngOrAPlainSvgIsDrawn()
    {
        var png = new Uri(Pinned + "logo.png");
        var svg = new Uri(Pinned + "logo.svg");
        byte[] signature = { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0 };
        Assert.True(ImageLook.LooksLikeLogo(png, signature));
        Assert.False(ImageLook.LooksLikeLogo(png, Encoding.UTF8.GetBytes("<html>")));
        Assert.True(ImageLook.LooksLikeLogo(svg, Encoding.UTF8.GetBytes("<svg xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M0 0h1v1z\"/></svg>")));
        foreach (string bad in new[]
        {
            "<svg><script>alert(1)</script></svg>",
            "<svg onload=\"alert(1)\"></svg>",
            "<svg><foreignObject /></svg>",
            "<svg><image href=\"https://tracker.example/x.png\" /></svg>",
            "<html>not a logo</html>",
        })
            Assert.False(ImageLook.LooksLikeLogo(svg, Encoding.UTF8.GetBytes(bad)), bad);
        Assert.False(ImageLook.LooksLikeLogo(svg, new byte[ImageLook.MaximumLogoBytes + 1]));
    }

    [Theory]
    [InlineData("")]
    [InlineData("blue")]
    [InlineData("#12345")]
    public void AListingWithNoUsableColourKeepsTheWindowsAccent(string color) => Assert.Null(ImageLook.ColorOf(Image(color: color)));

    [Theory]
    [InlineData("#3550ec")]
    [InlineData("#ffff00")]
    [InlineData("#ffffff")]
    [InlineData("#000000")]
    [InlineData("#0da6f2")]
    [InlineData("#8f05e0")]
    public void TheAccentLabelReadsInBothThemes(string color)
    {
        foreach (bool dark in new[] { false, true })
        {
            var accent = ImageLook.AccentFor(BrandColor.Parse(color), dark);
            Assert.True(BrandColor.Contrast(accent.Fill, accent.Label) >= BrandTheme.BodyContrast, $"{color} dark={dark}");
            Assert.True(BrandColor.Contrast(accent.PointerOver, accent.Label) >= BrandTheme.BodyContrast, $"{color} dark={dark}");
            Assert.True(BrandColor.Contrast(accent.Pressed, accent.Label) >= BrandTheme.BodyContrast, $"{color} dark={dark}");
        }
    }

    [Fact]
    public void AColourThatAlreadyReadsIsKept()
    {
        var navy = BrandColor.Parse("#1a237e");
        Assert.Equal(navy, ImageLook.AccentFor(navy, dark: false).Fill);
    }

    // Every logo and colour the shipped catalog carries is one the window can use.
    [Fact]
    public void EveryCatalogLogoAndColourIsUsable()
    {
        using var catalog = JsonDocument.Parse(File.ReadAllText(Path.Combine(Repository, "app", "data", "images.json")));
        int withLogo = 0;
        foreach (var image in catalog.RootElement.EnumerateArray())
        {
            string id = image.GetProperty("id").GetString()!;
            foreach (string field in new[] { "logo", "logoDark" })
                if (image.TryGetProperty(field, out var link))
                {
                    Assert.True(ImageLook.SafeLogo(link.GetString()!) is not null, $"{id} {field}");
                    withLogo++;
                }
            if (image.TryGetProperty("color", out var color))
                Assert.NotNull(ImageLook.ColorOf(Image(color: color.GetString()!)));
        }
        Assert.True(withLogo > 0, "No catalog image has a logo");
    }
}
