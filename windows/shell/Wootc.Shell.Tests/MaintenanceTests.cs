using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class MaintenanceGateTests
{
    private const string Brand = "fixture-brand";
    private const string Intent = "0123456789abcdef0123456789abcdef";

    internal sealed class FakeMaintenanceSession : IMaintenanceEngineSession
    {
        public string SessionId = "";
        public UninstallInfo Info = new() { Found = true, StorageDrive = "D", DiskPath = @"D:\wootc\disks\root.disk", DiskSizeGB = 64, OnDedicatedVol = true, ReclaimGB = 80, VolumeLabel = "wootc-data", Deployed = true };
        public BootRepairReport Boot = new() { BootState = "wootc-listed", CanRestoreWindows = true, CanRepairBoot = true };
        public Func<NativeMaintenancePlan, string, NativeMaintenanceGrant> Grant = (plan, session) => new NativeMaintenanceGrant
        {
            SchemaVersion = 1, Session = session, BrandId = Brand, IntentId = Intent, Action = plan.Action,
            DeleteRootDisk = plan.DeleteRootDisk, RemovePartition = plan.RemovePartition, RemoveLinux = plan.RemoveLinux, DiskPath = @"D:\wootc\disks\root.disk", StorageDrive = "D", VolumeLabel = "wootc-data",
        };
        public Exception? Refusal, ConfirmFailure;
        public readonly List<NativeMaintenancePlan> Plans = new();
        public readonly List<NativeMaintenanceGrant> Confirmed = new();
        public int Inspections, Disposed;
        public Task<UninstallInfo> ReadUninstallInfoAsync(CancellationToken token) => Task.FromResult(Info);
        public Task<BootRepairReport> InspectBootAsync(CancellationToken token) { Inspections++; return Task.FromResult(Boot); }
        public Task<NativeMaintenanceGrant> PrepareMaintenanceAsync(NativeMaintenancePlan plan, CancellationToken token)
        {
            Plans.Add(plan);
            return Refusal is null ? Task.FromResult(Grant(plan, SessionId)) : Task.FromException<NativeMaintenanceGrant>(Refusal);
        }
        public string? Notice;
        public Task<string?> ConfirmMaintenanceAsync(NativeMaintenanceGrant grant, CancellationToken token)
        {
            Confirmed.Add(grant);
            return ConfirmFailure is null ? Task.FromResult(Notice) : Task.FromException<string?>(ConfirmFailure);
        }
        public Task<StartupSnapshot> ReadStartupAsync(CancellationToken token) => throw new InvalidOperationException("A maintenance session has no startup read");
        public ValueTask DisposeAsync() { Disposed++; return ValueTask.CompletedTask; }
    }

    internal sealed class FakeConnector : IEngineConnector
    {
        public readonly List<ConnectRequest> Requests = new();
        public readonly List<FakeMaintenanceSession> Sessions = new();
        public ConnectionOutcome Outcome = ConnectionOutcome.Connected;
        public Action<FakeMaintenanceSession>? Configure;
        public Task<ConnectionAttempt> ConnectAsync(ConnectRequest request, CancellationToken token)
        {
            Requests.Add(request);
            if (Outcome != ConnectionOutcome.Connected) return Task.FromResult(new ConnectionAttempt(Outcome, Reason: "Administrator permission was declined. You can retry."));
            var session = new FakeMaintenanceSession { SessionId = request.SessionId };
            Configure?.Invoke(session);
            Sessions.Add(session);
            return Task.FromResult(new ConnectionAttempt(ConnectionOutcome.Connected, session));
        }
    }

    private static NativeMaintenancePlan Plan(string action, bool delete = false, bool partition = false) => new() { Action = action, DeleteRootDisk = delete, RemovePartition = partition };

    [Fact]
    public async Task AnActionNeedsAnOpenInstallSessionAndAMatchingGrant()
    {
        var connector = new FakeConnector();
        await using var gate = new MaintenanceGate(connector, Brand);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.PrepareAsync(Plan(MaintenanceActions.Uninstall)));
        Assert.Empty(connector.Requests);
        await gate.OpenAsync();
        Assert.True(Assert.Single(connector.Requests).Install);
        Assert.Equal(MaintenanceGateState.Observed, gate.State);
        Assert.Equal(@"D:\wootc\disks\root.disk", gate.Info!.DiskPath);
        Assert.Equal(1, connector.Sessions[0].Inspections);
        Assert.False(gate.CanConfirm);
        await gate.PrepareAsync(Plan(MaintenanceActions.Uninstall, delete: true));
        Assert.True(gate.CanConfirm);
        Assert.Empty(connector.Sessions[0].Confirmed);
        await gate.ConfirmAsync();
        var confirmed = Assert.Single(connector.Sessions[0].Confirmed);
        Assert.True(confirmed.DeleteRootDisk);
        Assert.Equal(MaintenanceGateState.Completed, gate.State);
        Assert.Equal(MaintenanceActions.Uninstall, gate.CompletedAction);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        // A used session cannot take a second plan; a new action reopens.
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.PrepareAsync(Plan(MaintenanceActions.RepairBoot)));
        await gate.OpenAsync();
        Assert.Equal(2, connector.Requests.Count);
        Assert.NotEqual(connector.Requests[0].SessionId, connector.Requests[1].SessionId);
    }

    public static TheoryData<string> Mismatches() => new() { "session", "brand", "intent", "schema", "action", "delete", "partition", "linux" };

    [Theory]
    [MemberData(nameof(Mismatches))]
    public async Task AGrantForAnotherPlanOrSessionIsRefused(string field)
    {
        var connector = new FakeConnector
        {
            Configure = session =>
            {
                var granted = session.Grant;
                session.Grant = (plan, id) =>
                {
                    var grant = granted(plan, id);
                    switch (field)
                    {
                        case "session": grant.Session = new string('f', 32); break;
                        case "brand": grant.BrandId = "another-brand"; break;
                        case "intent": grant.IntentId = "not-an-intent"; break;
                        case "schema": grant.SchemaVersion = 2; break;
                        case "action": grant.Action = MaintenanceActions.RepairBoot; break;
                        case "delete": grant.DeleteRootDisk = true; break;
                        case "partition": grant.RemovePartition = true; break;
                        case "linux": grant.RemoveLinux = true; break;
                    }
                    return grant;
                };
            },
        };
        await using var gate = new MaintenanceGate(connector, Brand);
        await gate.OpenAsync();
        await gate.PrepareAsync(Plan(MaintenanceActions.Uninstall));
        Assert.Equal(MaintenanceGateState.Refused, gate.State);
        Assert.False(gate.CanConfirm);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        Assert.Empty(connector.Sessions[0].Confirmed);
    }

    [Fact]
    public async Task DecliningOrARefusalClosesTheSessionAndAFailureIsReported()
    {
        var connector = new FakeConnector();
        await using var gate = new MaintenanceGate(connector, Brand);
        await gate.OpenAsync();
        await gate.PrepareAsync(Plan(MaintenanceActions.Uninstall));
        await gate.DeclineAsync();
        Assert.Equal(MaintenanceGateState.Idle, gate.State);
        Assert.Equal(1, connector.Sessions[0].Disposed);
        Assert.Empty(connector.Sessions[0].Confirmed);

        connector.Configure = session => session.Refusal = new InvalidDataException("repair refused, nothing was changed: synthetic");
        await gate.OpenAsync();
        await gate.PrepareAsync(Plan(MaintenanceActions.RepairBoot));
        Assert.Equal(MaintenanceGateState.Refused, gate.State);
        Assert.Equal("repair refused, nothing was changed: synthetic", gate.Reason);

        connector.Configure = session => { session.ConfirmFailure = new InvalidDataException("synthetic repair failure"); session.Boot = new BootRepairReport { BootState = "windows-only" }; };
        await gate.OpenAsync();
        await gate.PrepareAsync(Plan(MaintenanceActions.RepairBoot));
        await gate.ConfirmAsync();
        Assert.Equal(MaintenanceGateState.Failed, gate.State);
        Assert.Equal("synthetic repair failure", gate.Reason);
        Assert.Equal(MaintenanceActions.RepairBoot, gate.LastAction);
        // The boot check is read again after a boot action, as the legacy screen did.
        Assert.Equal(2, connector.Sessions[2].Inspections);
        Assert.Equal(1, connector.Sessions[2].Disposed);
    }

    [Fact]
    public async Task ADeclinedPermissionLeavesNothingOpen()
    {
        var connector = new FakeConnector { Outcome = ConnectionOutcome.PermissionDeclined };
        await using var gate = new MaintenanceGate(connector, Brand);
        await gate.OpenAsync();
        Assert.Equal(MaintenanceGateState.Refused, gate.State);
        Assert.Null(gate.Info);
        Assert.Contains("declined", gate.Reason);
    }
}

