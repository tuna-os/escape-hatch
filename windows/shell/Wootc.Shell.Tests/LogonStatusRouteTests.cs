using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class LogonStatusRouteTests
{
    private const string Valid = """{"schemaVersion":1,"verdict":"deployed","canContinue":true,"writtenAt":"2026-12-20T10:00:00Z"}""";

    [Fact]
    public void AValidContinueStatusRoutesToTheManageScreenWithContinue()
    {
        var snapshot = LogonStatusRoute.Parse(Valid);
        Assert.NotNull(snapshot);
        Assert.Equal(StartupRoute.Manage, StartupController.SelectRoute(snapshot!));
        Assert.True(MaintenanceText.FirstBootPending(snapshot!));
        Assert.True(snapshot!.Recovery!.CanContinue);
    }

    [Theory]
    [InlineData("""{"schemaVersion":1,"verdict":"healthy","canContinue":true}""")]
    [InlineData("""{"schemaVersion":1,"verdict":"failed","canContinue":true}""")]
    [InlineData("""{"schemaVersion":1,"verdict":"deployed","canContinue":false}""")]
    [InlineData("""{"schemaVersion":2,"verdict":"deployed","canContinue":true}""")]
    [InlineData("""{"verdict":"deployed","canContinue":true}""")]
    public void AnythingButContinueOfferedFallsBackToTheCurrentFlow(string json) =>
        Assert.Null(LogonStatusRoute.Parse(json));

    [Theory]
    [InlineData("")]
    [InlineData("not json")]
    [InlineData("[1,2]")]
    [InlineData("""{"schemaVersion":"1","verdict":"deployed","canContinue":"true"}""")]
    [InlineData("""{"schemaVersion":1,"verdict":"deployed",""")]
    public void AMalformedFileFallsBackToTheCurrentFlow(string json) =>
        Assert.Null(LogonStatusRoute.Parse(json));

    [Fact]
    public void AMissingOrUnreadableFileFallsBackToTheCurrentFlow()
    {
        var paths = LogonStatusRoute.CandidatePaths(new[] { @"C:\", @"D:\" }).ToList();
        Assert.Null(LogonStatusRoute.Read(paths, _ => throw new FileNotFoundException()));
        Assert.Null(LogonStatusRoute.Read(paths, _ => throw new UnauthorizedAccessException()));
        Assert.Null(LogonStatusRoute.Read(paths, _ => null));
    }

    [Fact]
    public void OneDriveHoldingAValidStatusRoutes_TwoDrivesDoNot()
    {
        var paths = LogonStatusRoute.CandidatePaths(new[] { @"C:\", @"D:\" }).ToList();
        Assert.NotNull(LogonStatusRoute.Read(paths, p => p.StartsWith("D", StringComparison.Ordinal) ? Valid : throw new FileNotFoundException()));
        Assert.Null(LogonStatusRoute.Read(paths, _ => Valid));
    }

    [Fact]
    public void TheRouteOnlyShowsThings()
    {
        // No gate exists before a connection: the screen offers Continue, and
        // only its click opens an engine session.
        var snapshot = LogonStatusRoute.Parse(Valid)!;
        var view = MaintenanceScreen.For(StartupRoute.Manage, snapshot, null, new Branding { Name = "x", ProductName = "y" }, s => s, WindowsAccount.Standard);
        Assert.NotNull(view);
        Assert.Contains(view!.Buttons, b => b.Id == "ContinueSetup" && b.Enabled);
    }

    // The blue screen waits only seconds, so a standard account has to read
    // about it before the Continue that leads there.
    [Theory]
    [InlineData(",\"keyRequestPending\":true", true)]
    [InlineData(",\"keyRequestPending\":false", false)]
    [InlineData(",\"keyRequestPending\":\"true\"", false)]
    [InlineData("", false)]
    public void ContinueWarnsAboutTheBlueScreenOnlyWhileTheKeyRequestIsPending(string field, bool warns)
    {
        var snapshot = LogonStatusRoute.Parse(Valid[..^1] + field + "}")!;
        var view = MaintenanceScreen.For(StartupRoute.Manage, snapshot, null, new Branding { Name = "x", ProductName = "y" }, s => s, WindowsAccount.Standard)!;
        Assert.Contains(view.Buttons, b => b.Id == "ContinueSetup" && b.Enabled);
        var lines = view.Lines.Where(line => line.Id == "ResumeKeyRequest").ToList();
        Assert.Equal(warns ? 1 : 0, lines.Count);
        if (warns) Assert.Contains(MokGuide.ShortUrl, lines[0].Text);
    }

    [Fact]
    public void TheManagePageShowsBeforeAnyConnectionOnlyForTheLogonRoute()
    {
        MigrateView View(ConnectionState connection, bool logon) =>
            new(connection, StartupRoute.Assessment, false, InstallGateState.Idle, false, MigratePage.Status, logon);
        Assert.Equal(MigratePage.Manage, MigrateFlow.Page(View(ConnectionState.Offline, true)));
        Assert.Equal(MigratePage.Status, MigrateFlow.Page(View(ConnectionState.Offline, false)));
        Assert.Equal(MigratePage.Status, MigrateFlow.Page(View(ConnectionState.RequestingPermission, true)));
    }

    private const string Sys = "S-1-5-18";
    private const string Admins = "S-1-5-32-544";
    private const string Users = "S-1-5-11";
    private const int Read = 0x120089;

    [Fact]
    public void AFileOnlyTrustedAccountsWriteIsProtected() =>
        Assert.True(LogonStatusProtection.IsProtected(Sys, new[]
        {
            new StatusAce(Sys, true, true, 0x1F01FF, false),
            new StatusAce(Admins, true, true, 0x1F01FF, false),
            new StatusAce(Users, true, true, Read, false),
        }));

    [Theory]
    [InlineData(Users, 0x2)]        // write data
    [InlineData(Users, 0x10000)]    // delete
    [InlineData(Users, 0x40000)]    // write DAC
    [InlineData(Users, 0x10000000)] // generic all
    public void AnUntrustedWriterMakesTheFileUnprotected(string sid, int mask) =>
        Assert.False(LogonStatusProtection.IsProtected(Sys, new[] { new StatusAce(sid, true, true, mask, false) }));

    [Fact]
    public void AnUntrustedOwnerAMissingDaclOrAnUnknownEntryFailsClosed()
    {
        var ok = new[] { new StatusAce(Sys, true, true, 0x1F01FF, false) };
        Assert.False(LogonStatusProtection.IsProtected(Users, ok));
        Assert.False(LogonStatusProtection.IsProtected(null, ok));
        Assert.False(LogonStatusProtection.IsProtected(Sys, null));
        Assert.False(LogonStatusProtection.IsProtected(Sys, new[] { new StatusAce(Sys, true, false, 0, false) }));
    }

    [Fact]
    public void ADenyEntryAndAnInheritOnlyCreatorOwnerDoNotCount() =>
        Assert.True(LogonStatusProtection.IsProtected(Admins, new[]
        {
            new StatusAce(Users, false, true, 0x2, false),
            new StatusAce("S-1-3-0", true, true, 0x1F01FF, true),
        }));

    [Fact]
    public void TheSizeLimitCountsBytesNotCharacters()
    {
        string padded = Valid[..^1] + ",\"x\":\"" + new string('\u00e9', LogonStatusRoute.MaxBytes / 2 + 1) + "\"}";
        Assert.True(padded.Length < LogonStatusRoute.MaxBytes);
        Assert.Null(LogonStatusRoute.Parse(padded));
    }

    [Theory]
    [InlineData(MaintenanceGateState.Refused, false)]
    [InlineData(MaintenanceGateState.Failed, false)]
    [InlineData(MaintenanceGateState.Observed, true)]
    [InlineData(MaintenanceGateState.Granted, true)]
    public void ARefusedOrFailedContinueLeavesTheLogonRoute(MaintenanceGateState state, bool stays)
    {
        Assert.Equal(stays, LogonStatusRoute.StaysAfter(state));
        // With the route dropped, the Offline page is Status (Check this PC).
        var view = new MigrateView(ConnectionState.Offline, StartupRoute.Assessment, false, InstallGateState.Idle, false, MigratePage.Status, stays);
        Assert.Equal(stays ? MigratePage.Manage : MigratePage.Status, MigrateFlow.Page(view));
    }

    // #294: leaving the logon route disposes the gate and hides its panel, so
    // the reason has to move to the page the person lands on.
    [Fact]
    public async Task ARefusedContinueKeepsItsReasonAfterTheGateIsGone()
    {
        var gate = new MaintenanceGate(new RefusingConnector("the engine said no"), "brand");
        Assert.Equal("", LogonStatusRoute.FailureOf(gate));
        await gate.OpenAsync();
        string failure = LogonStatusRoute.FailureOf(gate);
        await gate.DisposeAsync();
        Assert.Equal("the engine said no", failure);
        Assert.Equal(failure, LogonStatusRoute.ShownFailure(failure, ConnectionState.Offline));
    }

    [Theory]
    [InlineData(ConnectionState.RequestingPermission)]
    [InlineData(ConnectionState.Ready)]
    public void TheReasonGoesOnceThePersonChecksThisPc(ConnectionState connection) =>
        Assert.Equal("", LogonStatusRoute.ShownFailure("the engine said no", connection));

    private sealed class RefusingConnector(string reason) : IEngineConnector
    {
        public string? AuthenticatedBrandId => null;
        public Task<ConnectionAttempt> ConnectAsync(ConnectRequest request, CancellationToken cancellationToken) =>
            Task.FromResult(new ConnectionAttempt(ConnectionOutcome.Unavailable, Reason: reason));
    }
}
