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
        "BEGIN-PEM-BODY", "urlpassword", "sessionid=77", @"Users\Alice", "cookie-planted-value",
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
        "Cookie: sessionid=cookie-planted-value\n" +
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
    [InlineData("see https://example.test/reset#opaque-secret now", "see https://example.test/reset#<redacted> now")]
    [InlineData("see https://example.test/a?x=1#opaque-secret now", "see https://example.test/a?<redacted> now")]
    [InlineData("see https://example.test/reset#frag?opaque-secret now", "see https://example.test/reset#<redacted> now")]
    [InlineData("see https://example.test/cb#access_token=opaque-secret.def&state=1 now", "see https://example.test/cb#<redacted> now")]
    public void ScrubRemovesUrlFragments(string input, string expected)
    {
        string clean = DiagnosticReport.Scrub(input, "nobody-here", "nobody-host");
        Assert.Equal(expected, clean);
        Assert.DoesNotContain("opaque-secret", clean, StringComparison.Ordinal);
    }

    // A password may hold ? # / or @: no part of it may stay.
    [Theory]
    [InlineData("https://user:opaque#secret@example.test/x")]
    [InlineData("https://user:opaque?secret@example.test/x")]
    [InlineData("https://user:opaque/secret@example.test/x")]
    [InlineData("https://user:opaque@secret@example.test/x")]
    [InlineData("https://user:opaque&secret=1#frag@example.test/x?y=1")]
    public void ScrubRemovesUrlPasswordsThatHoldSeparators(string url)
    {
        string clean = DiagnosticReport.Scrub($"fetch {url} failed", "nobody-here", "nobody-host");
        Assert.DoesNotContain("opaque", clean, StringComparison.Ordinal);
        Assert.DoesNotContain("secret", clean, StringComparison.Ordinal);
        Assert.StartsWith("fetch https://<redacted>@example.test/x", clean, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("Cookie: sessionid=abcdef0123456789", "abcdef0123456789")]
    [InlineData("Set-Cookie: sid=abcdef0123456789; Path=/; HttpOnly", "abcdef0123456789")]
    [InlineData("\"sessionId\": \"abcdef0123456789\"", "abcdef0123456789")]
    [InlineData("PHPSESSID=abcdef0123456789", "abcdef0123456789")]
    [InlineData("sid=abcdef0123456789", "abcdef0123456789")]
    public void ScrubRemovesSessionCookies(string line, string planted)
    {
        string clean = DiagnosticReport.Scrub($"request\n{line}\nnext", "nobody-here", "nobody-host");
        Assert.DoesNotContain(planted, clean, StringComparison.Ordinal);
        Assert.StartsWith("request\n", clean, StringComparison.Ordinal);
        Assert.EndsWith("\nnext", clean, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("device-changed: identity \"WD-WX12A34B5678\" != \"SN9988776655\"")]
    [InlineData("drive serial: WD-WX12A34B5678 / SN9988776655")]
    [InlineData("{\"serialNumber\": \"WD-WX12A34B5678\", \"wwn\": \"SN9988776655\"}")]
    [InlineData("{\"serialNumbers\":[\"SN9988776655\"]}")]
    [InlineData("wwns: 0x5000c500a1b2c3d4")]
    public void ScrubRemovesDriveSerials(string line)
    {
        string clean = DiagnosticReport.Scrub($"write\n{line}\nnext", "nobody-here", "nobody-host");
        Assert.DoesNotContain("WX12A34B5678", clean, StringComparison.Ordinal);
        Assert.DoesNotContain("SN9988776655", clean, StringComparison.Ordinal);
        Assert.StartsWith("write\n", clean, StringComparison.Ordinal);
        Assert.EndsWith("\nnext", clean, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("opened \"C:\\Users\\Alice\"; account Alice failed")]
    [InlineData("opened 'C:\\Users\\Alice' for Alice")]
    [InlineData("opened <C:\\Users\\Alice> by Alice")]
    [InlineData("opened /home/Alice, then Alice left")]
    [InlineData("opened C:\\Users\\Alice, then Alice failed")]
    [InlineData("opened C:\\Users\\Alice; Alice (again)")]
    public void ScrubLearnsAProfileNameBeforeAnyBoundary(string line)
    {
        string clean = DiagnosticReport.Scrub(line, "nobody-here", "nobody-host");
        Assert.DoesNotContain("Alice", clean, StringComparison.Ordinal);
    }

    // The lines of the deployer that carry a name (the nameRules of app/bundle_scrub.go).
    [Theory]
    [InlineData("account full name from windows: Jane Quincy Public", "account full name from windows: <redacted>")]
    [InlineData("creating user janeq", "creating user <redacted>")]
    [InlineData("no passwd entry for janeq", "no passwd entry for <redacted>")]
    [InlineData("new user: name=janeq, uid=1000", "new user: name=<redacted>, uid=1000")]
    [InlineData("Hostname set to <kitchen-box>", "Hostname set to <<redacted>>")]
    [InlineData("user 'janeq' created", "user '<redacted>' created")]
    public void ScrubRemovesTheNamesOfTheDeployerLines(string line, string expected)
    {
        string clean = DiagnosticReport.Scrub(line, "nobody-here", "nobody-host");
        Assert.Equal(expected, clean);
    }

    [Fact]
    public void ScrubLearnsTheNamesOfTheDeployerLinesEverywhere()
    {
        string clean = DiagnosticReport.Scrub(
            "account full name from windows: Jane Quincy Public\ncreating user janeq\nHostname set to <kitchen-box>\nlater: Jane, Quincy, janeq and kitchen-box again\nuser 'svc' created",
            "nobody-here", "nobody-host");
        foreach (string planted in new[] { "Jane", "Quincy", "janeq", "kitchen-box" }) Assert.DoesNotContain(planted, clean, StringComparison.OrdinalIgnoreCase);
        // A line that also names system accounts redacts, but does not learn.
        Assert.Contains("user '<redacted>' created", clean, StringComparison.Ordinal);
        string system = DiagnosticReport.Scrub("user 'svc' created\nservice svc ran", "nobody-here", "nobody-host");
        Assert.Contains("service svc ran", system, StringComparison.Ordinal);
    }

    [Fact]
    public void ScrubRemovesTheNamesThatTheCallerKnows()
    {
        string clean = DiagnosticReport.Scrub("home of janeq on kitchen-box", "nobody-here", "nobody-host", ["janeq", "kitchen-box", null]);
        Assert.DoesNotContain("kitchen-box", clean, StringComparison.Ordinal);
        Assert.DoesNotContain("of janeq", clean, StringComparison.Ordinal);
    }

    [Fact]
    public void ScrubRemovesTheLinuxFormOfTheWindowsNames()
    {
        // "Xu Li" has no part long enough to be learned, so only the Linux form "xu-li" is new.
        string clean = DiagnosticReport.Scrub("owner xu-li on ab-cd now", "Xu Li", "Ab_Cd");
        Assert.Equal("owner <redacted> on <redacted> now", clean);
    }

    [Theory]
    [InlineData("DOMAIN\\alice")]
    [InlineData("alice@example.org")]
    public void ScrubLearnsTheAccountPartOfTheUserName(string user)
    {
        string clean = DiagnosticReport.Scrub("home of alice now", user, "nobody-host");
        Assert.Equal("home of <redacted> now", clean);
    }

    [Fact]
    public void ScrubRemovesAOneCharacterNameTheCallerSupplies()
    {
        Assert.Equal("owner <redacted> now", DiagnosticReport.Scrub("owner x now", "x", "nobody-host"));
        Assert.Equal("owner <redacted> on <redacted> now", DiagnosticReport.Scrub("owner q on h now", "nobody-here", "nobody-host", ["q", "h"]));
    }

    [Fact]
    public void ScrubRemovesACommonWordNameTheCallerSupplies()
    {
        Assert.Equal("login <redacted> on <redacted> then <redacted>",
            DiagnosticReport.Scrub("login bob on box then default", "bob", "box", ["default"]));
        Assert.Equal("user <redacted> here", DiagnosticReport.Scrub("user default here", "default", "box"));
    }

    [Theory]
    [InlineData("peer ::ffff:192.0.2.1 closed")]
    [InlineData("peer 64:ff9b::192.0.2.33 closed")]
    [InlineData("peer 2001:db8:0:0:0:0:192.0.2.1 closed")]
    public void ScrubRemovesIPv4EmbeddedIPv6Addresses(string line)
    {
        string clean = DiagnosticReport.Scrub(line, "nobody-here", "nobody-host");
        Assert.Equal("peer <redacted> closed", clean);
    }

    [Fact]
    public void ScrubRemovesTheLinuxFormOfADecoratedUserName()
    {
        Assert.Equal("owner <redacted> now", DiagnosticReport.Scrub("owner bob-smith now", "42Bob.Smith", "nobody-host"));
    }

    [Fact]
    public void ScrubRemovesTheCutLinuxFormOfALongUserName()
    {
        string user = new string('a', 20) + new string('b', 20);
        string clean = DiagnosticReport.Scrub("owner " + user[..32] + " now", user, "nobody-host");
        Assert.Equal("owner <redacted> now", clean);
    }

    [Fact]
    public async Task TheInstallReportRemovesTheLinuxAccountTheCallerNames()
    {
        var connector = new InstallGateTests.FakeConnector();
        await using var gate = new InstallGate(connector, "fixture-brand");
        await gate.PrepareAsync(InstallGateTests.Plan());
        await gate.ConfirmAsync(InstallGateTests.Steps);
        // The fixture's own terminal failure ends the session, so the event with the names takes its place.
        foreach (var update in InstallProgressTests.Replay("failure-after-arm.ndjson").SkipLast(1)) connector.Sessions[0].Emit(update);
        connector.Sessions[0].Emit(new ProgressEvent { Step = "error", Message = "home of janeq", Error = "login failed for janeq on kitchen-box" });
        var env = Env with { Known = ["janeq", "kitchen-box"] };

        string text = DiagnosticReport.ForInstall(env, gate, Brand).Text;
        Assert.DoesNotContain("janeq", text, StringComparison.Ordinal);
        Assert.DoesNotContain("kitchen-box", text, StringComparison.Ordinal);
        Assert.Contains("login failed for <redacted> on <redacted>", text, StringComparison.Ordinal);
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

    [Fact]
    public async Task TheWriterReportLeavesOutTheNameOfAnOwnImage()
    {
        const string Image = "ghcr.io/secretproject-9f3k/private-thing-7q";
        var launcher = new FakeHelperLauncher(run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(MediaWriterFlowTests.Catalog); break;
                case "check-image":
                    run.Emit($$"""{"event":"signature","image":"{{Image}}:latest","signedBy":"secretproject-9f3k/private-thing-7q","method":"keyless","platformDigest":"sha256:cd","installer":true}""");
                    break;
                default: return Task.FromResult(2);
            }
            return Task.FromResult(0);
        });
        var flow = new MediaWriterFlow(new MediaHelperClient("tunaos-media-helper.exe", launcher, Path.Combine(cache, "runs"), pollInterval: TimeSpan.FromMilliseconds(10)), cache, "linux/amd64");
        await flow.LoadAsync();
        await flow.CheckOwnImageAsync(Image, "secretproject-9f3k/private-thing-7q");
        Assert.Equal("", flow.OwnImageProblem);
        Assert.NotNull(flow.SelectedImage);

        string text = DiagnosticReport.ForWriter(Env, flow).Text;
        Assert.DoesNotContain("secretproject-9f3k", text, StringComparison.Ordinal);
        Assert.DoesNotContain("private-thing-7q", text, StringComparison.Ordinal);
        Assert.Contains("Image: own image (name not shown)", text, StringComparison.Ordinal);
    }

    private const string OwnRepository = "secretproject-9f3k/private-thing-7q";
    private const string OwnImage = "ghcr.io/" + OwnRepository;

    // A flow with the own image checked and a stick chosen; build is the helper's answer to the staging.
    private async Task<MediaWriterFlow> OwnImageFlowAsync(Func<FakeHelperRun, Task<int>> build)
    {
        var launcher = new FakeHelperLauncher(run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(MediaWriterFlowTests.Catalog); break;
                case "drives": run.Emit(MediaWriterFlowTests.Stick); break;
                case "check-image":
                    run.Emit($$"""{"event":"signature","image":"{{OwnImage}}:latest","signedBy":"{{OwnRepository}}","method":"keyless","platformDigest":"sha256:cd","installer":true}""");
                    break;
                case "build": return build(run);
                default: return Task.FromResult(2);
            }
            return Task.FromResult(0);
        });
        var flow = new MediaWriterFlow(new MediaHelperClient("tunaos-media-helper.exe", launcher, Path.Combine(cache, "runs"), pollInterval: TimeSpan.FromMilliseconds(10)), cache, "linux/amd64");
        await flow.LoadAsync();
        await flow.CheckOwnImageAsync(OwnImage, OwnRepository);
        Assert.Equal("", flow.OwnImageProblem);
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        await flow.WriteAsync();
        Assert.Equal(WriterScreen.Failed, flow.Screen);
        return flow;
    }

    private static void AssertNoOwnName(string text)
    {
        Assert.DoesNotContain("secretproject-9f3k", text, StringComparison.Ordinal);
        Assert.DoesNotContain("private-thing-7q", text, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TheWriterReportLeavesOutTheOwnImageThatTheHelperNamesInAFailure()
    {
        var flow = await OwnImageFlowAsync(run =>
        {
            run.Emit($$"""{"event":"log","level":"info","message":"pulling {{OwnImage}}:latest"}""");
            run.Emit($$"""{"event":"error","kind":"network","message":"pull {{OwnImage}}:latest: unauthorized"}""");
            return Task.FromResult(1);
        });
        // The app shows this to the person; the report must not.
        Assert.Contains("private-thing-7q", flow.Outcome!.Message, StringComparison.Ordinal);
        Assert.Contains(flow.Details, line => line.Contains("private-thing-7q", StringComparison.Ordinal));

        string text = DiagnosticReport.ForWriter(Env, flow).Text;
        AssertNoOwnName(text);
        Assert.Contains("Image: own image (name not shown)", text, StringComparison.Ordinal);
        Assert.Contains("unauthorized", text, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TheWriterReportLeavesOutTheOwnImageAndSignerOfAMismatch()
    {
        var flow = await OwnImageFlowAsync(run =>
        {
            run.Emit($$"""{"event":"signature","image":"{{OwnImage}}:latest","signedBy":"someone-else/other-repo","method":"keyless","platformDigest":"sha256:cd","installer":true}""");
            run.Emit("""{"event":"done","path":"staged.iso","bytes":1,"sha256":"ab"}""");
            return Task.FromResult(0);
        });
        Assert.Equal("verify-mismatch", flow.Outcome!.ErrorKind);
        Assert.Contains("private-thing-7q", flow.Outcome.Message, StringComparison.Ordinal);

        string text = DiagnosticReport.ForWriter(Env, flow).Text;
        AssertNoOwnName(text);
        Assert.Contains("Error kind: verify-mismatch", text, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TheWriterReportLeavesOutAnOwnImageAfterTheNextImageIsChosen()
    {
        var flow = await OwnImageFlowAsync(run =>
        {
            run.Emit($$"""{"event":"error","kind":"network","message":"pull {{OwnImage}}:latest: unauthorized"}""");
            return Task.FromResult(1);
        });
        flow.Back();
        flow.SelectImage("bonito:gnome:linux/amd64");
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);

        AssertNoOwnName(DiagnosticReport.ForWriter(Env, flow).Text);
    }
}
