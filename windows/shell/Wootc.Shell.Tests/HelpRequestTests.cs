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

    private static StartupSnapshot Snapshot(string lifecycle, string? phaseId = null, string? verdictPhaseId = null, string? stoppedAt = null) =>
        new(new InstallStatus { Existing = true },
            new RecoveryVerdict { Verdict = "failed", PhaseId = verdictPhaseId, Title = Private, Message = Private, Details = Private, LogTail = [Private] },
            new LifecycleState { State = lifecycle, PhaseId = phaseId, Error = Private },
            new InstallRecoverySummary { Class = "resumable", StoppedAtStep = stoppedAt ?? "", Title = Private, Message = Private });

    // The real catalogue has the same text for an installer step's id and its label.
    private const string RealStep = "Downloading Linux";
    private static string? Known(string id) => id == RealStep ? RealStep : null;

    private static async Task<MaintenanceGate> FailedGate(string action, Action<MaintenanceGateTests.FakeMaintenanceSession>? configure = null)
    {
        var connector = new MaintenanceGateTests.FakeConnector
        {
            Configure = session => { session.ConfirmFailure = new InvalidDataException(Private); configure?.Invoke(session); },
        };
        var gate = new MaintenanceGate(connector, "fixture-brand");
        await gate.OpenAsync();
        await gate.PrepareAsync(new NativeMaintenancePlan { Action = action });
        await gate.ConfirmAsync();
        Assert.Equal(MaintenanceGateState.Failed, gate.State);
        return gate;
    }

    [Fact]
    public async Task MaintenanceHelpIsOfferedOnlyAfterAStop()
    {
        await using var failed = await FailedGate(MaintenanceActions.Uninstall);
        Assert.True(HelpRequest.OfferedOnMaintenance(StartupRoute.Recovery, Snapshot("staged"), null));
        Assert.True(HelpRequest.OfferedOnMaintenance(StartupRoute.Interrupted, Snapshot("staged"), null));
        Assert.True(HelpRequest.OfferedOnMaintenance(StartupRoute.Manage, Snapshot("failed"), null));
        Assert.True(HelpRequest.OfferedOnMaintenance(StartupRoute.Manage, Snapshot("deployed"), failed));
        Assert.False(HelpRequest.OfferedOnMaintenance(StartupRoute.Manage, Snapshot("deployed"), null));
        Assert.False(HelpRequest.OfferedOnMaintenance(StartupRoute.Progress, Snapshot("failed"), failed));
        Assert.False(HelpRequest.OfferedOnMaintenance(StartupRoute.Recovery, null, null));
        // No snapshot: the page has nothing to show help for, and the builder does not throw.
        Assert.False(HelpRequest.OfferedOnMaintenance(StartupRoute.Manage, null, failed));
        Assert.Null(HelpRequest.BuildMaintenance(StartupRoute.Manage, null, failed, Brand, Known));
        Assert.Null(HelpRequest.BuildMaintenance(StartupRoute.Manage, Snapshot("deployed"), null, Brand, Known));
    }

    [Theory]
    [InlineData(StartupRoute.Recovery)]
    [InlineData(StartupRoute.Interrupted)]
    [InlineData(StartupRoute.Manage)]
    public void MaintenanceDraftHoldsNothingTheEngineSaid(StartupRoute route)
    {
        var draft = HelpRequest.BuildMaintenance(route, Snapshot("failed", RealStep), null, Brand, Known)!;
        Assert.Contains(RealStep, draft.Text, StringComparison.Ordinal);
        foreach (string secret in new[] { "alice", "ALICE-LAPTOP", "secret-token", "ghcr.io", "AppData" })
        {
            Assert.DoesNotContain(secret, draft.Url, StringComparison.OrdinalIgnoreCase);
            Assert.DoesNotContain(secret, draft.FileText, StringComparison.OrdinalIgnoreCase);
        }
        Assert.Contains(HelpRequest.ReportGuidance, draft.Text, StringComparison.Ordinal);
        Assert.Equal(route == StartupRoute.Recovery, draft.Text.Contains(MaintenanceText.Safe, StringComparison.Ordinal));
    }

    [Theory]
    [InlineData("Downloading your Linux system")]
    [InlineData("fisherman")]
    [InlineData("firstboot-evidence")]
    public void TheShippedCatalogueNamesEveryOwnersSteps(string id)
    {
        var snapshot = new StartupSnapshot(new InstallStatus(), null, new LifecycleState { State = "failed", PhaseId = id }, null);
        var label = StepLabels.Find(id);
        Assert.NotNull(label);
        Assert.NotEmpty(label);
        Assert.Contains(label, HelpRequest.BuildMaintenance(StartupRoute.Recovery, snapshot, null, Brand, StepLabels.Find)!.Text, StringComparison.Ordinal);
        Assert.Null(StepLabels.Find("not-a-step"));
    }

    [Theory]
    [InlineData("failed-phase")]
    [InlineData("verdict")]
    [InlineData("interrupted")]
    public void TheStepComesFromTheRunTheVerdictOrTheInterruptedSummary(string source)
    {
        var (route, snapshot) = source switch
        {
            "failed-phase" => (StartupRoute.Manage, new StartupSnapshot(new InstallStatus(), null, new LifecycleState { State = "failed", PhaseId = "", Phase = RealStep }, null)),
            "verdict" => (StartupRoute.Recovery, Snapshot("deploying", verdictPhaseId: RealStep)),
            _ => (StartupRoute.Interrupted, Snapshot("deploying", stoppedAt: RealStep)),
        };
        Assert.Contains(RealStep, HelpRequest.BuildMaintenance(route, snapshot, null, Brand, Known)!.Text, StringComparison.Ordinal);
    }

    [Fact]
    public void AnUnknownStepIsNotNamedAndTheLinkStaysUnderTheLimit()
    {
        var brand = new Branding { ProductName = Brand.ProductName, Name = new string('x', 20000), Catalog = ["fixture"] };
        var draft = HelpRequest.BuildMaintenance(StartupRoute.Recovery, Snapshot("failed", "installer.synthetic"), null, brand, Known)!;
        Assert.DoesNotContain("installer.synthetic", draft.Text, StringComparison.Ordinal);
        Assert.StartsWith(HelpRequest.FormUrl, draft.Url, StringComparison.Ordinal);
        Assert.InRange(draft.Url.Length, 1, HelpRequest.UrlLimit - 1);
        var query = new Uri(draft.Url).Query;
        foreach (string id in new[] { "stopped", "app-said", "old-starts", "old-system", "new-system" })
            Assert.Contains($"&{id}=", query, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData(MaintenanceActions.Uninstall)]
    [InlineData(MaintenanceActions.RepairBoot)]
    [InlineData(MaintenanceActions.MoveLinux)]
    public async Task AFailedActionIsNotReportedAsAStoppedInstallation(string action)
    {
        await using var gate = await FailedGate(action);
        var draft = HelpRequest.BuildMaintenance(StartupRoute.Manage, Snapshot("deployed", RealStep), gate, Brand, Known)!;
        Assert.DoesNotContain(MaintenanceText.RecoveryTitle(null, Brand), draft.Text, StringComparison.Ordinal);
        Assert.DoesNotContain("installation stopped", draft.Text, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain(RealStep, draft.Text, StringComparison.Ordinal);
        Assert.Contains(HelpRequest.ActionSentence(action), draft.Text, StringComparison.Ordinal);
        Assert.DoesNotContain("alice", draft.Url, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("secret-token", draft.Text, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TheBootCheckAddsOnlyTheAppsOwnSentence()
    {
        await using var gate = await FailedGate(MaintenanceActions.RepairBoot, session => session.Boot = new BootRepairReport
        {
            BootState = "windows-only", Findings = [Private], Refusals = [Private],
        });
        Assert.NotNull(gate.Boot);
        var draft = HelpRequest.BuildMaintenance(StartupRoute.Manage, Snapshot("deployed"), gate, Brand, Known)!;
        Assert.Contains(MaintenanceText.BootState("windows-only", Brand), draft.Text, StringComparison.Ordinal);
        foreach (string secret in new[] { "alice", "ALICE-LAPTOP", "secret-token", "ghcr.io", "AppData" })
        {
            Assert.DoesNotContain(secret, draft.Text, StringComparison.OrdinalIgnoreCase);
            Assert.DoesNotContain(secret, draft.Url, StringComparison.OrdinalIgnoreCase);
        }
    }
}
