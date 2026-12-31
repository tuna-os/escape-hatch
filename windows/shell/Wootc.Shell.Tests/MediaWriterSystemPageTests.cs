using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// The system page of the writer's Bootables list (#945): its colours and its
// labelled facts, as macos/.../Views/SystemPickerView.swift shows them.
public sealed class MediaWriterSystemPageTests
{
    private static readonly BrandColor White = new(255, 255, 255);
    private static readonly BrandColor DarkGround = new(51, 51, 51);

    [Theory]
    [InlineData("#3550ec")]
    [InlineData("#fff200")]
    [InlineData("#000000")]
    [InlineData("#ffffff")]
    public void ASystemsColourStaysReadableInBothThemes(string color)
    {
        foreach (bool dark in new[] { false, true })
        {
            var look = ImageLook.PageLook(color, dark, highContrast: false)!.Value;
            Assert.True(BrandColor.Contrast(look.Link, dark ? DarkGround : White) >= BrandTheme.BodyContrast, $"link {color} dark={dark}");
            Assert.True(BrandColor.Contrast(look.Button.Fill, look.Button.Label) >= BrandTheme.BodyContrast, $"button {color} dark={dark}");
            // The letter on the tile is white in both themes.
            Assert.True(BrandColor.Contrast(look.Tile, White) >= BrandTheme.BodyContrast, $"tile {color} dark={dark}");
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

    [Fact]
    public void ThePageNamesTheComputerTheDesktopAndTheBase()
    {
        var listing = new Listing("a/x", "X", "", "X", "", "", "kde", "KDE Plasma", "Fedora 44", "f", "F", "", false, false, "", "", "");
        var facts = MediaWriterText.PageFacts(listing);
        Assert.Equal([MediaWriterText.ComputerTypeLabel, MediaWriterText.DesktopLabel, MediaWriterText.BaseLabel], facts.Select(fact => fact.Label));
        Assert.Equal([MediaWriterText.IntelOrAmdComputer, listing.DesktopName, listing.Base], facts.Select(fact => fact.Value));
    }
}
