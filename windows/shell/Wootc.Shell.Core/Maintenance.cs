using System.Text.RegularExpressions;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

public static class MaintenanceActions
{
    public const string Uninstall = "uninstall";
    public const string RepairBoot = "repair-boot";
    public const string RestoreWindowsBoot = "restore-windows-boot";
    public const string TryAgain = "try-again";
    public const string BootLinux = "boot-linux";
    // "Replace Windows" stage 3 (media-writer#35).
    public const string MoveLinux = "move-linux";
}

// The Manage and Recovery actions of an install-purpose session: two reads,
// then one plan and one confirmation, as for an install (#623).
public interface IMaintenanceEngineSession : IEngineSession
{
    Task<UninstallInfo> ReadUninstallInfoAsync(CancellationToken cancellationToken);
    // Saves an evidence bundle; changes no boot entry.
    Task<BootRepairReport> InspectBootAsync(CancellationToken cancellationToken);
    Task<NativeMaintenanceGrant> PrepareMaintenanceAsync(NativeMaintenancePlan plan, CancellationToken cancellationToken);
    // The result is the engine's notice for the person, or null.
    Task<string?> ConfirmMaintenanceAsync(NativeMaintenanceGrant grant, CancellationToken cancellationToken);
}

public enum MaintenanceGateState { Idle, Opening, Observed, Preparing, Granted, Confirming, Completed, Refused, Failed }

// A maintenance action is enabled only by an engine grant for the exact plan
// on screen. Each plan gets its own install-purpose session: declining,
// a refusal or a finished action closes it, and a next action needs a new
// session (a new elevation), never a reused intent.
public sealed class MaintenanceGate : IAsyncDisposable
{
    private static readonly Regex LowerHex32 = new("^[0-9a-f]{32}$", RegexOptions.CultureInvariant);
    private readonly IEngineConnector connector;
    private readonly string brandId;
    private readonly SemaphoreSlim gate = new(1, 1);
    private IMaintenanceEngineSession? session;
    private string sessionId = "";
    private NativeMaintenancePlan? plan;
    public MaintenanceGateState State { get; private set; } = MaintenanceGateState.Idle;
    public UninstallInfo? Info { get; private set; }
    public BootRepairReport? Boot { get; private set; }
    public NativeMaintenanceGrant? Grant { get; private set; }
    public string? CompletedAction { get; private set; }
    // The action of the last confirmation, finished or failed.
    public string? LastAction { get; private set; }
    public string Reason { get; private set; } = "";
    // What the engine tells the person about the finished action.
    public string? Notice { get; private set; }
    public bool CanConfirm => State == MaintenanceGateState.Granted && Grant is not null;

    public MaintenanceGate(IEngineConnector connector, string brandId)
    {
        if (string.IsNullOrWhiteSpace(brandId)) throw new ArgumentException("Brand identity is required", nameof(brandId));
        this.connector = connector;
        this.brandId = brandId;
    }

    // Opens a session and reads where the installation lives and the boot check.
    public async Task OpenAsync(CancellationToken cancellationToken = default)
    {
        if (!await gate.WaitAsync(0, cancellationToken)) return;
        try
        {
            if (State is not (MaintenanceGateState.Idle or MaintenanceGateState.Refused or MaintenanceGateState.Failed or MaintenanceGateState.Completed)) return;
            await CloseSessionAsync();
            State = MaintenanceGateState.Opening;
            Reason = "";
            CompletedAction = null;
            Notice = null;
            sessionId = Guid.NewGuid().ToString("N");
            var attempt = await connector.ConnectAsync(new ConnectRequest(sessionId, Install: true), cancellationToken);
            if (attempt.Outcome != ConnectionOutcome.Connected || attempt.Session is not IMaintenanceEngineSession opened)
            {
                if (attempt.Session is not null) await attempt.Session.DisposeAsync();
                Refuse(attempt.Reason ?? "The install session is unavailable.");
                return;
            }
            session = opened;
            Info = await opened.ReadUninstallInfoAsync(cancellationToken);
            Boot = await opened.InspectBootAsync(cancellationToken);
            State = MaintenanceGateState.Observed;
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            await CloseSessionAsync();
            State = MaintenanceGateState.Idle;
        }
        catch (Exception error)
        {
            await CloseSessionAsync();
            Refuse(error.Message);
        }
        finally { gate.Release(); }
    }