public sealed class MaintenanceScreenTests
{
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS" };
    private static StartupSnapshot Snapshot(string lifecycle = "", RecoveryVerdict? verdict = null) =>
        new(new InstallStatus { Existing = true }, verdict, new LifecycleState { State = lifecycle, PhaseId = lifecycle == "failed" ? "installer.synthetic" : null });

    private static async Task<MaintenanceGate> Opened(Action<MaintenanceGateTests.FakeMaintenanceSession>? configure = null)
    {
        var gate = new MaintenanceGate(new MaintenanceGateTests.FakeConnector { Configure = configure }, "fixture-brand");
        await gate.OpenAsync();
        return gate;
    }

    private static string Line(MaintenanceView view, string id) => Assert.Single(view.Lines, line => line.Id == id).Text;
    private static bool Enabled(MaintenanceView view, string id) => Assert.Single(view.Buttons, button => button.Id == id).Enabled;

    [Fact]
    public async Task ManageShowsTheInstallationOnlyAfterTheSessionReadIt()
    {
        var before = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("failed"), null, Brand, id => id == "installer.synthetic" ? "Synthetic step" : id)!;
        Assert.Equal("Manage Fixture OS", Line(before, "ManageTitle"));
        Assert.Contains("(stopped at \"Synthetic step\")", Line(before, "ManageFailedAttempt"));
        Assert.Contains(SwitchStrings.GoBack, Line(before, "ManageFailedAttempt"), StringComparison.Ordinal);
        Assert.DoesNotContain(before.Lines, line => line.Id == "ManageCardTitle");
        Assert.False(Enabled(before, "UninstallLinux"));
        Assert.True(Enabled(before, "ReadInstallation"));
        Assert.False(before.OfferDeleteData);

