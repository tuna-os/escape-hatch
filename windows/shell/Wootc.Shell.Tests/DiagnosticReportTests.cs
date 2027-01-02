using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

// The report is attached to a public issue: a secret or a name that survives
// Scrub is a security bug. Every value below is planted and fake.
public sealed class DiagnosticReportTests : IDisposable
{
    private const string User = "Alice Example";
    private const string Computer = "ALICE-LAPTOP";
    private static readonly DiagnosticEnvironment Env = new("1.2.3", "10.0.22631", "X64", User, Computer);
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS", Catalog = ["fixture"] };
    private readonly string cache = Path.Combine(Path.GetTempPath(), $"wootc-report-{Guid.NewGuid():N}");

    private const string Key = "123456-234567-345678-456789-567890-678901-789012-890123";
    private const string GitHubToken = "ghp_0123456789abcdefghijklmnopqrstuvwxyz";
    private const string Jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGljZSJ9.c2lnbmF0dXJl";
    private const string Bearer = "abcdefghijklmnop1234567890";
    private const string Sid = "S-1-5-21-1111111111-2222222222-3333333333-1001";
    private const string Mac = "00:1A:2B:3C:4D:5E";
    private const string Ip = "192.168.7.44";
    private const string Uuid = "123e4567-e89b-12d3-a456-426614174000";
    private const string Email = "alice.example@mail.example.org";
    private const string Path1 = @"C:\Users\Alice Example\AppData\Local\Temp\wootc.log";

    private static readonly string[] Planted =
    [
        "hunter2-planted", Key, GitHubToken, Jwt, Bearer, Sid, Mac, Ip, Uuid, Email, "Alice", "ALICE-LAPTOP",
        "BEGIN-PEM-BODY", "urlpassword", "sessionid=77", @"Users\Alice",
    ];

    private const string Dirty =
        "password: hunter2-planted\n" +
        "BitLocker: " + Key + "\n" +
        "github " + GitHubToken + "\n" +
        "jwt " + Jwt + "\n" +
        "Authorization: Bearer " + Bearer + "\n" +
        "-----BEGIN PRIVATE KEY-----\nBEGIN-PEM-BODY\n-----END PRIVATE KEY-----\n" +
        "mail " + Email + " sid " + Sid + " mac " + Mac + " ip " + Ip + " id " + Uuid + "\n" +
        "fetch https://bob:urlpassword@files.test/a/b?sessionid=77&x=1 failed\n" +
        "log " + Path1 + " for Alice on ALICE-LAPTOP\n" +
        "unit getty@tty1.service started\n";

    public void Dispose()
    {
        if (Directory.Exists(cache)) Directory.Delete(cache, true);
    }

    private static void AssertClean(string text)
    {
        foreach (string planted in Planted) Assert.DoesNotContain(planted, text, StringComparison.OrdinalIgnoreCase);
    }

    [Fact]
    public void ScrubRemovesPlantedSecretsAndPersonalData()
    {
        string clean = DiagnosticReport.Scrub(Dirty, User, Computer);
        AssertClean(clean);
        Assert.Contains("getty@tty1.service started", clean, StringComparison.Ordinal);
        Assert.Contains("https://<redacted>@files.test/a/b?<redacted>", clean, StringComparison.Ordinal);
    }

    [Fact]
    public void ScrubStripsNulsBeforeTheRulesRead()
    {
        string clean = DiagnosticReport.Scrub("pass\0word: hunter2-planted\n" + Key.Insert(3, "\0"), User, Computer);
        Assert.DoesNotContain('\0', clean);
        AssertClean(clean);
    }