    public async Task PrepareAsync(NativeMaintenancePlan chosen, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(chosen);
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (State != MaintenanceGateState.Observed || session is null) throw new InvalidOperationException("Read the installation before choosing an action");
            State = MaintenanceGateState.Preparing;
            plan = new NativeMaintenancePlan { Action = chosen.Action, DeleteRootDisk = chosen.DeleteRootDisk, RemovePartition = chosen.RemovePartition, RemoveLinux = chosen.RemoveLinux };
            var grant = await session.PrepareMaintenanceAsync(plan, cancellationToken);
            string? mismatch = Mismatch(grant, plan);
            if (mismatch is not null) { await CloseSessionAsync(); Refuse(mismatch); return; }
            Grant = grant;
            State = MaintenanceGateState.Granted;
        }
        catch (Exception error) when (error is not InvalidOperationException)
        {
            await CloseSessionAsync();
            Refuse(error.Message);
        }
        finally { gate.Release(); }
    }

    // Declining the confirmation discards the grant with its session.
    public async Task DeclineAsync()
    {
        await gate.WaitAsync();
        try
        {
            if (State != MaintenanceGateState.Granted) return;
            await CloseSessionAsync();
            State = MaintenanceGateState.Idle;
        }
        finally { gate.Release(); }
    }

    // Sends only the grant's intent; the engine runs the plan it granted. A
    // boot action reads the boot check again, so the screen shows the result.
    public async Task ConfirmAsync(CancellationToken cancellationToken = default)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (!CanConfirm || session is null) throw new InvalidOperationException("No granted maintenance plan");
            var granted = Grant!;
            LastAction = granted.Action;
            State = MaintenanceGateState.Confirming;
            try
            {
                Notice = await session.ConfirmMaintenanceAsync(granted, cancellationToken);
                CompletedAction = granted.Action;
                State = MaintenanceGateState.Completed;
            }
            catch (Exception error)
            {
                State = MaintenanceGateState.Failed;
                Reason = error.Message;
            }
            if (granted.Action is MaintenanceActions.RepairBoot or MaintenanceActions.RestoreWindowsBoot)
            {
                try { Boot = await session.InspectBootAsync(cancellationToken); }
                catch (Exception error) { Boot = new BootRepairReport { BootState = "unknown", Refusals = [MaintenanceText.BootCheckFailed(error.Message)] }; }
            }
            await CloseSessionAsync();
        }
        finally { gate.Release(); }
    }

    private string? Mismatch(NativeMaintenanceGrant grant, NativeMaintenancePlan chosen)
    {
        if (grant is null || grant.SchemaVersion != 1 || grant.Session != sessionId || grant.BrandId != brandId || !LowerHex32.IsMatch(grant.IntentId))
            return "The engine's grant does not belong to this session.";
        if (grant.Action != chosen.Action || grant.DeleteRootDisk != chosen.DeleteRootDisk || grant.RemovePartition != chosen.RemovePartition || grant.RemoveLinux != chosen.RemoveLinux)
            return "The engine granted a different action from the one on screen.";
        return null;
    }

    private void Refuse(string reason)
    {
        Grant = null;
        State = MaintenanceGateState.Refused;
        Reason = string.IsNullOrWhiteSpace(reason) ? "The engine refused this action." : reason;
    }

    private async Task CloseSessionAsync()
    {
        Grant = null;
        var current = session;
        session = null;
        if (current is not null) await current.DisposeAsync();
    }

    public async ValueTask DisposeAsync()
    {
        await gate.WaitAsync();
        try { await CloseSessionAsync(); }
        finally { gate.Release(); }
    }
}

// The legacy Manage and Recovery screens' own words
// (the removed Wails screens, #346), HTML removed.
public static class MaintenanceText
{
    private static string Round(double value) => Math.Round(value, MidpointRounding.AwayFromZero).ToString(System.Globalization.CultureInfo.InvariantCulture);

    public const string PackageUnreadable = "The app could not read its installed files, so it did not continue.";

