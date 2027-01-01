using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class RecoverySheetTests
{
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS", Catalog = ["fixture"] };
    private static readonly DateOnly Day = new(2027, 1, 2);
    private static readonly ConfigurationImage Enrolling = new("id", "Enrolling System", "ref", "green", true, "", true, "fixture-password", false);
    private static readonly ConfigurationImage Plain = Enrolling with { RequiresMokEnrollment = false, MokEnrollment = "" };

    [Fact]
    public void TheSheetNamesTheAppTheDateTheButtonsAndWhereToGetHelp()
    {
        string sheet = RecoverySheet.Text(Brand, Day);
        foreach (string expected in new[]
        {
            Brand.ProductName, Brand.Name, "2027-01-02", "Windows Boot Manager", RecoverySheet.SupportUrl,
            MaintenanceText.Continue, MaintenanceScreen.ReadDetails, MaintenanceText.RestartInto(Brand),
            MaintenanceText.Uninstall(Brand), MaintenanceText.KeepWindows, MaintenanceText.Reinstall,
        })
            Assert.Contains(expected, sheet, StringComparison.Ordinal);
        // Printable text: Windows line ends, and lines that fit on paper.
        Assert.DoesNotContain("\n", sheet.Replace("\r\n", ""), StringComparison.Ordinal);
        Assert.All(sheet.Split("\r\n"), line => Assert.True(line.Length <= RecoverySheet.Width || !line.Trim().Contains(' '), line));
    }

    [Fact]
    public void AVendorNeutralSheetNamesTheButtonsAsTheManagePageDoes()
    {
        var neutral = new Branding { ProductName = "Fixture Installer", Name = "Fixture OS" };
        Assert.Contains(MaintenanceText.RestartInto(BrandIdentity.ForScreens(neutral, null)), RecoverySheet.Text(neutral, Day), StringComparison.Ordinal);
    }

    [Fact]
    public void TheBlueScreenStepsAreThereOnlyForAnImageThatAsksForThem()
    {
        var guide = MokGuide.For(Enrolling, Brand)!;
        // Wrapping can break a sentence: compare with the words on one line.
        static string Flat(string text) => string.Join(' ', text.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries));
        string with = Flat(RecoverySheet.Text(Brand, Day, Enrolling));
        Assert.Contains(guide.Password, with, StringComparison.Ordinal);
        Assert.Contains(MokGuide.ShortUrl, with, StringComparison.Ordinal);
        Assert.All(guide.Steps, step => Assert.Contains(Flat(step.Keys), with, StringComparison.Ordinal));
        foreach (var image in new[] { null, Plain })
        {
            string without = Flat(RecoverySheet.Text(Brand, Day, image));
            Assert.DoesNotContain(guide.Password, without, StringComparison.Ordinal);
            Assert.DoesNotContain(MokGuide.ShortUrl, without, StringComparison.Ordinal);
        }
    }

    [Fact]
    public void TheSheetFollowsTheSwitchMode() =>
        Assert.NotEqual(RecoverySheet.Text(Brand, Day), RecoverySheet.Text(Brand, Day, switchKeep: true));

    [Fact]
    public async Task SavingWritesTheChosenFile()
    {
        var written = new List<(string Path, string Text)>();
        var result = await RecoverySheet.SaveAsync("words", Day,
            name => Task.FromResult<string?>(Path.Combine("chosen", name)),
            (path, text) => { written.Add((path, text)); return Task.CompletedTask; });
        Assert.Equal((Path.Combine("chosen", RecoverySheet.FileName(Day)), "words"), Assert.Single(written));
        Assert.True(result is { Saved: true });
        Assert.EndsWith(".txt", RecoverySheet.FileName(Day), StringComparison.Ordinal);
    }

    [Fact]
    public async Task CancelWritesNothingAndSaysNothing()
    {
        var result = await RecoverySheet.SaveAsync("words", Day, _ => Task.FromResult<string?>(null),
            (_, _) => throw new InvalidOperationException("written after Cancel"));
        Assert.Null(result);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AFailedDialogOrWriteShowsAMessage(bool dialogFails)
    {
        var result = await RecoverySheet.SaveAsync("words", Day,
            _ => dialogFails ? throw new InvalidOperationException("no dialog") : Task.FromResult<string?>("file.txt"),
            (_, _) => throw new IOException("disk full"));
        Assert.True(result is { Saved: false });
        Assert.NotEmpty(result!.Message);
    }
}
