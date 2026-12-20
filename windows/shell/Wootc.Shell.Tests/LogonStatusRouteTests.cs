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

    [Fact]
    public void TheManagePageShowsBeforeAnyConnectionOnlyForTheLogonRoute()
    {
        MigrateView View(ConnectionState connection, bool logon) =>
            new(connection, StartupRoute.Assessment, false, InstallGateState.Idle, false, MigratePage.Status, logon);
        Assert.Equal(MigratePage.Manage, MigrateFlow.Page(View(ConnectionState.Offline, true)));
        Assert.Equal(MigratePage.Status, MigrateFlow.Page(View(ConnectionState.Offline, false)));
        Assert.Equal(MigratePage.Status, MigrateFlow.Page(View(ConnectionState.RequestingPermission, true)));
    }
}