    // Manage (control.js)
    public static string ManageTitle(Branding brand) => $"Manage {brand.Name}";
    public static string ManageSubtitle(Branding brand) => $"An existing {brand.Name} installation was found on this PC.";
    public static string FailedAttempt(string? stepLabel) =>
        $"Your last install attempt didn't finish (stopped at \"{(string.IsNullOrEmpty(stepLabel) ? "an early step" : stepLabel)}\"). " +
        "Nothing outside the installation folder was changed and no Linux boot is armed. " +
        $"Choose Reinstall below to try again, or {SwitchStrings.GoBack} to clean everything up.";
    public const string OrphanedTitle = "Leftover boot files found";
    public static string OrphanedBody => $"The Linux disk file is gone, but a startup entry and boot files remain. {SwitchStrings.GoBack} below removes them — Windows is unaffected either way.";
    public static string DiskLine(UninstallInfo info) =>
        (info.DiskPath.Length != 0 ? info.DiskPath : "C:\\wootc\\disks\\root.disk") + (info.DiskSizeGB != 0 ? $" ({Round(info.DiskSizeGB)} GB)" : "");
    public static string DiskBody(Branding brand) => $"Your {brand.Name} installation lives here. Removing it leaves Windows completely intact.";
    // The installed card says "verified" only for a first boot Windows has
    // cross-checked (UninstallInfo.Deployed); a staged install still offers
    // its first boot.
    public static string VerifiedTitle(Branding brand) => $"{brand.Name} boot verified";
    // The logon route's own warning before the Continue that leads to the
    // blue MokManager screen (ADR 0006).
    public const string KeyRequestPending = "Continue restarts your PC and shows a blue screen. Stay at your PC and press any key within about 10 seconds. If Windows starts again after that, click Continue once more. The steps and the password are at " + MokGuide.ShortUrl + ".";
    public static string FirstBootTitle(Branding brand) => $"{brand.Name} is ready for its first boot";
    public static string BootSummary(FirstBootAssessment evidence) =>
        $"Linux {evidence.Kernel} · {evidence.SourceImageRef} · {evidence.Bridge?.BoundFolders ?? 0} folders connected for {evidence.Bridge?.MatchedUsers ?? 0} users";
    public const string InstalledBody = "Restart to boot into it once. Windows stays your default — from Linux, the boot menu lists Windows too.";
    public static string RestartInto(Branding brand) => $"Restart into {brand.Name} →";
    public static string RestartFailed(Branding brand, string error) => $"Could not arm the {brand.Name} boot: " + error;
    // Windows started before the installed system's first boot, for example
    // after MokManager enrolled a key (#270). The engine writes the words in
    // the deployed verdict and decides if Continue is still allowed.
    public const string Continue = "Continue";
    public static bool FirstBootPending(StartupSnapshot snapshot) =>
        snapshot.LastRun?.State == "deployed" && snapshot.Recovery?.Verdict == "deployed";
    public const string DeleteData = "Also delete my Linux data";
    public const string DeleteDataDetail = "Your Linux files are permanently deleted, with the saved copy of your BitLocker recovery key. Leave this unchecked to keep them for later.";
    // The space to give back: a dedicated drive, the space set aside to
    // replace Windows (media-writer#35), or both.
    private static bool OffersDrive(UninstallInfo info) => info.OnDedicatedVol && info.ReclaimGB != 0;
    private static bool OffersRoom(UninstallInfo info) => info.LinuxRoom && info.LinuxRoomGB != 0;
    public static bool OffersPartition(UninstallInfo info) => OffersDrive(info) || OffersRoom(info);
    private static string Label(string? label) => string.IsNullOrEmpty(label) ? "wootc-data" : label;
    public static string GiveBack(UninstallInfo info) =>
        $"Give the {Round((OffersDrive(info) ? info.ReclaimGB : 0) + (OffersRoom(info) ? info.LinuxRoomGB : 0))} GB back to Windows";
    public static string GiveBackDetail(UninstallInfo info) => string.Join(" ", new[]
    {
        OffersDrive(info) ? $"Removes the {Label(info.VolumeLabel)} drive ({info.StorageDrive}:) and extends C: into the freed space." : "",
        OffersRoom(info) ? "Gives drive C: back the space that was set aside to replace Windows." : "",
    }.Where(text => text.Length != 0));
    // Once Linux runs from that space, giving it back deletes Linux, so one
    // explicit choice stands for both; the engine refuses any other uninstall.
    public static bool OffersRemoveLinux(UninstallInfo info) => info.LinuxInRoom && OffersRoom(info);
    public static string RemoveLinux(Branding brand, UninstallInfo info) => $"Delete {brand.Name} and {char.ToLowerInvariant(GiveBack(info)[0])}{GiveBack(info)[1..]}";
    public static string RemoveLinuxDetail(Branding brand, UninstallInfo info) =>
        $"{brand.Name} runs from its own space now. {brand.Name} and all your files in it are permanently deleted. Without this choice, nothing is uninstalled. {GiveBackDetail(info)}";
    // The uninstall plan of the Manage screen's choices. A choice the screen
    // does not offer for this installation never reaches the plan.
    public static NativeMaintenancePlan UninstallPlan(UninstallInfo info, bool deleteData, bool giveBack, bool removeLinux)
    {
        bool remove = removeLinux && OffersRemoveLinux(info);
        return new() { Action = MaintenanceActions.Uninstall, DeleteRootDisk = deleteData, RemovePartition = giveBack || remove, RemoveLinux = remove };
    }
    // "Replace Windows" stage 3 (media-writer#35): Linux moves from its file
    // on drive C: into the space set aside for it. Windows stays.
    public static bool OffersMove(UninstallInfo info) => info.Deployed && info.LinuxRoom && !info.LinuxInRoom && info.LinuxRoomGB > 0;
    public static string MoveTitle(Branding brand) => $"{brand.Name} can move into the space set aside for it";
    public static string MoveBody(Branding brand) =>
        $"{brand.Name} runs from a file on drive C: now. Move it into its own space to make it faster and to be able to remove Windows later. Windows and your files stay as they are.";
    public static string Move(Branding brand) => $"Move {brand.Name}…";
    public static string ConfirmMove(Branding brand, NativeMaintenanceGrant grant) =>
        $"Move {brand.Name} into its own space?\n\nThe PC restarts and copies {brand.Name} into the {Round(grant.LinuxRoomGB)} GB set aside for it. This takes a few minutes. Keep the PC plugged in." +
        $"\n\nWindows and your files stay as they are. You can still start Windows from the startup menu.";
    public static string MoveFailed(Branding brand, string error) => $"{brand.Name} could not be moved, and nothing was changed: " + error;
    public const string Reinstall = "Reinstall";
    public static string Uninstall(Branding brand) => SwitchStrings.GoBack;
    public const string Close = "Close";