        await using var gate = await Opened();
        var after = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), gate, Brand, id => id)!;
        Assert.Equal(@"D:\wootc\disks\root.disk (64 GB)", Line(after, "ManageCardTitle"));
        Assert.Equal("Fixture OS boot verified", Line(after, "ManageInstalledTitle"));
        Assert.True(Enabled(after, "UninstallLinux"));
        Assert.Equal(SwitchStrings.GoBack, Assert.Single(after.Buttons, button => button.Id == "UninstallLinux").Label);
        Assert.True(Enabled(after, "RestartIntoLinux"));
        Assert.False(Enabled(after, "ReadInstallation"));
        Assert.True(after.OfferDeleteData);
        Assert.True(after.OfferPartition);
        Assert.DoesNotContain(after.Lines, line => line.Id == "ManageFailedAttempt");
    }

    [Theory]
    [InlineData("verified", true)]
    [InlineData("missing", false)]
    [InlineData("mismatch", false)]
    public async Task InstalledFactsExposeOnlyActualVerifiedBootAssessment(string verdict, bool visible)
    {
        await using var gate = await Opened(session => session.Info.BootEvidence = new FirstBootAssessment
        {
            Verdict = verdict, Kernel = "6.12.1", SourceImageRef = "ghcr.io/example/linux:stable", BootId = "01234567-89ab-cdef-0123-456789abcdef",
            Bridge = new FirstBootBridge { BoundFolders = 4, MatchedUsers = 2, BitlockerUnlocked = true },
        });
        var view = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), gate, Brand, id => id)!;
        var facts = view.Lines.Where(line => line.ReadOnlyValue).ToArray();
        Assert.Equal(visible ? 4 : 0, facts.Length);
        if (!visible) return;
        Assert.Equal("6.12.1", Line(view, "InstalledBootKernel"));
        Assert.Equal("ghcr.io/example/linux:stable", Line(view, "InstalledBootSource"));
        Assert.Equal("boundFolders=4;matchedUsers=2;bitlockerUnlocked=true", Line(view, "InstalledBootBridge"));
        Assert.Equal("01234567-89ab-cdef-0123-456789abcdef", Line(view, "InstalledBootId"));
    }

    // Drive mode starts on a Manage screen whose gate is not open: Move is not
    // there until the installation is read, which the view does first.
    [Fact]
    public async Task MoveIsOfferedOnlyAfterTheGateReadTheInstallation()
    {
        var unopened = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), null, Brand, id => id)!;
        Assert.DoesNotContain(unopened.Buttons, button => button.Id == "MoveLinux");
        Assert.Contains(unopened.Buttons, button => button.Id == "ReadInstallation");
        await using var waiting = await Opened(session => { session.Info.LinuxRoom = true; session.Info.LinuxRoomGB = 41; });
        Assert.True(Enabled(MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), waiting, Brand, id => id)!, "MoveLinux"));
    }

    // "Replace Windows" stage 3 (media-writer#35): offered only while a
    // verified space waits for a Linux that has started but not moved.
    [Fact]
    public async Task ManageOffersTheMoveOnlyIntoAWaitingRoom()
    {
        await using var waiting = await Opened(session => { session.Info.LinuxRoom = true; session.Info.LinuxRoomGB = 41; });
        var view = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), waiting, Brand, id => id)!;
        Assert.Equal("Fixture OS can move into the space set aside for it", Line(view, "ManageMoveTitle"));
        Assert.True(Enabled(view, "MoveLinux"));
        Assert.Equal("Move Fixture OS…", Assert.Single(view.Buttons, button => button.Id == "MoveLinux").Label);

        await using var moved = await Opened(session => { session.Info.LinuxRoom = true; session.Info.LinuxRoomGB = 41; session.Info.LinuxInRoom = true; });
        Assert.DoesNotContain(MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), moved, Brand, id => id)!.Buttons, button => button.Id == "MoveLinux");
        await using var none = await Opened();
        Assert.DoesNotContain(MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), none, Brand, id => id)!.Buttons, button => button.Id == "MoveLinux");
        await using var notStarted = await Opened(session => { session.Info.LinuxRoom = true; session.Info.LinuxRoomGB = 41; session.Info.Deployed = false; });
        Assert.DoesNotContain(MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), notStarted, Brand, id => id)!.Buttons, button => button.Id == "MoveLinux");

        var grant = new NativeMaintenanceGrant { Action = MaintenanceActions.MoveLinux, LinuxRoomGB = 41 };
        string question = MaintenanceText.Confirmation(grant, false, Brand)!;
        Assert.Contains("41 GB", question);
        Assert.Contains("Windows and your files stay", question);
        Assert.DoesNotContain("partition", question, StringComparison.OrdinalIgnoreCase);
        Assert.Equal("", MaintenanceText.Outcome(MaintenanceActions.MoveLinux, false, Brand, null));
    }

    // #609: once Linux runs from the space, one choice deletes it and gives
    // the space back. It replaces the plain give-back, which the engine refuses.
    [Fact]
    public async Task ManageOffersToRemoveALinuxThatMoved()
    {
        await using var gate = await Opened(session => { session.Info.LinuxRoom = true; session.Info.LinuxRoomGB = 41; session.Info.LinuxInRoom = true; });
        var view = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), gate, Brand, id => id)!;
        Assert.True(view.OfferRemoveLinux);
        Assert.False(view.OfferPartition);
        var unchosen = MaintenanceText.UninstallPlan(gate.Info!, deleteData: false, giveBack: false, removeLinux: false);
        Assert.False(unchosen.RemoveLinux || unchosen.RemovePartition);
        await gate.PrepareAsync(MaintenanceText.UninstallPlan(gate.Info!, deleteData: false, giveBack: false, removeLinux: true));
        Assert.True(gate.CanConfirm);
        Assert.True(gate.Grant!.RemoveLinux && gate.Grant.RemovePartition);

        await using var waiting = await Opened(session => { session.Info.LinuxRoom = true; session.Info.LinuxRoomGB = 41; });
        var before = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), waiting, Brand, id => id)!;
        Assert.False(before.OfferRemoveLinux);
        Assert.True(before.OfferPartition);
        // A choice the screen does not offer never reaches the plan.
        Assert.False(MaintenanceText.UninstallPlan(waiting.Info!, deleteData: false, giveBack: true, removeLinux: true).RemoveLinux);
        await using var unverified = await Opened(session => session.Info.LinuxInRoom = true);
        Assert.False(MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), unverified, Brand, id => id)!.OfferRemoveLinux);
    }

    // #270: Windows started before the installed system's first boot (the
    // MokManager return). Manage shows the engine's words and one Continue
    // button that works before the install session is open.
    [Fact]
    public async Task ManageOffersContinueWhileTheFirstBootIsPending()
    {
        var pending = new RecoveryVerdict { Verdict = "deployed", Title = "Engine title", Message = "Engine message", CanContinue = true };
        var before = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", pending), null, Brand, id => id)!;
        Assert.Equal("Engine title", Line(before, "ResumeTitle"));
        Assert.Equal("Engine message", Line(before, "ResumeMessage"));
        Assert.True(Enabled(before, "ContinueSetup"));
        Assert.Equal("ContinueSetup", before.Buttons[0].Id);

        await using var gate = await Opened(session => { session.Info.Deployed = false; session.Info.BootPending = true; });
        var open = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", pending), gate, Brand, id => id)!;
        Assert.True(Enabled(open, "ContinueSetup"));
        Assert.DoesNotContain(open.Buttons, button => button.Id == "RestartIntoLinux");

        // Past the engine's limit the words stay and Continue goes away.
        var spent = new RecoveryVerdict { Verdict = "deployed", Title = "Engine title", Message = "Engine message" };
        var limit = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", spent), null, Brand, id => id)!;
        Assert.Equal("Engine message", Line(limit, "ResumeMessage"));
        Assert.DoesNotContain(limit.Buttons, button => button.Id == "ContinueSetup");

        // A verified install, or a stale verdict after the first boot, has no Continue.
        var healthy = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("healthy", pending), null, Brand, id => id)!;
        Assert.DoesNotContain(healthy.Lines, line => line.Id == "ResumeTitle");
        Assert.DoesNotContain(healthy.Buttons, button => button.Id == "ContinueSetup");
    }

    // in a standard account Continue opens an install session, and
    // Windows then asks for an administrator's password. The screen says so
    // before the click, and only while the session is not open yet.
    [Fact]
    public async Task AStandardAccountIsToldThatContinueNeedsAnAdministrator()
    {
        var pending = new RecoveryVerdict { Verdict = "deployed", Title = "Engine title", Message = "Engine message", CanContinue = true };
        var standard = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", pending), null, Brand, id => id, WindowsAccount.Standard)!;
        Assert.Equal(WindowsAccountText.ContinueNeedsAdministrator, Line(standard, "ResumeAdministrator"));
        Assert.True(Enabled(standard, "ContinueSetup"));
        var administrator = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", pending), null, Brand, id => id)!;
        Assert.DoesNotContain(administrator.Lines, line => line.Id == "ResumeAdministrator");
        await using var gate = await Opened(session => { session.Info.Deployed = false; session.Info.BootPending = true; });
        var open = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", pending), gate, Brand, id => id, WindowsAccount.Standard)!;
        Assert.DoesNotContain(open.Lines, line => line.Id == "ResumeAdministrator");
        var spent = new RecoveryVerdict { Verdict = "deployed", Title = "Engine title", Message = "Engine message" };
        var limit = MaintenanceScreen.For(StartupRoute.Manage, Snapshot("deployed", spent), null, Brand, id => id, WindowsAccount.Standard)!;
        Assert.DoesNotContain(limit.Lines, line => line.Id == "ResumeAdministrator");
    }

    [Fact]
    public async Task ContinueRunsTheBootLinuxPlan()
    {
        await using var gate = await Opened(session => { session.Info.Deployed = false; session.Info.BootPending = true; });
        await gate.PrepareAsync(new NativeMaintenancePlan { Action = MaintenanceActions.BootLinux });
        Assert.True(gate.CanConfirm);
        Assert.Null(MaintenanceText.Confirmation(gate.Grant!, false, Brand));
        await gate.ConfirmAsync();
        Assert.Equal(MaintenanceActions.BootLinux, gate.CompletedAction);
    }

    [Fact]
    public async Task ManageNamesLeftoverBootFilesAndKeepsAUnremovableVolume()
    {
        await using var gate = await Opened(session => session.Info = new UninstallInfo { Orphaned = true, PartitionRemovalReason = "synthetic engine reason" });
        var view = MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), gate, Brand, id => id)!;
        Assert.Equal(MaintenanceText.OrphanedTitle, Line(view, "ManageCardTitle"));
        Assert.Equal("synthetic engine reason", Line(view, "ManagePartitionReason"));
        Assert.False(view.OfferPartition);
        Assert.DoesNotContain(view.Buttons, button => button.Id == "RestartIntoLinux");
    }

    [Fact]
    public async Task RecoveryEnablesOnlyWhatTheBootCheckOffers()
    {
        var verdict = new RecoveryVerdict { Verdict = "failed", Title = "Engine title", Message = "Engine message", Phase = "synthetic-phase", LogTail = Enumerable.Range(1, 12).Select(n => $"line {n}").ToList() };
        var before = MaintenanceScreen.For(StartupRoute.Recovery, Snapshot(verdict: verdict), null, Brand, id => id)!;
        Assert.Equal("Engine title", Line(before, "RecoveryTitle"));
        Assert.Equal("Stage: synthetic-phase", Line(before, "RecoveryStage"));
        Assert.StartsWith("line 3\n", Line(before, "RecoveryLog"));
        Assert.DoesNotContain(before.Lines, line => line.Id == "RecoveryBootState");
        // Removal opens the session itself on one click (#602); the engine decides the others.
        Assert.Equal(["ReadInstallation", "RemoveLinux"], before.Buttons.Where(button => button.Enabled).Select(button => button.Id));
        Assert.Equal(["KeepWindowsOnly", "RepairBoot", "TryAgain"], before.Buttons.Where(button => !button.Enabled).Select(button => button.Id));
        Assert.Equal(["RecoveryLogDetails", "RecoveryLog"], before.Lines.Where(line => line.Technical).Select(line => line.Id));

        await using var gate = await Opened(session => session.Boot = new BootRepairReport { BootState = "wootc-default", CanRepairBoot = true, Findings = ["synthetic finding"], Refusals = ["synthetic refusal"], BundlePath = @"C:\wootc\install\repair\synthetic" });
        var view = MaintenanceScreen.For(StartupRoute.Recovery, Snapshot(verdict: new RecoveryVerdict()), gate, Brand, id => id)!;
        Assert.Equal("Could not finish setting up Fixture OS this time", Line(view, "RecoveryTitle"));
        Assert.Equal(MaintenanceText.NoDetails, Line(view, "RecoveryNoDetails"));
        Assert.Equal("A startup entry from Fixture Installer is ahead of Windows in the boot order.", Line(view, "RecoveryBootState"));
        Assert.Equal(["synthetic finding", "Not offered: synthetic refusal", @"Details saved to C:\wootc\install\repair\synthetic"], view.Lines.Where(line => line.Id.StartsWith("RecoveryBootLine")).Select(line => line.Text));
        Assert.Equal(["RecoveryBootLine0", "RecoveryBootLine1", "RecoveryBootLine2"], view.Lines.Where(line => line.Technical).Select(line => line.Id));
        Assert.True(Enabled(view, "RepairBoot"));
        Assert.False(Enabled(view, "KeepWindowsOnly"));
        Assert.True(Enabled(view, "RemoveLinux"));
        Assert.False(Enabled(view, "TryAgain"));
        Assert.True(Enabled(MaintenanceScreen.For(StartupRoute.Recovery, Snapshot(verdict: new RecoveryVerdict { Verdict = "failed", CanTryAgain = true }), gate, Brand, id => id)!, "TryAgain"));
    }

    // #602: removal keeps an Apps entry that is not ours, and says so.
    [Fact]
    public async Task ACompletedRemovalShowsTheEnginesNotice()
    {
        await using var gate = await Opened(session => session.Notice = "synthetic notice");
        await gate.PrepareAsync(new NativeMaintenancePlan { Action = MaintenanceActions.Uninstall });
        await gate.ConfirmAsync();
        string status = MaintenanceScreen.For(StartupRoute.Recovery, Snapshot(), gate, Brand, id => id)!.Status;
        Assert.Contains(MaintenanceText.Removed(Brand), status);
        Assert.Contains("synthetic notice", status);
        // The next session starts without it.
        await gate.OpenAsync();
        Assert.Null(gate.Notice);
    }

    // #602: a failed attempt that no restart followed. Only a recovery verdict
    // (written after Windows started again) may speak of a restart.
    [Fact]
    public void AFailedAttemptWithoutAVerdictShowsItsRecordAndClaimsNoRestart()
    {
        static StartupSnapshot Failed(string? phaseId, string? phase, string? error, RecoveryVerdict? verdict = null) =>
            new(new InstallStatus { Existing = true }, verdict, new LifecycleState { State = "failed", PhaseId = phaseId, Phase = phase, Error = error });
        static MaintenanceView View(StartupSnapshot snapshot) =>
            MaintenanceScreen.For(StartupRoute.Recovery, snapshot, null, Brand, id => id == "installer.synthetic" ? "Synthetic step" : id)!;

        // The engine sends an empty verdict when it recorded none.
        foreach (var none in new RecoveryVerdict?[] { null, new RecoveryVerdict() })
        {
            var view = View(Failed("installer.synthetic", "Legacy step", "synthetic error", none));
            Assert.DoesNotContain(view.Lines, line => line.Text.Contains("restart", StringComparison.OrdinalIgnoreCase));
            Assert.NotEqual("", Line(view, "RecoveryMessage"));
            Assert.Contains("Synthetic step", Line(view, "RecoveryStage"));
            Assert.Contains("synthetic error", Line(view, "RecoveryError"));
            Assert.DoesNotContain(view.Lines, line => line.Id == "RecoveryNoDetails");
        }
        Assert.Contains("Legacy step", Line(View(Failed(null, "Legacy step", null)), "RecoveryStage"));
        var bare = View(Failed(null, null, null));
        Assert.DoesNotContain(bare.Lines, line => line.Id is "RecoveryStage" or "RecoveryError");
        Assert.Contains(bare.Lines, line => line.Id == "RecoveryNoDetails");

        // A recorded verdict keeps its own words and stage.
        var recorded = View(Failed("installer.synthetic", null, "synthetic error", new RecoveryVerdict { Verdict = "failed", Title = "Engine title", Message = "Engine message", Phase = "engine-phase" }));
        Assert.Equal("Engine message", Line(recorded, "RecoveryMessage"));
        Assert.Contains("engine-phase", Line(recorded, "RecoveryStage"));
        Assert.DoesNotContain(recorded.Lines, line => line.Id == "RecoveryError");
    }

    // #610: an interrupted install offers exactly the engine's actions.
    private static StartupSnapshot Interrupted(bool resume = false, bool retry = false, bool repair = false, bool remove = false, bool discards = false) =>
        new(new InstallStatus { Existing = true }, new RecoveryVerdict(), new LifecycleState { State = "staged" }, new InstallRecoverySummary
        {
            Class = "resumable", Title = "Engine title", Message = "Engine message", DiscardsRootDisk = discards,
            Actions = new InstallRecoveryActions { ResumeInstall = resume, RetryDeploy = retry, RepairBoot = repair, Remove = remove },
        });

    [Fact]
    public async Task InterruptedOffersExactlyTheEnginesActions()
    {
        await using var open = await Opened(session => session.Boot = new BootRepairReport { BootState = "windows-only", CanRepairBoot = true });
        await using var refused = await Opened(session => session.Boot = new BootRepairReport { BootState = "windows-only", CanRepairBoot = false });
        for (int mask = 0; mask < 16; mask++)
        {
            bool resume = (mask & 1) != 0, retry = (mask & 2) != 0, repair = (mask & 4) != 0, remove = (mask & 8) != 0;
            var snapshot = Interrupted(resume, retry, repair, remove);
            Assert.Equal(StartupRoute.Interrupted, StartupController.SelectRoute(snapshot));
            string[] actions = [.. new[] { resume ? "ResumeInstall" : "", retry ? "TryAgain" : "", repair ? "RepairBoot" : "", remove ? "RemoveLinux" : "" }.Where(id => id.Length != 0)];
            string[] Offered(MaintenanceView view, bool onlyEnabled = false) =>
                [.. view.Buttons.Where(button => button.Id != "ReadInstallation" && (!onlyEnabled || button.Enabled)).Select(button => button.Id)];

            // Resume needs no session, and Remove opens it itself.
            var before = MaintenanceScreen.For(StartupRoute.Interrupted, snapshot, null, Brand, id => id)!;
            Assert.Equal(actions, Offered(before));
            Assert.Equal(actions.Where(id => id is "ResumeInstall" or "RemoveLinux"), Offered(before, onlyEnabled: true));
            Assert.Equal(retry || repair || remove, before.Buttons.Any(button => button.Id == "ReadInstallation"));

            var after = MaintenanceScreen.For(StartupRoute.Interrupted, snapshot, open, Brand, id => id)!;
            Assert.Equal(actions, Offered(after, onlyEnabled: true));
            Assert.Equal(remove, after.OfferDeleteData);
            Assert.Equal(actions.Where(id => id != "RepairBoot"), Offered(MaintenanceScreen.For(StartupRoute.Interrupted, snapshot, refused, Brand, id => id)!, onlyEnabled: true));
        }
    }

    [Fact]
    public void TheLeftoverFilesMessageNamesTheButtonAsTheManagePageLabelsIt() =>
        Assert.Contains(SwitchStrings.GoBack, MaintenanceText.OrphanedBody, StringComparison.Ordinal);

    [Fact]
    public void InterruptedWithoutARecoveryRecordOffersNothing() =>
        Assert.Null(MaintenanceScreen.For(StartupRoute.Interrupted, Snapshot("staged"), null, Brand, id => id));

    [Fact]
    public async Task InterruptedOffersNoDataChoiceWhenThereIsNoDisk()
    {
        await using var gate = await Opened(session => session.Info = new UninstallInfo { Found = true, Orphaned = true });
        var view = MaintenanceScreen.For(StartupRoute.Interrupted, Interrupted(remove: true), gate, Brand, id => id)!;
        Assert.True(Enabled(view, "RemoveLinux"));
        Assert.False(view.OfferDeleteData);
    }

    [Fact]
    public void InterruptedSaysWhenResumeDeletesTheUnfinishedDisk()
    {
        static bool Says(StartupSnapshot snapshot) => MaintenanceScreen.For(StartupRoute.Interrupted, snapshot, null, Brand, id => id)!.Lines.Any(line => line.Id == "ResumeDiscardsDisk");
        Assert.True(Says(Interrupted(resume: true, discards: true)));
        Assert.False(Says(Interrupted(resume: true)));
        Assert.False(Says(Interrupted(remove: true, discards: true)));
    }

    [Fact]
    public async Task TheOutcomeUsesTheLegacyWordsOfTheScreenItCameFrom()
    {
        await using var gate = await Opened(session => session.ConfirmFailure = new InvalidDataException("synthetic"));
        await gate.PrepareAsync(new NativeMaintenancePlan { Action = MaintenanceActions.Uninstall });
        await gate.ConfirmAsync();
        Assert.Equal("Removal encountered an error: synthetic", MaintenanceScreen.For(StartupRoute.Recovery, Snapshot(), gate, Brand, id => id)!.Status);
        Assert.Equal("Uninstall hit a problem: synthetic", MaintenanceScreen.For(StartupRoute.Manage, Snapshot(), gate, Brand, id => id)!.Status);
        Assert.Null(MaintenanceScreen.For(StartupRoute.Assessment, Snapshot(), gate, Brand, id => id));
    }
}

