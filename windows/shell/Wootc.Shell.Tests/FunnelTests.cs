using System.Net;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

// The opt-in step counts (docs/funnel.md). No test reaches the real endpoint:
// every request goes to a recording handler.
public sealed class FunnelTests : IDisposable
{
    private readonly string folder = Path.Combine(Path.GetTempPath(), $"wootc-funnel-{Guid.NewGuid():N}");
    private string Choice => Path.Combine(folder, "funnel");

    public void Dispose()
    {
        if (Directory.Exists(folder)) Directory.Delete(folder, true);
    }

    private sealed class Recorder : HttpMessageHandler
    {
        public readonly List<HttpRequestMessage> Requests = [];
        public Exception? Failure;
        public IEnumerable<string> Steps { get { lock (Requests) return Requests.Select(request => request.RequestUri!.Query.Split('&')[0].Replace("?p=funnel/", "")).ToArray(); } }
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            lock (Requests) Requests.Add(request);
            return Failure is null ? Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)) : Task.FromException<HttpResponseMessage>(Failure);
        }
    }

    private Funnel On(Recorder recorder)
    {
        Directory.CreateDirectory(folder);
        File.WriteAllText(Choice, "yes\n");
        return new Funnel(Choice, recorder);
    }

    [Fact]
    public async Task CountingIsOffUntilThePersonSaysYes()
    {
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        Assert.True(funnel.Available);
        Assert.False(funnel.Enabled);
        Assert.True(funnel.ShouldAsk);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
    }

    [Theory]
    [InlineData("maybe")]
    [InlineData("YES")]
    [InlineData("")]
    [InlineData("no")]
    public async Task AnythingButYesIsOff(string stored)
    {
        Directory.CreateDirectory(folder);
        File.WriteAllText(Choice, stored);
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        Assert.False(funnel.Enabled);
        Assert.False(funnel.ShouldAsk);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
    }

    [Fact]
    public async Task ALongValueThatStartsWithYesIsOff()
    {
        Directory.CreateDirectory(folder);
        File.WriteAllText(Choice, "yes" + new string(' ', 40) + "junk");
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        Assert.False(funnel.Enabled);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
    }

    [Fact]
    public async Task AnOptOutThatCannotBeStoredStopsSendingAndIsReported()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        // A file held open cannot be rewritten or deleted on Windows.
        using var held = new FileStream(Choice, FileMode.Open, FileAccess.Read, FileShare.None);
        bool stored = funnel.SetEnabled(false);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
        Assert.False(funnel.Enabled);
        if (!OperatingSystem.IsWindows()) return;
        Assert.False(stored);
        Assert.True(funnel.StaleConsent);
    }

    [Fact]
    public async Task AnAnswerThatCannotBeStoredIsReportedAndNotAskedAgain()
    {
        foreach (bool share in new[] { false, true })
        {
            // A file where the folder should be: nothing can be written.
            Directory.CreateDirectory(folder);
            var blocker = Path.Combine(folder, "blocker" + share);
            File.WriteAllText(blocker, "");
            var recorder = new Recorder();
            var funnel = new Funnel(Path.Combine(blocker, "funnel"), recorder);
            Assert.True(funnel.ShouldAsk);
            Assert.False(funnel.SetEnabled(share));
            Assert.False(funnel.ShouldAsk);
            Assert.True(funnel.Unsaved);
            Assert.True(funnel.AsksAgain);
            Assert.Equal(share, funnel.Enabled);
            Assert.False(FunnelAnswers.Dismiss(funnel));
            Assert.Equal(share, funnel.Enabled);
            funnel.Send("app_image_chosen");
            await funnel.WaitAsync();
            Assert.Equal(share ? 1 : 0, recorder.Steps.Count());
        }
    }

    [Fact]
    public void AnOptOutThatOnlyDeletesTheChoiceIsNotReportedAsStored()
    {
        var funnel = On(new Recorder());
        Stream? held = null;
        if (OperatingSystem.IsWindows())
        {
            // Not writable, but deletable.
            held = new FileStream(Choice, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        }
        else
        {
            if (!File.Exists("/dev/full")) return;
            // A link whose target cannot be written.
            File.Delete(Choice);
            File.CreateSymbolicLink(Choice, "/dev/full");
        }
        using (held)
        {
            Assert.False(funnel.SetEnabled(false));
            Assert.False(funnel.Enabled);
            Assert.True(funnel.Unsaved);
            Assert.Equal(File.Exists(Choice), funnel.StaleConsent);
        }
    }

    [Fact]
    public void AYesThatCannotBeStoredOverAnOldNoIsOffAtTheNextStart()
    {
        Directory.CreateDirectory(folder);
        File.WriteAllText(Choice, "no\n");
        var funnel = new Funnel(Choice, new Recorder());
        Stream? held = null;
        if (OperatingSystem.IsWindows())
        {
            held = new FileStream(Choice, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        }
        else
        {
            if (!File.Exists("/dev/full")) return;
            File.Delete(Choice);
            File.CreateSymbolicLink(Choice, "/dev/full");
        }
        using (held)
        {
            Assert.False(funnel.SetEnabled(true));
            Assert.True(funnel.Unsaved);
            Assert.False(funnel.AsksAgain);
            Assert.True(funnel.Enabled);
            var next = new Funnel(Choice, new Recorder());
            Assert.False(next.Enabled);
            Assert.False(next.ShouldAsk);
        }
    }

    // Holds the request at the seam until the test lets it go, and tells when it got there.
    private sealed class RequestGate
    {
        private readonly TaskCompletionSource entered = new(TaskCreationOptions.RunContinuationsAsynchronously);
        private readonly TaskCompletionSource release = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public Func<Task> Hold => () => { entered.TrySetResult(); return release.Task; };
        public Task Entered => entered.Task.WaitAsync(TimeSpan.FromSeconds(30));
        public void Release() => release.TrySetResult();
    }

    [Fact]
    public async Task NoRequestStartsAfterTheOptOutReturned()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        var gate = new RequestGate();
        funnel.BeforeRequest = gate.Hold;
        funnel.Send("app_open");
        // The request is built and waits at the gate: the opt-out comes after the check would have passed.
        await gate.Entered;
        funnel.SetEnabled(false);
        gate.Release();
        await funnel.WaitAsync();
        Assert.Empty(recorder.Requests);
    }

    [Fact]
    public async Task ARequestThatWaitsAtTheGateIsSentWhileStillOn()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        var gate = new RequestGate();
        funnel.BeforeRequest = gate.Hold;
        funnel.Send("app_open");
        await gate.Entered;
        Assert.Empty(recorder.Requests);
        gate.Release();
        await funnel.WaitAsync();
        Assert.Single(recorder.Requests);
    }

    [Fact]
    public void AnOptOutThatIsStoredIsNotReportedAsStale()
    {
        var funnel = On(new Recorder());
        Assert.True(funnel.SetEnabled(false));
        Assert.False(funnel.StaleConsent);
    }

    [Fact]
    public async Task AnUnreadableChoiceIsOff()
    {
        Directory.CreateDirectory(Choice);
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        Assert.False(funnel.Enabled);
        Assert.False(funnel.ShouldAsk);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
    }

    [Fact]
    public async Task AFunnelWithoutATransportNeverAsksOrSends()
    {
        var funnel = Funnel.Unavailable;
        Assert.False(funnel.Available);
        Assert.False(funnel.ShouldAsk);
        funnel.SetEnabled(true);
        Assert.False(funnel.Enabled);
        funnel.Send("app_open");
        await funnel.WaitAsync();
    }

    [Fact]
    public async Task TheRequestIsTheExactUrlAndOnlyTheFixedHeader()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        funnel.Send("app_download_started");
        await funnel.WaitAsync();
        var request = Assert.Single(recorder.Requests);
        Assert.Equal(HttpMethod.Get, request.Method);
        Assert.Equal("https://bootables.goatcounter.com/count?p=funnel/app_download_started&e=true", request.RequestUri!.AbsoluteUri);
        var header = Assert.Single(request.Headers);
        Assert.Equal("User-Agent", header.Key);
        Assert.Equal("Escape Hatch/app", string.Join(" ", header.Value));
        Assert.Null(request.Content);
    }

    [Fact]
    public async Task EachStepIsSentOnceForARun()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        funnel.Send("app_open");
        funnel.Send("app_open");
        funnel.Send("app_image_chosen");
        await funnel.WaitAsync();
        Assert.Equal(["app_image_chosen", "app_open"], recorder.Steps.Order());
    }

    [Theory]
    [InlineData("app_first_boot")]
    [InlineData("funnel/app_open")]
    [InlineData("app_open&x=1")]
    [InlineData("")]
    public async Task AnUnknownNameIsRefused(string name)
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        funnel.Send(name);
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
    }

    [Fact]
    public async Task TheNineNamesOfTheDocsAreTheWholeSet()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        foreach (string name in Funnel.Events) funnel.Send(name);
        await funnel.WaitAsync();
        Assert.Equal(9, Funnel.Events.Count);
        Assert.Equal(Funnel.Events.Order(), recorder.Steps.Order());
    }

    [Fact]
    public async Task TurningOffStopsSendingAtOnceAndStaysOff()
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        funnel.SetEnabled(false);
        funnel.Send("app_image_chosen");
        await funnel.WaitAsync();
        Assert.Equal(["app_open"], recorder.Steps);
        Assert.Equal("no", File.ReadAllText(Choice).Trim());
        Assert.False(new Funnel(Choice, new Recorder()).Enabled);
    }

    [Fact]
    public async Task NothingFromBeforeYesIsSentLater()
    {
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        funnel.Launch();
        funnel.Send("app_image_chosen");
        Assert.True(funnel.SetEnabled(true));
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
        Assert.Equal("yes", File.ReadAllText(Choice).Trim());
        Assert.False(funnel.ShouldAsk);
    }

    [Fact]
    public async Task SayingYesIsNotALaunchButTheNextStartIs()
    {
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        funnel.Launch();
        funnel.SetEnabled(true);
        funnel.Send("app_image_chosen");
        await funnel.WaitAsync();
        Assert.Equal(["app_image_chosen"], recorder.Steps);
        var next = new Funnel(Choice, recorder);
        next.Launch();
        await next.WaitAsync();
        Assert.Equal(["app_image_chosen", "app_open"], recorder.Steps);
    }

    [Fact]
    public async Task TheStartPageAnswersNeverSendALaunch()
    {
        foreach (var answer in new Action<Funnel>[]
        {
            f => FunnelAnswers.Answer(f, true),
            f => FunnelAnswers.Toggle(f, true),
        })
        {
            if (Directory.Exists(folder)) Directory.Delete(folder, true);
            var recorder = new Recorder();
            var funnel = new Funnel(Choice, recorder);
            funnel.Launch();
            answer(funnel);
            await funnel.WaitAsync();
            Assert.Empty(recorder.Steps);
            Assert.True(funnel.Enabled);
        }
    }

    [Fact]
    public async Task LeavingOrClosingTheStartPageUnansweredIsNoAndSendsNothing()
    {
        var recorder = new Recorder();
        var funnel = new Funnel(Choice, recorder);
        Assert.True(funnel.ShouldAsk);
        FunnelAnswers.Dismiss(funnel);
        funnel.Send("app_image_chosen");
        await funnel.WaitAsync();
        Assert.False(funnel.Enabled);
        Assert.False(funnel.ShouldAsk);
        Assert.Empty(recorder.Steps);
        Assert.Equal("no", File.ReadAllText(Choice).Trim());

        // An answered question is not overwritten by a later dismissal.
        FunnelAnswers.Answer(funnel, true);
        FunnelAnswers.Dismiss(funnel);
        Assert.True(funnel.Enabled);
    }

    [Fact]
    public async Task AFailedRequestIsDroppedWithoutARetry()
    {
        var recorder = new Recorder { Failure = new HttpRequestException("offline") };
        var funnel = On(recorder);
        funnel.Send("app_open");
        await funnel.WaitAsync();
        funnel.Send("app_open");
        await funnel.WaitAsync();
        Assert.Single(recorder.Requests);
    }

    // The writer's steps: choosing, then the download that ends well.
    private static FakeHelperLauncher Helper(bool downloadFails)
    {
        return new FakeHelperLauncher(run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(MediaWriterFlowTests.Catalog); return Task.FromResult(0);
                case "drives": run.Emit(MediaWriterFlowTests.Stick); return Task.FromResult(0);
                case "build":
                    run.Emit("""{"event":"progress","phase":"download","current":1,"total":10,"unit":"bytes","message":"Downloading"}""");
                    if (downloadFails)
                    {
                        run.Emit("""{"event":"error","kind":"network","message":"The download failed."}""");
                        return Task.FromResult(1);
                    }
                    run.Emit("""{"event":"progress","phase":"unpack","current":1,"total":10,"unit":"bytes","message":"Building"}""");
                    run.Emit("""{"event":"done","path":"staged.iso","bytes":2000000000,"sha256":"ab"}""");
                    return Task.FromResult(0);
                default:
                    run.Emit("""{"event":"done","device":"usb-SanDisk_Ultra_4C53","bytes":2000000000,"verified":true}""");
                    return Task.FromResult(0);
            }
        });
    }

    [Theory]
    [InlineData(false, new[] { "app_image_chosen", "app_download_started", "app_download_finished" })]
    [InlineData(true, new[] { "app_image_chosen", "app_download_started" })]
    public async Task TheWriterCountsChoiceAndDownloadButNotAFailedDownload(bool downloadFails, string[] expected)
    {
        var recorder = new Recorder();
        var funnel = On(recorder);
        string cache = Path.Combine(folder, "cache");
        var flow = new MediaWriterFlow(new MediaHelperClient("tunaos-media-helper.exe", Helper(downloadFails), Path.Combine(cache, "runs"), pollInterval: TimeSpan.FromMilliseconds(10)), cache, "linux/amd64");
        FunnelWatch.Writer(funnel, flow);
        await flow.LoadAsync();
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        await flow.WriteAsync();
        await funnel.WaitAsync();
        Assert.Equal(downloadFails ? WriterScreen.Failed : WriterScreen.Done, flow.Screen);
        Assert.Equal(expected.Order(), recorder.Steps.Order());
    }

    private static NativeInstallGrant Granting(InstallConfig plan, string session, bool replace, bool keep) => new()
    {
        SchemaVersion = 1, Session = session, BrandId = "fixture-brand", IntentId = "0123456789abcdef0123456789abcdef", ImageRef = plan.ImageRef,
        StorageDrive = plan.StorageDrive, DiskSizeGB = plan.DiskSizeGB, Encryption = plan.Encryption, ReplaceWindows = replace, SwitchKeep = keep,
    };

    private static async Task<(InstallGate Gate, InstallGateTests.FakeConnector Connector, Recorder Recorder, Funnel Funnel)> Started(Funnel funnel, Recorder recorder, bool replace = false, Exception? refusal = null, bool keep = true)
    {
        var connector = new InstallGateTests.FakeConnector
        {
            Configure = session =>
            {
                session.Grant = (plan, id) => Granting(plan, id, replace, keep);
                session.Refusal = refusal;
            },
        };
        var gate = new InstallGate(connector, "fixture-brand");
        FunnelWatch.Gate(funnel, gate);
        await gate.PrepareAsync(InstallGateTests.Plan());
        return (gate, connector, recorder, funnel);
    }

    [Fact]
    public async Task TheGateCountsPassKeepAndFinish()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder);
        await using var _gate = gate;
        await gate.ConfirmAsync(InstallGateTests.Steps);
        foreach (var update in InstallProgressTests.Replay("success.ndjson")) connector.Sessions[0].Emit(update);
        await funnel.WaitAsync();
        Assert.Equal(InstallGateState.Finished, gate.State);
        Assert.Equal(["app_keep_chosen", "app_move_finished", "app_preflight_pass"], recorder.Steps.Order());
    }

    [Fact]
    public async Task TheGateCountsARefusalAsAFailedPreflight()
    {
        var recorder = new Recorder();
        var (gate, _, _, funnel) = await Started(On(recorder), recorder, refusal: new InvalidDataException("not fit"));
        await using var _gate = gate;
        await funnel.WaitAsync();
        Assert.Equal(InstallGateState.Refused, gate.State);
        Assert.Equal(["app_preflight_fail"], recorder.Steps);
    }

    [Fact]
    public async Task TheGateCountsAFailedInstall()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder);
        await using var _gate = gate;
        await gate.ConfirmAsync(InstallGateTests.Steps);
        foreach (var update in InstallProgressTests.Replay("failure-after-arm.ndjson")) connector.Sessions[0].Emit(update);
        await funnel.WaitAsync();
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.Equal(["app_keep_chosen", "app_move_failed", "app_preflight_pass"], recorder.Steps.Order());
    }

    [Theory]
    [InlineData("success.ndjson", InstallGateState.Finished, "app_move_finished")]
    [InlineData("failure-after-arm.ndjson", InstallGateState.Failed, "app_move_failed")]
    public async Task TheGateCountsAnEndThatArrivesWhileConfirming(string replay, InstallGateState end, string step)
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder);
        await using var _gate = gate;
        connector.Sessions[0].Confirming = () => { foreach (var update in InstallProgressTests.Replay(replay)) connector.Sessions[0].Emit(update); };
        await gate.ConfirmAsync(InstallGateTests.Steps);
        await funnel.WaitAsync();
        Assert.Equal(end, gate.State);
        Assert.Equal(["app_keep_chosen", step, "app_preflight_pass"], recorder.Steps.Order());
    }

    [Fact]
    public async Task AConfirmationThatFailsBeforeAnyProgressStillCountsTheKeep()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder);
        await using var _gate = gate;
        connector.Sessions[0].ConfirmFailure = new IOException("engine gone");
        await gate.ConfirmAsync(InstallGateTests.Steps);
        await funnel.WaitAsync();
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.Equal(["app_keep_chosen", "app_move_failed", "app_preflight_pass"], recorder.Steps.Order());
    }

    [Fact]
    public async Task AFailedConfirmationOfAReplaceIsNotCountedAsKeeping()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder, replace: true);
        await using var _gate = gate;
        connector.Sessions[0].ConfirmFailure = new IOException("engine gone");
        await gate.ConfirmAsync(InstallGateTests.Steps);
        await funnel.WaitAsync();
        Assert.Equal(["app_move_failed", "app_preflight_pass"], recorder.Steps.Order());
    }

    [Fact]
    public async Task TryingFirstIsNotCountedAsKeeping()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder, keep: false);
        await using var _gate = gate;
        await gate.ConfirmAsync(InstallGateTests.Steps);
        foreach (var update in InstallProgressTests.Replay("success.ndjson")) connector.Sessions[0].Emit(update);
        await funnel.WaitAsync();
        Assert.Equal(["app_move_finished", "app_preflight_pass"], recorder.Steps.Order());
    }

    [Fact]
    public async Task ReplacingWindowsIsNotCountedAsKeeping()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(On(recorder), recorder, replace: true);
        await using var _gate = gate;
        await gate.ConfirmAsync(InstallGateTests.Steps);
        foreach (var update in InstallProgressTests.Replay("success.ndjson")) connector.Sessions[0].Emit(update);
        await funnel.WaitAsync();
        Assert.Equal(["app_move_finished", "app_preflight_pass"], recorder.Steps.Order());
    }

    [Fact]
    public async Task TheGateSendsNothingWhileOff()
    {
        var recorder = new Recorder();
        var (gate, connector, _, funnel) = await Started(new Funnel(Choice, recorder), recorder);
        await using var _gate = gate;
        await gate.ConfirmAsync(InstallGateTests.Steps);
        foreach (var update in InstallProgressTests.Replay("success.ndjson")) connector.Sessions[0].Emit(update);
        await funnel.WaitAsync();
        Assert.Empty(recorder.Steps);
    }
}