    // The uninstall confirmation, from the engine's grant: what it observed,
    // not what the form assumed.
    public static string ConfirmUninstallHead(Branding brand) => $"Remove {brand.Name}?\n\nThis removes {brand.Name} from the startup menu of this PC, with its startup files. Windows stays as it is.";
    public const string ConfirmDeleteData = "\n\nYour Linux files are permanently deleted.";
    public const string ConfirmKeepData = "\n\nYour Linux files stay on this PC.";
    public static string ConfirmRemoveLinux(Branding brand) => $"\n\n⚠ {brand.Name} runs from its own space on this PC. {brand.Name} and all your files in it are permanently deleted.";
    public static string ConfirmRemovePartition(NativeMaintenanceGrant grant) =>
        (grant.LinuxRoomGB > 0 && string.IsNullOrEmpty(grant.VolumeLabel) ? "" :
            $"\n⚠ The {Label(grant.VolumeLabel)} drive ({(grant.StorageDrive.Length != 0 ? grant.StorageDrive : "D")}:) will be removed and its space returned to C:.") +
        (grant.LinuxRoomGB > 0 ? $"\n⚠ The {Round(grant.LinuxRoomGB)} GB set aside to replace Windows will be returned to C:." : "");
    public static string ConfirmUninstall(Branding brand, NativeMaintenanceGrant grant) =>
        ConfirmUninstallHead(brand) + (grant.RemoveLinux ? ConfirmRemoveLinux(brand) : grant.DeleteRootDisk ? ConfirmDeleteData : ConfirmKeepData) + (grant.RemovePartition ? ConfirmRemovePartition(grant) : "");
    public static string Removed(Branding brand) => $"{brand.Name} has been removed. Windows is unchanged.";
    public static string UninstallProblem(string error) => "Uninstall hit a problem: " + error;

