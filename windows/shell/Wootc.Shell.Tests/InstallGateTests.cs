using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class InstallGateTests
{
    private const string Brand = "fixture-brand";
    private const string Intent = "0123456789abcdef0123456789abcdef";

    internal static readonly StepDefinition[] Steps = InstallProgressTests.Catalogue();

    // The done page reads the mode after the grant is gone (#948).
    [Fact]
    public async Task TheGrantedSwitchModeOutlivesTheGrant()
    {
        var connector = new FakeConnector
        {
            Configure = install => install.Grant = (plan, session) => new NativeInstallGrant
            {
                SchemaVersion = 1, Session = session, BrandId = Brand, IntentId = Intent, ImageRef = plan.ImageRef,
                StorageDrive = plan.StorageDrive, DiskSizeGB = plan.DiskSizeGB, Encryption = plan.Encryption, SwitchKeep = plan.SwitchKeep,
            },
        };
        await using var gate = new InstallGate(connector, Brand);
        var kept = Plan();
        kept.SwitchKeep = true;
        await gate.PrepareAsync(kept);
        await gate.ConfirmAsync(Steps);
        Assert.True(gate.SwitchKeep);

        await using var other = new InstallGate(new FakeConnector(), Brand);
        await other.PrepareAsync(Plan());
        Assert.False(other.SwitchKeep);
    }

    internal static InstallConfig Plan() => new() { ImageRef = "ghcr.io/tuna-os/yellowfin:gnome", Username = "linux_user", Password = "public synthetic password", StorageDrive = "D", DiskSizeGB = 40, Encryption = "none", Bootloader = "auto" };

    internal sealed class FakeInstallSession : IInstallEngineSession
    {
        public Func<InstallConfig, string, NativeInstallGrant> Grant = (plan, session) => new NativeInstallGrant
        {
            SchemaVersion = 1, Session = session, BrandId = Brand, IntentId = Intent, ImageRef = plan.ImageRef,
            StorageDrive = plan.StorageDrive, DiskSizeGB = plan.DiskSizeGB, Encryption = plan.Encryption, SwitchKeep = plan.SwitchKeep,
        };
        public Exception? Refusal, ConfirmFailure;
        public string SessionId = "";
        public readonly List<InstallConfig> Plans = new();
        public readonly List<NativeInstallGrant> Confirmed = new();
        public int Disposed, Cancels, Restarts;
        public Queue<bool> Running = new();
        // The engine's status once nothing runs.
        public InstallStatus Stopped = new();
        public event Action<ProgressEvent>? ProgressReceived;
        public void Emit(ProgressEvent update) => ProgressReceived?.Invoke(update);
        public Exception? CancelFailure, StatusFailure;
        public Action? Cancelling;
        public Task<InstallStatus> GetInstallStatusAsync(CancellationToken token) => StatusFailure is not null ? Task.FromException<InstallStatus>(StatusFailure) : Task.FromResult(Running.Count > 0 && Running.Dequeue() ? new InstallStatus { Running = true } : Stopped);
        public Task CancelInstallAsync(CancellationToken token) { Cancels++; Cancelling?.Invoke(); return CancelFailure is null ? Task.CompletedTask : Task.FromException(CancelFailure); }
        public Task RebootAsync(CancellationToken token) { Restarts++; return Task.CompletedTask; }
        public Task<StartupSnapshot> ReadStartupAsync(CancellationToken token) => throw new InvalidOperationException("An install session has no startup read");
        public Task<NativeInstallGrant> PrepareInstallAsync(InstallConfig plan, CancellationToken token)
        {
            Plans.Add(plan);
            return Refusal is null ? Task.FromResult(Grant(plan, SessionId)) : Task.FromException<NativeInstallGrant>(Refusal);
        }
        public Action? Confirming;
        public Task ConfirmInstallAsync(NativeInstallGrant grant, CancellationToken token)
        {
            Confirmed.Add(grant);
            Confirming?.Invoke();
            return ConfirmFailure is null ? Task.CompletedTask : Task.FromException(ConfirmFailure);
        }
        public Exception? DisposeFailure;
        public ValueTask DisposeAsync() { Disposed++; return DisposeFailure is null ? ValueTask.CompletedTask : ValueTask.FromException(DisposeFailure); }
    }

    internal sealed class FakeConnector : IEngineConnector
    {
        public readonly List<ConnectRequest> Requests = new();
        public readonly List<FakeInstallSession> Sessions = new();
        public ConnectionOutcome Outcome = ConnectionOutcome.Connected;
        public Action<FakeInstallSession>? Configure;
        public Task<ConnectionAttempt> ConnectAsync(ConnectRequest request, CancellationToken token)
        {
            Requests.Add(request);
            if (Outcome != ConnectionOutcome.Connected) return Task.FromResult(new ConnectionAttempt(Outcome, Reason: "Administrator permission was declined. You can retry."));
            var session = new FakeInstallSession { SessionId = request.SessionId };
            Configure?.Invoke(session);
            Sessions.Add(session);
            return Task.FromResult(new ConnectionAttempt(ConnectionOutcome.Connected, session));
        }
    }

    // The first connection waits for the test; later ones go straight through.
    private sealed class FirstHeldConnector : IEngineConnector
    {
        public readonly FakeConnector Inner = new();
        public readonly TaskCompletionSource Release = new(TaskCreationOptions.RunContinuationsAsynchronously);
        private int calls;
        public async Task<ConnectionAttempt> ConnectAsync(ConnectRequest request, CancellationToken token)
        {
            if (Interlocked.Increment(ref calls) == 1) await Release.Task;
            return await Inner.ConnectAsync(request, token);
        }
    }

    private sealed class FixedClock : TimeProvider
    {
        public DateTimeOffset Now = new(2026, 10, 16, 15, 43, 22, TimeSpan.Zero);
        public override DateTimeOffset GetUtcNow() => Now;
    }

    private sealed class HeldConnector : IEngineConnector
    {
        public readonly TaskCompletionSource<ConnectionAttempt> Answer = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public Task<ConnectionAttempt> ConnectAsync(ConnectRequest request, CancellationToken token) => Answer.Task;
    }

    // Native E2E runs 38923119161 and 38931058878 spent about two minutes in
    // the plan check. The window says how long the check has run, so the
    // person sees it is still working; the time stops with the check.
    [Fact]
    public async Task ThePlanCheckShowsHowLongItHasRun()
    {
        var clock = new FixedClock();
        var connector = new HeldConnector();
        await using var gate = new InstallGate(connector, Brand, clock);
        Assert.Null(gate.CheckElapsed);
        var preparing = gate.PrepareAsync(Plan());
        Assert.Equal(InstallGateState.Preparing, gate.State);
        Assert.Equal(TimeSpan.Zero, gate.CheckElapsed);
        Assert.Equal(InstallGateText.Checking, InstallGateText.Status(gate.State, gate.Reason, gate.CheckElapsed));
        clock.Now += TimeSpan.FromSeconds(45.6);
        Assert.StartsWith(InstallGateText.Checking + " (45 s). ", InstallGateText.Status(gate.State, gate.Reason, gate.CheckElapsed));
        clock.Now += TimeSpan.FromSeconds(80);
        string status = InstallGateText.Status(gate.State, gate.Reason, gate.CheckElapsed);
        Assert.StartsWith(InstallGateText.Checking + " (2 min 05 s). ", status);
        Assert.Contains("Nothing changes until you confirm.", status);
        connector.Answer.SetResult(new ConnectionAttempt(ConnectionOutcome.PermissionDeclined, Reason: "Administrator permission was declined. You can retry."));
        await preparing;
        Assert.Equal(InstallGateState.Refused, gate.State);
        Assert.Null(gate.CheckElapsed);
        Assert.Equal("Administrator permission was declined. You can retry.", InstallGateText.Status(gate.State, gate.Reason, gate.CheckElapsed));
    }

    // #294: the plan check may use the engine process the assessment already
    // elevated, so a standard account types one password for the install. The
    // session is new each time.
    [Fact]
    public async Task ThePlanCheckAsksForANewSessionFromTheAssessmentEngine()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.PrepareAsync(Plan());
        Assert.Equal(2, connector.Requests.Count);
        Assert.All(connector.Requests, request => Assert.True(request.Install && request.FromAssessment));
        Assert.NotEqual(connector.Requests[0].SessionId, connector.Requests[1].SessionId);
    }

    [Fact]
    public async Task OnlyAMatchingEngineGrantEnablesInstall()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        Assert.False(gate.CanInstall);
        await gate.PrepareAsync(Plan());
        var request = Assert.Single(connector.Requests);
        Assert.True(request.Install);
        Assert.Equal(InstallGateState.Granted, gate.State);
        Assert.True(gate.CanInstall);
        Assert.Equal("public synthetic password", Assert.Single(connector.Sessions[0].Plans).Password);
        Assert.Equal(0, connector.Sessions[0].Disposed);
    }

    // The review page lists the warnings of the grant that Install would confirm (#717).
    [Fact]
    public async Task GraphicsWarningsShowOnlyWhileTheirGrantStands()
    {
        const string warning = "The engine's graphics card warning.";
        var connector = new FakeConnector
        {
            Configure = session =>
            {
                var plain = session.Grant;
                session.Grant = (plan, id) => { var grant = plain(plan, id); grant.GraphicsWarnings = new() { warning }; return grant; };
            },
        };
        await using var gate = new InstallGate(connector, Brand);
        Assert.Empty(gate.GraphicsWarnings);
        await gate.PrepareAsync(Plan());
        Assert.Equal(new[] { warning }, gate.GraphicsWarnings);
        await gate.InvalidateAsync();
        Assert.Empty(gate.GraphicsWarnings);
    }

    [Fact]
    public async Task AnEditedProfileMappingRequiresTheExactAccountsInANewGrant()
    {
        var plan = Plan();
        plan.ProfileAccounts = new() { new() { WindowsDir = "田中", LinuxUser = "tanaka" } };
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(plan);
        Assert.False(gate.CanInstall); // A grant omitting the edited mapping is not this plan.
        Assert.Contains("profile accounts", gate.Reason);
        connector.Configure = session =>
        {
            var original = session.Grant;
            session.Grant = (draft, id) =>
            {
                var grant = original(draft, id);
                grant.ProfileAccounts = draft.ProfileAccounts!.Select(account => new ProfileAccount { WindowsDir = account.WindowsDir, LinuxUser = account.LinuxUser }).ToList();
                return grant;
            };
        };
        await gate.PrepareAsync(plan);
        Assert.True(gate.CanInstall);
        Assert.NotEqual(connector.Requests[0].SessionId, connector.Requests[1].SessionId);
    }

    public static TheoryData<string> Mismatches() => new() { "session", "brand", "intent", "image", "storage", "size", "encryption", "schema" };

    [Theory]
    [MemberData(nameof(Mismatches))]
    public async Task AGrantForAnotherPlanOrSessionIsRefused(string field)
    {
        var connector = new FakeConnector
        {
            Configure = session =>
            {
                var original = session.Grant;
                session.Grant = (plan, id) =>
                {
                    var grant = original(plan, id);
                    switch (field)
                    {
                        case "session": grant.Session = "ffffffffffffffffffffffffffffffff"; break;
                        case "brand": grant.BrandId = "other-brand"; break;
                        case "intent": grant.IntentId = "NOT-HEX"; break;
                        case "image": grant.ImageRef = "ghcr.io/example/other:latest"; break;
                        case "storage": grant.StorageDrive = "E"; break;
                        case "size": grant.DiskSizeGB = 41; break;
                        case "encryption": grant.Encryption = "luks-passphrase"; break;
                        case "schema": grant.SchemaVersion = 2; break;
                    }
                    return grant;
                };
            }
        };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        Assert.Equal(InstallGateState.Refused, gate.State);
        Assert.False(gate.CanInstall);
        Assert.Equal(1, connector.Sessions[0].Disposed);
    }

    // Native E2E run 38849303170: the engine's plan check outlasted the
    // shell's deadline, and closing the busy engine's session then failed
    // too. That second exception escaped PrepareAsync and left the gate in
    // Preparing with no reason, so the form stayed disabled with no error.
    [Fact]
    public async Task APlanCheckTimeoutWhoseCleanupFailsIsARefusalWithAReason()
    {
        var connector = new FakeConnector
        {
            Configure = session =>
            {
                session.Refusal = new OperationCanceledException();
                session.DisposeFailure = new IOException("Engine cleanup is still pending; do not reboot");
            },
        };
        await using var gate = new InstallGate(connector, Brand);
        int changes = 0;
        gate.Changed += () => changes++;
        await gate.PrepareAsync(Plan());
        Assert.Equal(InstallGateState.Refused, gate.State);
        Assert.False(gate.CanInstall);
        Assert.Contains("did not finish checking this plan in time", gate.Reason);
        Assert.Contains("Engine cleanup is still pending", gate.Reason);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        Assert.True(changes >= 1);
    }

    [Fact]
    public async Task ARefusalWhoseCleanupFailsKeepsBothReasons()
    {
        var connector = new FakeConnector
        {
            Configure = session =>
            {
                session.Refusal = new InvalidDataException("native install observations refused");
                session.DisposeFailure = new IOException("Engine cleanup is still pending; do not reboot");
            },
        };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        Assert.Equal(InstallGateState.Refused, gate.State);
        Assert.Contains("native install observations refused", gate.Reason);
        Assert.Contains("Engine cleanup is still pending", gate.Reason);
    }

    [Fact]
    public async Task EngineRefusalAndDeclinedPermissionKeepInstallDisabled()
    {
        var refused = new FakeConnector { Configure = session => session.Refusal = new InvalidDataException("TPM auto-unlock is not available yet") };
        await using (var gate = new InstallGate(refused, Brand))
        {
            await gate.PrepareAsync(Plan());
            Assert.Equal(InstallGateState.Refused, gate.State);
            Assert.Equal("TPM auto-unlock is not available yet", gate.Reason);
            Assert.False(gate.CanInstall);
            Assert.Equal(1, refused.Sessions[0].Disposed);
            await Assert.ThrowsAsync<InvalidOperationException>(() => gate.ConfirmAsync(Steps));
        }
        var declined = new FakeConnector { Outcome = ConnectionOutcome.PermissionDeclined };
        await using (var gate = new InstallGate(declined, Brand))
        {
            await gate.PrepareAsync(Plan());
            Assert.Equal(InstallGateState.Refused, gate.State);
            Assert.Contains("declined", gate.Reason);
            Assert.False(gate.CanInstall);
        }
    }

    [Fact]
    public async Task AChangedPlanDiscardsTheGrantAndItsSession()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.InvalidateAsync();
        Assert.Equal(InstallGateState.Idle, gate.State);
        Assert.False(gate.CanInstall);
        Assert.Null(gate.Grant);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.ConfirmAsync(Steps));
        Assert.Empty(connector.Sessions[0].Confirmed);
        // A new plan uses a new session identity and a new elevation.
        await gate.PrepareAsync(Plan());
        Assert.Equal(2, connector.Requests.Count);
        Assert.NotEqual(connector.Requests[0].SessionId, connector.Requests[1].SessionId);
    }

    // A fallback choice changes the plan while an earlier check still runs. The
    // plain PrepareAsync returns at once then, and the old check is discarded
    // with nothing checking the new plan.
    [Fact]
    public async Task AChangedPlanIsCheckedAgainAfterARunningCheckEnds()
    {
        var connector = new FirstHeldConnector();
        await using var gate = new InstallGate(connector, Brand);
        var seen = new List<InstallGateState>();
        gate.Changed += () => seen.Add(gate.State);
        var running = gate.PrepareAsync(Plan());
        Assert.Equal(InstallGateState.Preparing, gate.State);
        await gate.PrepareAsync(Plan());
        Assert.Empty(connector.Inner.Requests);
        var changed = Plan();
        changed.SwitchKeep = true;
        var replacing = gate.ReplaceAsync(changed);
        Assert.False(replacing.IsCompleted);
        connector.Release.SetResult();
        await running;
        await replacing;
        Assert.Equal(2, connector.Inner.Requests.Count);
        Assert.Equal(InstallGateState.Granted, gate.State);
        Assert.True(gate.CanInstall);
        Assert.Equal(connector.Inner.Requests[1].SessionId, gate.Grant!.Session);
        Assert.True(gate.SwitchKeep);
        Assert.True(Assert.Single(connector.Inner.Sessions[1].Plans).SwitchKeep);
        // The view is told when each check starts, also the one that waited.
        Assert.Equal(2, seen.Count(state => state == InstallGateState.Preparing));
        Assert.Equal(1, connector.Inner.Sessions[0].Disposed);
        Assert.Equal(0, connector.Inner.Sessions[1].Disposed);
    }

    [Fact]
    public async Task ConfirmingSendsTheGrantOnceAndKeepsAStartedSession()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        var grant = gate.Grant!;
        await gate.ConfirmAsync(Steps);
        Assert.Equal(InstallGateState.Started, gate.State);
        Assert.Same(grant, Assert.Single(connector.Sessions[0].Confirmed));
        Assert.False(gate.CanInstall);
        await gate.InvalidateAsync();
        Assert.Equal(InstallGateState.Started, gate.State);
        Assert.Equal(0, connector.Sessions[0].Disposed);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.ConfirmAsync(Steps));
        Assert.Single(connector.Sessions[0].Confirmed);
    }

    [Fact]
    public async Task AFailedConfirmationNeedsANewPlan()
    {
        var connector = new FakeConnector { Configure = session => session.ConfirmFailure = new InvalidDataException("native install observations changed") };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.Equal("native install observations changed", gate.Reason);
        Assert.False(gate.CanInstall);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.ConfirmAsync(Steps));
    }

    [Fact]
    public async Task ProgressEventsDriveTheConfirmedInstallToItsEnd()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        int changes = 0;
        gate.Changed += () => changes++;
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        var session = connector.Sessions[0];
        foreach (var update in InstallProgressTests.Replay("success.ndjson")) session.Emit(update);
        Assert.Equal(InstallGateState.Finished, gate.State);
        Assert.True(gate.Progress!.Done);
        Assert.True(changes > 10);
        await gate.CancelAsync();
        Assert.Equal(InstallGateState.Finished, gate.State);
        Assert.Equal(0, connector.Sessions[0].Cancels);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.ConfirmAsync(Steps));
        await gate.RebootAsync();
        Assert.Equal(1, session.Restarts);
    }

    [Fact]
    public async Task AFailedInstallShowsTheEngineErrorAndCannotRestart()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        foreach (var update in InstallProgressTests.Replay("failure-after-arm.ndjson")) connector.Sessions[0].Emit(update);
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.Equal("public synthetic step failure", gate.Reason);
        Assert.True(gate.Progress!.PastArm);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.RebootAsync());
        Assert.Equal(0, connector.Sessions[0].Restarts);
    }

    [Theory]
    [InlineData("failure-before-changes.ndjson")]
    [InlineData("failure-before-arm.ndjson")]
    [InlineData("failure-after-arm.ndjson")]
    public async Task BackLeavesAFailedInstallAndANewCheckCanStart(string stream)
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        MigratePage Page() => MigrateFlow.Page(new(ConnectionState.Ready, StartupRoute.Assessment, true, gate.State, gate.Progress is not null, MigratePage.Review));
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        // A running install does not end this way.
        await gate.LeaveFailureAsync();
        Assert.Equal(InstallGateState.Started, gate.State);
        Assert.False(gate.CanLeaveFailure);
        Assert.True(gate.CanCancel);
        foreach (var update in InstallProgressTests.Replay(stream)) connector.Sessions[0].Emit(update);
        Assert.Equal(MigratePage.Progress, Page());
        Assert.True(gate.CanLeaveFailure);
        Assert.False(gate.CanCancel);
        Assert.Equal(InstallProgressText.FailedTitle(new Branding()), InstallProgressText.Head(gate, new Branding()).Title);
        await gate.LeaveFailureAsync();
        Assert.Equal(InstallGateState.Idle, gate.State);
        Assert.Null(gate.Progress);
        Assert.Equal("", gate.Reason);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        Assert.Equal(MigratePage.Review, Page());
        await gate.PrepareAsync(Plan());
        Assert.True(gate.CanInstall);
    }

    // A cancel that did not finish says nothing about the engine: the install
    // may still run. Closing its session or checking a new plan now would
    // put a second install beside it.
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task ACancelThatDidNotFinishKeepsTheInstallItsSession(bool requestFailed)
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        var session = connector.Sessions[0];
        session.Emit(InstallProgressTests.Replay("success.ndjson").First());
        var failure = new TimeoutException("no answer from the engine");
        if (requestFailed) session.CancelFailure = failure; else session.StatusFailure = failure;
        await gate.CancelAsync();
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.Equal(failure.Message, gate.Reason);
        Assert.False(gate.CanLeaveFailure);
        Assert.True(gate.CanCancel);
        // The page keeps the step that runs, and does not say that it stopped.
        var head = InstallProgressText.Head(gate, new Branding());
        Assert.NotEqual(InstallProgressText.FailedTitle(new Branding()), head.Title);
        Assert.NotEqual(InstallProgressText.Title(new Branding()), head.Title);
        Assert.Equal(gate.Progress!.StepLabel, head.Step);
        await gate.LeaveFailureAsync();
        await gate.PrepareAsync(Plan());
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.NotNull(gate.Progress);
        Assert.Equal(0, session.Disposed);
        Assert.Single(connector.Requests);
        // Cancel is still there, and works once the engine answers.
        session.CancelFailure = session.StatusFailure = null;
        await gate.CancelAsync();
        Assert.Equal(InstallGateState.Cancelled, gate.State);
        Assert.Equal(2, session.Cancels);
        Assert.Equal(1, session.Disposed);
    }

    // The install that a cancel did not stop reports its own end.
    [Theory]
    [InlineData("failure-after-arm.ndjson", InstallGateState.Failed)]
    [InlineData("success.ndjson", InstallGateState.Finished)]
    public async Task TheEndOfTheInstallStillShowsAfterACancelThatDidNotFinish(string stream, InstallGateState end)
    {
        var connector = new FakeConnector { Configure = session => session.CancelFailure = new TimeoutException("no answer from the engine") };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        await gate.CancelAsync();
        foreach (var update in InstallProgressTests.Replay(stream)) connector.Sessions[0].Emit(update);
        Assert.Equal(end, gate.State);
        await gate.LeaveFailureAsync();
        Assert.Equal(end == InstallGateState.Failed ? InstallGateState.Idle : end, gate.State);
    }

    // The engine said that the install stopped; only its session did not
    // close. Nothing runs any more, so Back is right.
    [Fact]
    public async Task AStoppedInstallWhoseSessionDidNotCloseCanBeLeft()
    {
        var connector = new FakeConnector { Configure = session => session.DisposeFailure = new TimeoutException("the engine did not close") };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        await gate.CancelAsync();
        Assert.Equal(InstallGateState.Failed, gate.State);
        Assert.True(gate.CanLeaveFailure);
        await gate.LeaveFailureAsync();
        Assert.Equal(InstallGateState.Idle, gate.State);
    }

    // The install ended while its cancel was on the way: the prepared restart
    // is there, so the done page shows, not a failed cancel.
    [Fact]
    public async Task AnInstallThatEndedBeforeItsCancelFailedIsFinished()
    {
        var connector = new FakeConnector();
        connector.Configure = session =>
        {
            session.CancelFailure = new InvalidOperationException("no install runs");
            session.Cancelling = () => { foreach (var update in InstallProgressTests.Replay("success.ndjson")) session.Emit(update); };
        };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        await gate.CancelAsync();
        Assert.Equal(InstallGateState.Finished, gate.State);
    }

    // The install failed or finished while its cancel was on the way. The
    // engine then reports it stopped, and that end shows, not a cancel. The
    // status can arrive before the last event, or the poll can fail after it.
    [Theory]
    [InlineData("failure-after-arm.ndjson", InstallGateState.Failed, "event")]
    [InlineData("failure-after-arm.ndjson", InstallGateState.Failed, "status")]
    [InlineData("failure-after-arm.ndjson", InstallGateState.Failed, "event, then no status")]
    [InlineData("success.ndjson", InstallGateState.Finished, "event")]
    [InlineData("success.ndjson", InstallGateState.Finished, "status")]
    [InlineData("success.ndjson", InstallGateState.Finished, "event, then no status")]
    public async Task ACancelDoesNotHideTheEndOfTheInstall(string stream, InstallGateState end, string seen)
    {
        var updates = InstallProgressTests.Replay(stream).ToArray();
        var last = updates[^1];
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        var session = connector.Sessions[0];
        foreach (var update in updates[..^1]) session.Emit(update);
        string[] changes = gate.Progress!.HostChanges.ToArray();
        double reached = gate.Progress.Percent;
        session.Stopped = new InstallStatus { Done = last.Done, Error = last.Error };
        if (seen != "status") session.Cancelling = () => session.Emit(last);
        if (seen == "event, then no status") session.StatusFailure = new TimeoutException("no answer from the engine");
        else session.Running = new Queue<bool>(new[] { true, false });
        await gate.CancelAsync();
        // The last event can still come after the status.
        session.Emit(last);
        Assert.Equal(end, gate.State);
        Assert.Equal(last.Error, gate.Progress!.Error);
        Assert.Equal(changes, gate.Progress.HostChanges);
        Assert.Equal(last.Done ? 100 : reached, gate.Progress.Percent);
        Assert.Equal(end == InstallGateState.Failed ? MigratePage.Progress : MigratePage.Done,
            MigrateFlow.Page(new(ConnectionState.Ready, StartupRoute.Assessment, true, gate.State, gate.Progress is not null, MigratePage.Review)));
        Assert.False(gate.CanCancel);
        Assert.Equal(0, session.Disposed);
        if (end == InstallGateState.Finished)
        {
            await gate.RebootAsync();
            Assert.Equal(1, session.Restarts);
            return;
        }
        Assert.Equal(last.Error, gate.Reason);
        Assert.True(gate.CanLeaveFailure);
        await gate.LeaveFailureAsync();
        Assert.Equal(InstallGateState.Idle, gate.State);
        Assert.Equal(1, session.Disposed);
    }

    // The same for a confirmation whose answer was lost after the install ended.
    [Theory]
    [InlineData("failure-after-arm.ndjson", InstallGateState.Failed)]
    [InlineData("success.ndjson", InstallGateState.Finished)]
    public async Task ALostConfirmationDoesNotHideTheEndOfTheInstall(string stream, InstallGateState end)
    {
        var updates = InstallProgressTests.Replay(stream).ToArray();
        var connector = new FakeConnector();
        connector.Configure = session =>
        {
            session.ConfirmFailure = new TimeoutException("no answer from the engine");
            session.Confirming = () => { foreach (var update in updates) session.Emit(update); };
        };
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        Assert.Equal(end, gate.State);
        Assert.NotNull(gate.Progress);
        Assert.Equal(updates[^1].Error ?? "", gate.Reason);
        Assert.Equal(0, connector.Sessions[0].Disposed);
    }

    [Fact]
    public async Task CancelGoesThroughTheSessionAndWaitsForTheInstallToStop()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        await gate.ConfirmAsync(Steps);
        var session = connector.Sessions[0];
        session.Emit(InstallProgressTests.Replay("success.ndjson").First());
        session.Running = new Queue<bool>(new[] { true, true, false });
        await gate.CancelAsync();
        Assert.Equal(InstallGateState.Cancelled, gate.State);
        Assert.Equal(1, session.Cancels);
        Assert.Empty(session.Running);
        Assert.Equal(1, session.Disposed);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.RebootAsync());
        // Events after the cancel completed cannot revive the install view.
        session.Emit(InstallProgressTests.Replay("success.ndjson").Last());
        Assert.Equal(InstallGateState.Cancelled, gate.State);
    }

    [Fact]
    public async Task NoProgressOrRestartBeforeConsent()
    {
        var connector = new FakeConnector();
        await using var gate = new InstallGate(connector, Brand);
        await gate.PrepareAsync(Plan());
        connector.Sessions[0].Emit(InstallProgressTests.Replay("success.ndjson").Last());
        Assert.Equal(InstallGateState.Granted, gate.State);
        Assert.Null(gate.Progress);
        await gate.CancelAsync();
        Assert.Equal(0, connector.Sessions[0].Cancels);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.RebootAsync());
    }
}
