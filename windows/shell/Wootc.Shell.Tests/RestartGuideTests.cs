using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class RestartGuideTests
{
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS" };

    [Fact]
    public void TheGuideAnswersTheThreeQuestionsAboutTheRestart()
    {
        var guide = RestartGuide.For(Brand);
        Assert.NotEmpty(guide.Title);
        Assert.Equal(new[] { "RestartSee", "RestartWindows", "RestartMissing" }, guide.Sections.Select(section => section.Id).ToArray());
        Assert.All(guide.Sections, section => { Assert.NotEmpty(section.Heading); Assert.NotEmpty(section.Text); });
        // The way on when Linux does not appear is the app, under its own name.
        Assert.Contains(Brand.ProductName, guide.Sections[2].Text, StringComparison.Ordinal);
    }

    [Fact]
    public void TheWayBackToWindowsFollowsTheSwitchMode()
    {
        var trying = RestartGuide.For(Brand);
        var keeping = RestartGuide.For(Brand, switchKeep: true);
        Assert.Equal(trying.Sections.Select(section => section.Id).ToArray(), keeping.Sections.Select(section => section.Id).ToArray());
        Assert.NotEqual(trying.Sections[1].Text, keeping.Sections[1].Text);
        // Linux becomes the default with this choice.
        Assert.DoesNotContain("Windows stays", keeping.Sections[1].Text, StringComparison.Ordinal);
    }
}