    // Recovery (recovery.js)
    public static string RecoveryTitle(RecoveryVerdict? verdict, Branding brand) =>
        string.IsNullOrEmpty(verdict?.Title) ? $"Could not finish setting up {brand.Name} this time" : verdict.Title;
    // The engine writes a verdict only after Windows started again. Without
    // one, nothing here has observed a restart (#602).
    public static bool HasVerdict(RecoveryVerdict? verdict) => !string.IsNullOrEmpty(verdict?.Verdict);
    public static string RecoveryMessage(RecoveryVerdict? verdict) =>
        !string.IsNullOrEmpty(verdict?.Message) ? verdict.Message
        : HasVerdict(verdict) ? "Windows restarted before the installation could complete."
        : "Setup stopped before it finished.";
    public static string RecoveryError(string error) => "Error: " + error;
    public const string Safe = "Your Windows and all of your files are safe and untouched.";
    public const string SafeDetail = "Windows remains your default system. No personal files or existing operating systems were changed.";
    public static string Stage(string phase) => "Stage: " + phase;
    public const string LogDetails = "View recent log details";
    public static string LogTail(RecoveryVerdict verdict) => string.Join("\n", (verdict.LogTail ?? []).TakeLast(10));
    public const string NoDetails = "Choose an option below to proceed.";
    public const string CheckingBoot = "Checking the boot configuration…";
    public static string BootState(string? state, Branding brand) => state switch
    {
        "windows-only" => $"Windows starts normally. {brand.ProductName} is not in the boot order.",
        "one-shot-armed" => "The next restart (only) goes to the Linux installer.",
        "wootc-default" => $"A startup entry from {brand.ProductName} is ahead of Windows in the boot order.",
        "wootc-listed" => $"Windows starts first; a startup entry from {brand.ProductName} is still in the boot order.",
        "foreign-next" => $"The next restart goes to an entry {brand.ProductName} does not own.",
        _ => "The boot configuration could not be read.",
    };
    // The boot check's lines, in the legacy order.
    public static IReadOnlyList<string> BootLines(BootRepairReport report)
    {
        var lines = new List<string>(report.Findings ?? []);
        lines.AddRange((report.Refusals ?? []).Select(NotOffered));
        if (!string.IsNullOrEmpty(report.BundlePath)) lines.Add(DetailsSaved(report.BundlePath));
        return lines;
    }
    public static string NotOffered(string text) => "Not offered: " + text;
    public static string DetailsSaved(string path) => "Details saved to " + path;
    public static string BootCheckFailed(string error) => "boot check failed: " + error;
    public static string Remove(Branding brand) => $"Remove {brand.Name}";
    public const string KeepWindows = "Keep Windows only";
    public const string RepairBoot = "Repair boot";
    public const string TryAgain = "Try again";
    // Interrupted (#610): back to the install form, with the verified download kept.
    public const string Resume = "Resume installation";
    public const string ResumeDiscardsDisk = "If you resume, the app deletes the unfinished Linux disk file of the last attempt and makes a new one. Linux was never installed in that file.";
    public static string ConfirmRemove(Branding brand) => $"Remove the {brand.Name} files and make Windows start normally again?";
    public static string RemovalError(string error) => "Removal encountered an error: " + error;
    public const string WindowsRestored = "Windows will start normally. Your setup files are kept, so you can try again later.";
    public static string RestoreFailed(string error) => "Windows boot was not restored: " + error;
    public const string Repaired = "Boot configuration repaired and checked. Your computer will restart to try again.";
    public static string RepairFailed(string error) => "Repair boot hit a problem: " + error;
    public static string TryAgainFailed(string error) => "Try again hit a problem: " + error;

    // The engine refuses what this offers too; the screen only mirrors it.
    public static bool CanRestoreWindows(BootRepairReport? report) => report?.CanRestoreWindows == true;
    public static bool CanRepairBoot(BootRepairReport? report) => report?.CanRepairBoot == true;

    // What a finished or failed action says, by the screen it came from.
    public static string Outcome(string action, bool recovery, Branding brand, string? error) => (action, error) switch
    {
        (MaintenanceActions.Uninstall, null) => Removed(brand),
        (MaintenanceActions.Uninstall, _) => recovery ? RemovalError(error) : UninstallProblem(error),
        (MaintenanceActions.RestoreWindowsBoot, null) => WindowsRestored,
        (MaintenanceActions.RestoreWindowsBoot, _) => RestoreFailed(error),
        (MaintenanceActions.RepairBoot, null) => Repaired,
        (MaintenanceActions.RepairBoot, _) => RepairFailed(error),
        (MaintenanceActions.TryAgain, null) => "",
        (MaintenanceActions.TryAgain, _) => TryAgainFailed(error),
        (MaintenanceActions.BootLinux, null) => "",
        (MaintenanceActions.BootLinux, _) => RestartFailed(brand, error),
        (MaintenanceActions.MoveLinux, null) => "",
        (MaintenanceActions.MoveLinux, _) => MoveFailed(brand, error),
        _ => error ?? "",
    };