public sealed class MaintenanceTextTests
{
    private static readonly Branding Brand = new() { ProductName = "@PRODUCT@", Name = "@DISTRO@" };

    [Fact]
    public void ConfirmationReflectsTheGrantedDataAndPartitionRemovalChoices()
    {
        var grant = new NativeMaintenanceGrant { Action = MaintenanceActions.Uninstall, VolumeLabel = "@LABEL@", StorageDrive = "@DRIVE@" };
        Assert.Equal(MaintenanceText.ConfirmUninstallHead(Brand) + MaintenanceText.ConfirmKeepData, MaintenanceText.ConfirmUninstall(Brand, grant));
        grant.DeleteRootDisk = grant.RemovePartition = true;
        Assert.Equal(MaintenanceText.ConfirmUninstallHead(Brand) + MaintenanceText.ConfirmDeleteData + MaintenanceText.ConfirmRemovePartition(grant), MaintenanceText.Confirmation(grant, recovery: false, Brand));
        Assert.Equal(MaintenanceText.ConfirmRemove(Brand), MaintenanceText.Confirmation(grant, recovery: true, Brand));
        Assert.Null(MaintenanceText.Confirmation(new NativeMaintenanceGrant { Action = MaintenanceActions.RepairBoot }, recovery: true, Brand));
    }

