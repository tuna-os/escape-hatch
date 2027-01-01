using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class HelpRequestTests
{
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS", Catalog = ["fixture"] };
    private const string Private = @"C:\Users\alice\AppData\secret-token ALICE-LAPTOP ghcr.io/example/private:latest";

    private static InstallProgress Failed(string? error, string[]? changes = null)
    {
        var progress = new InstallProgress(InstallProgressTests.Catalogue());
        var first = InstallProgressTests.Catalogue()[1].Id;
        progress.Apply(new ProgressEvent { PhaseId = first, Step = first, Message = Private, Percent = 10 });
        progress.Apply(new ProgressEvent { Step = "error", Message = Private, Error = error, HostChanges = changes?.ToList() });
        return progress;
    }

    [Fact]
    public void PrivateValuesStayOutOfTheLinkAndTheText()
    {
        var draft = HelpRequest.Build(Failed(Private), Brand);
        foreach (string secret in new[] { "alice", "ALICE-LAPTOP", "secret-token", "ghcr.io", "AppData" })
        {
            Assert.DoesNotContain(secret, draft.Url, StringComparison.OrdinalIgnoreCase);
            Assert.DoesNotContain(secret, draft.Text, StringComparison.OrdinalIgnoreCase);
            Assert.DoesNotContain(secret, draft.FileText, StringComparison.OrdinalIgnoreCase);
        }
    }

    [Fact]
    public void TheLinkOpensTheFormWithItsFieldsAndStaysUnderTheLimit()
    {
        var brand = new Branding { ProductName = Brand.ProductName, Name = new string('x', 20000), Catalog = ["fixture"] };
        var draft = HelpRequest.Build(Failed("stopped"), brand);
        Assert.StartsWith(HelpRequest.FormUrl, draft.Url, StringComparison.Ordinal);
        Assert.InRange(draft.Url.Length, 1, HelpRequest.UrlLimit - 1);
        var query = new Uri(draft.Url).Query;
        foreach (string id in new[] { "stopped", "app-said", "old-starts", "old-system", "new-system" })
            Assert.Contains($"&{id}=", query, StringComparison.Ordinal);
    }

    [Fact]
    public void WithoutAReportOfTheFailureSafetyIsNotClaimed()
    {
        var unknown = HelpRequest.Build(Failed(null), Brand);
        Assert.DoesNotContain(InstallProgressText.NothingOutsideChanged, unknown.Text, StringComparison.Ordinal);
        Assert.DoesNotContain(InstallProgressText.FilesUnharmed, unknown.Text, StringComparison.Ordinal);
        Assert.Contains(HelpRequest.SafetyUnknown, unknown.Text, StringComparison.Ordinal);
        Assert.Equal(HelpRequest.SafetyUnknown, HelpRequest.Safety(Failed(null)));
    }

    [Fact]
    public void AReportedFailureUsesWhatTheAppAlreadySays()
    {
        var progress = Failed("stopped", [InstallProgressText.DiskChange]);
        Assert.Equal(InstallProgressText.ErrorCalm(progress.HostChanges), HelpRequest.Safety(progress));
        Assert.DoesNotContain(InstallProgressText.NothingOutsideChanged, HelpRequest.Build(progress, Brand).Text, StringComparison.Ordinal);
    }
}