    [Fact]
    public void ScrubLearnsNamesThatALineCarries()
    {
        string clean = DiagnosticReport.Scrub("Computer name: KITCHEN-PC\nreading C:\\Users\\bobby\\file\nlater bobby and KITCHEN-PC again", "nobody", "nobody-pc");
        Assert.DoesNotContain("bobby", clean, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("KITCHEN-PC", clean, StringComparison.OrdinalIgnoreCase);
    }

    [Fact]
    public void ScrubKeepsWhatIsNotPersonal()
    {
        const string text = "Mode: move\nVersion: 1.2.3\nWindows: 10.0.22631 X64\nStep reached: Downloading Linux\n";
        Assert.Equal(text, DiagnosticReport.Scrub(text, User, Computer));
    }

    [Fact]
    public async Task TheInstallReportHoldsTheStructureAndNoSecret()
    {
        var connector = new InstallGateTests.FakeConnector();
        await using var gate = new InstallGate(connector, "fixture-brand");
        await gate.PrepareAsync(InstallGateTests.Plan());
        await gate.ConfirmAsync(InstallGateTests.Steps);
        foreach (var update in InstallProgressTests.Replay("failure-after-arm.ndjson")) connector.Sessions[0].Emit(update);
        connector.Sessions[0].Emit(new ProgressEvent { Step = "error", Message = Dirty, Error = Dirty });
        Assert.Equal(InstallGateState.Failed, gate.State);

        string text = DiagnosticReport.ForInstall(Env, gate, Brand).Text;
        Assert.StartsWith("Escape Hatch diagnostic report\nVersion: 1.2.3\nWindows: 10.0.22631 X64\nMode: move\n", text, StringComparison.Ordinal);
        Assert.Contains("Install state: Failed", text, StringComparison.Ordinal);
        Assert.Contains("Preflight: passed", text, StringComparison.Ordinal);
        Assert.Contains("Grant encryption: none", text, StringComparison.Ordinal);
        Assert.Contains("--- Details ---", text, StringComparison.Ordinal);
        Assert.Contains(gate.Progress!.LastStepLabel, text, StringComparison.Ordinal);
        AssertClean(text);
    }

    [Theory]
    [InlineData("see https://example.test/reset#opaque-secret now", "https://example.test/reset#<redacted> now")]
    [InlineData("see https://example.test/a?x=1#opaque-secret now", "https://example.test/a?<redacted> now")]
    [InlineData("see https://example.test/reset#frag?opaque-secret now", "https://example.test/reset#<redacted> now")]
    public void ScrubRemovesUrlFragments(string input, string expected)
    {
        string clean = DiagnosticReport.Scrub(input, "nobody-here", "nobody-host");
        Assert.Equal(expected, clean);
        Assert.DoesNotContain("opaque-secret", clean, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TheInstallReportSaysNotRunBeforeAnyCheck()
    {
        await using var gate = new InstallGate(new InstallGateTests.FakeConnector(), "fixture-brand");
        string text = DiagnosticReport.ForInstall(Env, gate, Brand).Text;
        Assert.Contains("Preflight: not-run", text, StringComparison.Ordinal);
        Assert.Contains("Step reached: not-run", text, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TheMaintenanceReportHoldsTheStructureAndNoSecret()
    {
        var gate = new MaintenanceGate(new MaintenanceGateTests.FakeConnector
        {
            Configure = session => session.Boot = new BootRepairReport { BootState = "wootc-listed", Findings = [Dirty], Refusals = ["refused " + Path1] },
        }, "fixture-brand");
        await gate.OpenAsync();
        var snapshot = new StartupSnapshot(new InstallStatus { Existing = true, Error = Dirty },
            new RecoveryVerdict { Verdict = "failed", PhaseId = "Downloading Linux", Title = "t", Message = Dirty, Details = Dirty, LogTail = [Dirty] },
            new LifecycleState { State = "failed", PhaseId = "Downloading Linux", Error = Dirty },
            new InstallRecoverySummary { Class = "resumable", Cause = "network" });

        string text = DiagnosticReport.ForMaintenance(Env, StartupRoute.Recovery, snapshot, gate, Brand).Text;
        Assert.Contains("Mode: maintenance", text, StringComparison.Ordinal);
        Assert.Contains("Route: Recovery", text, StringComparison.Ordinal);
        Assert.Contains("Phase id: Downloading Linux", text, StringComparison.Ordinal);
        Assert.Contains("Last run state: failed", text, StringComparison.Ordinal);
        Assert.Contains("Recovery verdict: failed", text, StringComparison.Ordinal);
        Assert.Contains("Boot check: wootc-listed", text, StringComparison.Ordinal);
        AssertClean(text);

        string bare = DiagnosticReport.ForMaintenance(Env, StartupRoute.Manage, null, null, Brand).Text;
        Assert.Contains("Boot check: not-run", bare, StringComparison.Ordinal);
        Assert.Contains("Recovery verdict: not-run", bare, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData(WriterScreen.CatalogFailed)]
    [InlineData(WriterScreen.Failed)]
    public async Task TheWriterReportHoldsTheStructureAndNoSecret(WriterScreen screen)
    {
        string error = Dirty.Replace("\n", " ").Replace("\"", "'");
        var launcher = new FakeHelperLauncher(run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog" when screen == WriterScreen.CatalogFailed:
                    run.Emit($$"""{"event":"error","kind":"network","message":"{{error}}"}""");
                    return Task.FromResult(1);
                case "catalog": run.Emit(MediaWriterFlowTests.Catalog); break;
                case "drives": run.Emit(MediaWriterFlowTests.Stick); break;
                case "build":
                    run.Emit($$"""{"event":"error","kind":"storage","message":"{{error}}"}""");
                    return Task.FromResult(1);
                default: return Task.FromResult(2);
            }
            return Task.FromResult(0);
        });
        var flow = new MediaWriterFlow(new MediaHelperClient("tunaos-media-helper.exe", launcher, Path.Combine(cache, "runs"), pollInterval: TimeSpan.FromMilliseconds(10)), cache, "linux/amd64");
        await flow.LoadAsync();
        if (screen == WriterScreen.Failed)
        {
            flow.SelectDrive("usb-SanDisk_Ultra_4C53");
            flow.Continue();
            await flow.WriteAsync();
        }
        Assert.Equal(screen, flow.Screen);

        string text = DiagnosticReport.ForWriter(Env, flow).Text;
        Assert.Contains("Mode: write-usb", text, StringComparison.Ordinal);
        Assert.Contains($"Screen: {screen}", text, StringComparison.Ordinal);
        Assert.Contains(screen == WriterScreen.Failed ? "Outcome: Failed" : "Outcome: not-run", text, StringComparison.Ordinal);
        AssertClean(text);
    }
}
