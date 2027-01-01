using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// The system page of the writer's Bootables list (#945): its colours and its
// labelled facts, as macos/.../Views/SystemPickerView.swift shows them.
public sealed class MediaWriterSystemPageTests
{
    private static readonly BrandColor White = new(255, 255, 255);
    // The link's ground is the window's card while the pointer is over the
    // link: WinUI's card and subtle fills over #f3f3f3 and #202020.
    private static readonly BrandColor LightSurface = new(240, 240, 240);
    private static readonly BrandColor DarkSurface = new(53, 53, 53);

    [Theory]
    [InlineData("#3550ec")]
    [InlineData("#4a89a8")]
    [InlineData("#fff200")]
    [InlineData("#000000")]
    [InlineData("#ffffff")]
    public void ASystemsColourStaysReadableInBothThemes(string color)
    {
        foreach (bool dark in new[] { false, true })
        {
            var look = ImageLook.PageLook(color, dark, highContrast: false)!.Value;
            Assert.True(BrandColor.Contrast(look.Link, dark ? DarkSurface : LightSurface) >= BrandTheme.BodyContrast, $"link {color} dark={dark}");
            Assert.True(BrandColor.Contrast(look.Button.Fill, look.Button.Label) >= BrandTheme.BodyContrast, $"button {color} dark={dark}");
        }
    }

    [Theory]
    [InlineData("", false)]
    [InlineData("blue", false)]
    [InlineData("#12345", false)]
    [InlineData("#3550ec", true)]
    public void NoColourIsAppliedWhenItIsMissingRefusedOrInHighContrast(string color, bool highContrast)
    {
        Assert.Null(ImageLook.PageLook(color, dark: false, highContrast));
        Assert.Null(ImageLook.PageLook(color, dark: true, highContrast));
    }

    // As on the Mac: a system with no usable colour has a grey tile, not a
    // bare letter. High contrast keeps the window's colours.
    [Theory]
    [InlineData("#6841ea")]
    [InlineData("#ffff00")]
    [InlineData("")]
    [InlineData("blue")]
    public void EveryLetterHasATileThatItReadsOn(string color)
    {
        Assert.True(BrandColor.Contrast(ImageLook.LetterTile(color, highContrast: false)!.Value, White) >= BrandTheme.BodyContrast);
        Assert.Null(ImageLook.LetterTile(color, highContrast: true));
    }

    [Fact]
    public void ThePageNamesTheComputerTheDesktopAndTheBase()
    {
        var listing = new Listing("a/x", "X", "", "X", "", "", "kde", "KDE Plasma", "Fedora 44", "f", "F", "", false, false, "", "", "");
        var facts = MediaWriterText.PageFacts(listing);
        Assert.Equal([MediaWriterText.ComputerTypeLabel, MediaWriterText.DesktopLabel, MediaWriterText.BaseLabel], facts.Select(fact => fact.Label));
        Assert.Equal([MediaWriterText.IntelOrAmdComputer, listing.DesktopName, listing.Base], facts.Select(fact => fact.Value));
        var arm = MediaWriterText.PageFacts(listing with { Architectures = ["arm64"] });
        Assert.Equal(MediaWriterText.ArmComputer, arm[0].Value);
        // With both builds the page has a choice in place of this fact.
        var both = MediaWriterText.PageFacts(listing with { Architectures = ["arm64", "amd64"] });
        Assert.Equal([MediaWriterText.DesktopLabel, MediaWriterText.BaseLabel], both.Select(fact => fact.Label));
    }
}