    // The question asked before a granted plan runs, or null when the
    // legacy screen ran the action on the click itself (Keep Windows only,
    // Repair boot, Try again, Restart into). The engine's grant and its
    // single-use intent still sit between that click and the action.
    public static string? Confirmation(NativeMaintenanceGrant grant, bool recovery, Branding brand) => grant.Action switch
    {
        MaintenanceActions.Uninstall => recovery && !grant.RemoveLinux ? ConfirmRemove(brand) : ConfirmUninstall(brand, grant),
        MaintenanceActions.MoveLinux => ConfirmMove(brand, grant),
        _ => null,
    };
}

// Technical: for a report, not for the choice on the screen; it shows behind an expander.
public sealed record MaintenanceLine(string Id, string Text, bool ReadOnlyValue = false, bool Technical = false);
public sealed record MaintenanceButton(string Id, string Label, bool Enabled);
public sealed record MaintenanceView(IReadOnlyList<MaintenanceLine> Lines, IReadOnlyList<MaintenanceButton> Buttons, bool OfferDeleteData, bool OfferPartition, bool OfferRemoveLinux, string Status);

// What the Manage, Recovery and Interrupted screens show for a route, the startup
// snapshot and the maintenance session. The legacy screens read the
// installation at launch; here every action needs the install session, so
// the details appear once that session has read them, and actions are
// enabled only while it is open. Continue and the Recovery screen's Remove
// open it themselves.
public static class MaintenanceScreen
{
    public const string ReadDetails = "Read installation details";
    public const string CheckingAction = "Checking this action with the engine";
    public const string RequestingPermission = "Requesting administrator permission";
    public const string Working = "The engine is carrying out this action. Keep this window open.";

