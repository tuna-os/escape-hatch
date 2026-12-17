using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

// The MOK guide (#248): shown, with its pictures and the image's own
// password, only for an image whose catalog entry has mokEnroll; Restart now
// waits for "I'm ready" only then. The phone page carries the same pictures.
public sealed class MokGuideTests
{
    private static readonly Branding Brand = new() { ProductName = "@PRODUCT@", Name = "@DISTRO@" };
    private static readonly ConfigurationImage Mok = new("id", "@NAME@", "ref", "green", true, "", true, "@MOK@", false);
    private static readonly ConfigurationImage Plain = Mok with { RequiresMokEnrollment = false, MokEnrollment = "" };

    // windows/, found from the test binaries.
    private static string Windows()
    {
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir is not null; dir = dir.Parent)
            if (Directory.Exists(Path.Combine(dir.FullName, "shell", "Wootc.Shell")) && Directory.Exists(Path.Combine(dir.FullName, "pages")))
                return dir.FullName;
        throw new DirectoryNotFoundException("windows/ is not above the test binaries");
    }

    private static string ShellAsset(string name) => Path.Combine(Windows(), "shell", "Wootc.Shell", "Assets", MokGuide.AssetFolder, name);
    private static string PageFile(string name) => Path.Combine(Windows(), "pages", "mok", name);

    [Fact]
    public void OnlyAnImageWithMokEnrollGetsTheGuideAndTheNote()
    {
        Assert.Null(MokGuide.For(null, Brand));
        Assert.Null(MokGuide.For(Plain, Brand));
        Assert.Null(MokGuide.PickerNote(Plain));
        Assert.Null(MokGuide.PickerNote(null));
        Assert.NotNull(MokGuide.For(Mok, Brand));
        Assert.NotNull(MokGuide.PickerNote(Mok));
        Assert.Equal(MigrateFlow.ImageName(Plain), MokGuide.AccessibleName(Plain));
        Assert.StartsWith(MigrateFlow.ImageName(Mok), MokGuide.AccessibleName(Mok));
        Assert.EndsWith(MokGuide.PickerNote(Mok)!, MokGuide.AccessibleName(Mok));
    }

    [Theory]
    [InlineData(false, false, true)]
    [InlineData(false, true, true)]
    [InlineData(true, false, false)]
    [InlineData(true, true, true)]
    public void RestartWaitsForTheAcknowledgementOnlyWithTheGuide(bool mok, bool acknowledged, bool allowed) =>
        Assert.Equal(allowed, MokGuide.RestartAllowed(mok ? Mok : Plain, acknowledged));

    [Fact]
    public void TheGuideShowsTheImagesOwnPasswordAndItsName()
    {
        var guide = MokGuide.For(Mok with { MokEnrollment = "otherpassword" }, Brand)!;
        Assert.Equal("otherpassword", guide.Password);
        Assert.Contains(guide.Steps, step => step.Keys.Contains("otherpassword", StringComparison.Ordinal));
        Assert.Contains("@NAME@", guide.When, StringComparison.Ordinal);
        // An image without a name falls back to the brand.
        Assert.Contains("@DISTRO@", MokGuide.For(Mok with { Name = "" }, Brand)!.When, StringComparison.Ordinal);
        Assert.Contains(MokGuide.ShortUrl, guide.Phone, StringComparison.Ordinal);
    }

    [Fact]
    public void EveryStepHasItsOwnPictureInOrder()
    {
        var guide = MokGuide.For(Mok, Brand)!;
        Assert.Equal(MokGuide.Pictures, guide.Steps.Select(step => step.Picture).ToArray());
        Assert.Equal(guide.Steps.Count, guide.Steps.Select(step => step.Id).Distinct().Count());
        Assert.All(guide.Steps, step => Assert.False(string.IsNullOrWhiteSpace(step.Screen + step.Keys)));
    }

    [Fact]
    public void ThePicturesAreSmallPngsAndThePhonePageHasTheSameOnes()
    {
        long total = 0;
        foreach (string picture in MokGuide.Pictures.Append(MokGuide.QrPicture))
        {
            byte[] bytes = File.ReadAllBytes(ShellAsset(picture));
            Assert.Equal(new byte[] { 0x89, (byte)'P', (byte)'N', (byte)'G' }, bytes[..4]);
            total += bytes.Length;
        }
        Assert.True(total < 300_000, $"The guide pictures are {total} bytes");
        string page = File.ReadAllText(PageFile("index.html"));
        foreach (string picture in MokGuide.Pictures)
            Assert.Contains($"src=\"{picture}\"", page, StringComparison.Ordinal);
        foreach (string file in Directory.GetFiles(Path.Combine(Windows(), "pages", "mok"), "*.png"))
            Assert.Contains($"src=\"{Path.GetFileName(file)}\"", page, StringComparison.Ordinal);
    }

    // The QR code and the short address name the page that the Pages
    // workflow publishes from windows/pages/mok.
    [Fact]
    public void TheAddressesNameThePublishedPage()
    {
        Assert.Equal("https://" + MokGuide.ShortUrl + "/", MokGuide.PageUrl);
        Assert.EndsWith("/mok/", MokGuide.PageUrl, StringComparison.Ordinal);
        Assert.True(File.Exists(PageFile("index.html")));
    }

    [Fact]
    public void TheDriveHintSaysWhatTheDoneScreenShows()
    {
        Assert.Equal("", MokGuide.DriveHint(false, false));
        Assert.Equal("", MokGuide.DriveHint(false, true));
        Assert.StartsWith("mok-guide: shown", MokGuide.DriveHint(true, false), StringComparison.Ordinal);
        Assert.NotEqual(MokGuide.DriveHint(true, false), MokGuide.DriveHint(true, true));
    }
}