    // #609: the question discloses the deletion of a moved Linux, and never
    // says that its files stay.
    [Fact]
    public void TheConfirmationDisclosesTheRemovalOfAMovedLinux()
    {
        var grant = new NativeMaintenanceGrant { Action = MaintenanceActions.Uninstall, RemovePartition = true, RemoveLinux = true, StorageDrive = "C", LinuxRoomGB = 41 };
        foreach (bool recovery in new[] { false, true })
        {
            string question = MaintenanceText.Confirmation(grant, recovery, Brand)!;
            Assert.Contains(MaintenanceText.ConfirmRemoveLinux(Brand), question);
            Assert.Contains(MaintenanceText.ConfirmRemovePartition(grant), question);
            Assert.DoesNotContain(MaintenanceText.ConfirmKeepData, question);
        }
        grant.RemoveLinux = false;
        Assert.DoesNotContain(MaintenanceText.ConfirmRemoveLinux(Brand), MaintenanceText.Confirmation(grant, false, Brand)!);
    }

    // The space set aside to replace Windows (media-writer#35) is offered
    // back alone, and its confirmation names no drive that is not there.
    [Fact]
    public void TheSpaceSetAsideToReplaceWindowsIsOfferedBack()
    {
        var room = new UninstallInfo { Found = true, Orphaned = true, StorageDrive = "C", LinuxRoom = true, LinuxRoomGB = 41 };
        Assert.True(MaintenanceText.OffersPartition(room));
        Assert.Contains("41", MaintenanceText.GiveBack(room));
        Assert.NotEqual("", MaintenanceText.GiveBackDetail(room));
        Assert.False(MaintenanceText.OffersPartition(new UninstallInfo { Found = true, StorageDrive = "C", LinuxRoom = false, LinuxRoomGB = 41 }));
        var grant = new NativeMaintenanceGrant { Action = "uninstall", RemovePartition = true, StorageDrive = "C", VolumeLabel = "", LinuxRoomGB = 41 };
        string confirmation = MaintenanceText.ConfirmRemovePartition(grant);
        Assert.Contains("41", confirmation);
        Assert.DoesNotContain("wootc-data", confirmation);
        var both = new NativeMaintenanceGrant { Action = "uninstall", RemovePartition = true, StorageDrive = "D", VolumeLabel = "wootc-data", LinuxRoomGB = 41 };
        Assert.Contains("wootc-data", MaintenanceText.ConfirmRemovePartition(both));
        Assert.Contains("41", MaintenanceText.ConfirmRemovePartition(both));
    }
}