    public static MaintenanceView? For(StartupRoute route, StartupSnapshot? snapshot, MaintenanceGate? gate, Branding brand, Func<string, string> stepLabel, WindowsAccount account = WindowsAccount.Administrator)
    {
        if (route is not (StartupRoute.Manage or StartupRoute.Recovery or StartupRoute.Interrupted) || snapshot is null) return null;
        if (route == StartupRoute.Interrupted && snapshot.InstallRecovery is null) return null;
        var state = gate?.State ?? MaintenanceGateState.Idle;
        bool open = state == MaintenanceGateState.Observed;
        var info = open || state is MaintenanceGateState.Completed or MaintenanceGateState.Failed ? gate!.Info : null;
        var boot = gate?.Boot;
        var lines = new List<MaintenanceLine>();
        var buttons = new List<MaintenanceButton>();
        bool readable = state is MaintenanceGateState.Idle or MaintenanceGateState.Refused or MaintenanceGateState.Failed or MaintenanceGateState.Completed;
        bool offerDelete = false, offerPartition = false, offerRemoveLinux = false;
        if (route == StartupRoute.Manage)
        {
            lines.Add(new("ManageTitle", MaintenanceText.ManageTitle(brand)));
            lines.Add(new("ManageSubtitle", MaintenanceText.ManageSubtitle(brand)));
            bool resume = MaintenanceText.FirstBootPending(snapshot);
            if (resume)
            {
                var verdict = snapshot.Recovery!;
                if (!string.IsNullOrEmpty(verdict.Title)) lines.Add(new("ResumeTitle", verdict.Title));
                if (!string.IsNullOrEmpty(verdict.Message)) lines.Add(new("ResumeMessage", verdict.Message));
                if (!string.IsNullOrEmpty(verdict.Details)) lines.Add(new("ResumeDetails", verdict.Details));
                // One click: the button opens the install session itself
                // when it is not open yet, then restarts into the system.
                if (verdict.CanContinue)
                {
                    if (snapshot.KeyRequestPending) lines.Add(new("ResumeKeyRequest", MaintenanceText.KeyRequestPending));
                    // Continue opens an install session: for a standard
                    // account Windows asks for an administrator's
                    // password, so the screen says so before the click.
                    if (account == WindowsAccount.Standard && !open)
                        lines.Add(new("ResumeAdministrator", WindowsAccountText.ContinueNeedsAdministrator));
                    buttons.Add(new("ContinueSetup", MaintenanceText.Continue, readable || open));
                }
            }
            if (snapshot.LastRun?.State == "failed")
            {
                string id = !string.IsNullOrEmpty(snapshot.LastRun.PhaseId) ? snapshot.LastRun.PhaseId : snapshot.LastRun.Phase ?? "";
                lines.Add(new("ManageFailedAttempt", MaintenanceText.FailedAttempt(id.Length == 0 ? "" : stepLabel(id))));
            }
            if (info is not null)
            {
                if (info.Orphaned)
                {
                    lines.Add(new("ManageCardTitle", MaintenanceText.OrphanedTitle));
                    lines.Add(new("ManageCardBody", MaintenanceText.OrphanedBody));
                }
                else
                {
                    lines.Add(new("ManageCardTitle", MaintenanceText.DiskLine(info)));
                    lines.Add(new("ManageCardBody", MaintenanceText.DiskBody(brand)));
                }
                if (info.Deployed || info.BootPending)
                {
                    lines.Add(new("ManageInstalledTitle", info.Deployed ? MaintenanceText.VerifiedTitle(brand) : MaintenanceText.FirstBootTitle(brand)));
                    lines.Add(new("ManageInstalledBody", MaintenanceText.InstalledBody));
                    if (info.BootEvidence is not null) lines.Add(new("ManageBootEvidence", MaintenanceText.BootSummary(info.BootEvidence)));
                    if (info.BootEvidence is { Verdict: "verified" } evidence)
                    {
                        if (!string.IsNullOrEmpty(evidence.SourceImageRef)) lines.Add(new("InstalledBootSource", evidence.SourceImageRef, true));
                        if (!string.IsNullOrEmpty(evidence.Kernel)) lines.Add(new("InstalledBootKernel", evidence.Kernel, true));
                        if (!string.IsNullOrEmpty(evidence.BootId)) lines.Add(new("InstalledBootId", evidence.BootId, true));
                        if (evidence.Bridge is { } bridge)
                            lines.Add(new("InstalledBootBridge", $"boundFolders={bridge.BoundFolders};matchedUsers={bridge.MatchedUsers};bitlockerUnlocked={bridge.BitlockerUnlocked.ToString().ToLowerInvariant()}", true));
                    }
                    // While the first boot is pending, Continue is this action.
                    if (!resume) buttons.Add(new("RestartIntoLinux", MaintenanceText.RestartInto(brand), open));
                }
                if (MaintenanceText.OffersMove(info))
                {
                    lines.Add(new("ManageMoveTitle", MaintenanceText.MoveTitle(brand)));
                    lines.Add(new("ManageMoveBody", MaintenanceText.MoveBody(brand)));
                    buttons.Add(new("MoveLinux", MaintenanceText.Move(brand), open));
                }
                offerDelete = open;
                offerRemoveLinux = open && MaintenanceText.OffersRemoveLinux(info);
                offerPartition = open && !offerRemoveLinux && MaintenanceText.OffersPartition(info);
                if (!string.IsNullOrEmpty(info.PartitionRemovalReason)) lines.Add(new("ManagePartitionReason", info.PartitionRemovalReason));
            }
            buttons.Add(new("ReadInstallation", ReadDetails, readable));
            buttons.Add(new("Reinstall", MaintenanceText.Reinstall, state is not (MaintenanceGateState.Preparing or MaintenanceGateState.Confirming)));
            buttons.Add(new("UninstallLinux", MaintenanceText.Uninstall(brand), open));
            buttons.Add(new("CloseWindow", MaintenanceText.Close, state != MaintenanceGateState.Confirming));
        }
        else if (route == StartupRoute.Interrupted)
        {
            // The window shows the engine's title and message above this
            // view. The buttons are the engine's own actions, no others (#610).
            var recovery = snapshot.InstallRecovery!;
            var actions = recovery.Actions;
            if (actions.ResumeInstall && recovery.DiscardsRootDisk) lines.Add(new("ResumeDiscardsDisk", MaintenanceText.ResumeDiscardsDisk));
            AddBootCheck();
            if (info is not null && actions.Remove)
            {
                offerDelete = open && !info.Orphaned;
                offerRemoveLinux = open && MaintenanceText.OffersRemoveLinux(info);
                offerPartition = open && !offerRemoveLinux && MaintenanceText.OffersPartition(info);
                if (!string.IsNullOrEmpty(info.PartitionRemovalReason)) lines.Add(new("ManagePartitionReason", info.PartitionRemovalReason));
            }
            if (actions.ResumeInstall) buttons.Add(new("ResumeInstall", MaintenanceText.Resume, state is not (MaintenanceGateState.Preparing or MaintenanceGateState.Confirming)));
            if (actions.RetryDeploy || actions.RepairBoot || actions.Remove) buttons.Add(new("ReadInstallation", ReadDetails, readable));
            if (actions.RetryDeploy) buttons.Add(new("TryAgain", MaintenanceText.TryAgain, open));
            if (actions.RepairBoot) buttons.Add(new("RepairBoot", MaintenanceText.RepairBoot, open && MaintenanceText.CanRepairBoot(boot)));
            // As on the Recovery screen, one click opens the session itself.
            if (actions.Remove) buttons.Add(new("RemoveLinux", MaintenanceText.Remove(brand), readable || open));
        }
        else
        {
            var verdict = snapshot.Recovery;
            lines.Add(new("RecoveryTitle", MaintenanceText.RecoveryTitle(verdict, brand)));
            lines.Add(new("RecoveryMessage", MaintenanceText.RecoveryMessage(verdict)));
            lines.Add(new("RecoverySafe", MaintenanceText.Safe));
            lines.Add(new("RecoverySafeDetail", MaintenanceText.SafeDetail));
            bool details = false;
            if (!string.IsNullOrEmpty(verdict?.Details)) { lines.Add(new("RecoveryDetails", verdict.Details)); details = true; }
            if (!MaintenanceText.HasVerdict(verdict) && snapshot.LastRun is { State: "failed" } failed)
            {
                string id = !string.IsNullOrEmpty(failed.PhaseId) ? failed.PhaseId : failed.Phase ?? "";
                if (id.Length != 0) { lines.Add(new("RecoveryStage", MaintenanceText.Stage(stepLabel(id)))); details = true; }
                if (!string.IsNullOrEmpty(failed.Error)) { lines.Add(new("RecoveryError", MaintenanceText.RecoveryError(failed.Error))); details = true; }
            }
            else if (!string.IsNullOrEmpty(verdict?.Phase)) { lines.Add(new("RecoveryStage", MaintenanceText.Stage(verdict.Phase))); details = true; }
            if (verdict?.LogTail is { Count: > 0 }) { lines.Add(new("RecoveryLogDetails", MaintenanceText.LogDetails, Technical: true)); lines.Add(new("RecoveryLog", MaintenanceText.LogTail(verdict), Technical: true)); details = true; }
            if (!details) lines.Add(new("RecoveryNoDetails", MaintenanceText.NoDetails));
            AddBootCheck();
            buttons.Add(new("ReadInstallation", ReadDetails, readable));
            // One click: the button opens the install session itself when it is
            // not open yet, then asks for the confirmation (#602).
            buttons.Add(new("RemoveLinux", MaintenanceText.Remove(brand), readable || open));
            buttons.Add(new("KeepWindowsOnly", MaintenanceText.KeepWindows, open && MaintenanceText.CanRestoreWindows(boot)));
            buttons.Add(new("RepairBoot", MaintenanceText.RepairBoot, open && MaintenanceText.CanRepairBoot(boot)));
            // The engine admits Try again only for a recorded attempt; the button mirrors it.
            buttons.Add(new("TryAgain", MaintenanceText.TryAgain, open && verdict?.CanTryAgain == true));
        }
        string status = state switch
        {
            MaintenanceGateState.Opening => RequestingPermission,
            MaintenanceGateState.Preparing => CheckingAction,
            MaintenanceGateState.Confirming => Working,
            MaintenanceGateState.Refused => gate!.Reason,
            MaintenanceGateState.Completed => string.Join("\n", new[] { MaintenanceText.Outcome(gate!.CompletedAction ?? "", route == StartupRoute.Recovery, brand, null), gate.Notice }.Where(text => !string.IsNullOrEmpty(text))),
            MaintenanceGateState.Failed => MaintenanceText.Outcome(gate!.LastAction ?? "", route == StartupRoute.Recovery, brand, gate.Reason),
            _ => "",
        };
        return new MaintenanceView(lines, buttons, offerDelete, offerPartition, offerRemoveLinux, status);

        void AddBootCheck()
        {
            if (boot is not null) lines.Add(new("RecoveryBootState", MaintenanceText.BootState(boot.BootState, brand)));
            else if (state == MaintenanceGateState.Opening) lines.Add(new("RecoveryBootState", MaintenanceText.CheckingBoot));
            if (boot is not null)
            {
                var bootLines = MaintenanceText.BootLines(boot);
                for (int index = 0; index < bootLines.Count; index++) lines.Add(new($"RecoveryBootLine{index}", bootLines[index], Technical: true));
            }
        }
    }
}
