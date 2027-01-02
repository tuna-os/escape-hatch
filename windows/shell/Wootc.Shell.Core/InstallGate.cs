using System.Text.RegularExpressions;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

public enum InstallGateState { Idle, Preparing, Granted, Refused, Confirming, Started, Failed, Cancelling, Cancelled, Finished, Restarting }

// Install is enabled only by an engine grant for the exact plan on screen.
// Each plan gets its own install-purpose session. The assessment's engine
// serves the first one without a new prompt (ADR 0006); Windows asks for
// permission again for a later one. A changed form discards the grant and that
// session. Confirming uses the grant's intent once: success or failure, a retry
// needs a new plan.
public sealed class InstallGate : IAsyncDisposable
{
    private static readonly Regex LowerHex32 = new("^[0-9a-f]{32}$", RegexOptions.CultureInvariant);
    private readonly IEngineConnector connector;
    private readonly string brandId;
    private readonly TimeProvider time;
    private readonly SemaphoreSlim gate = new(1, 1);
    private IInstallEngineSession? session;
    private string sessionId = "";
    private readonly object stateLock = new();
    private InstallGateState state = InstallGateState.Idle;
    public InstallGateState State { get { lock (stateLock) return state; } private set { lock (stateLock) state = value; } }
    // The progress of a confirmed install, fed by this session's events.
    public InstallProgress? Progress { get; private set; }
    // Raised on the engine reader thread; the view marshals it.
    public event Action? Changed;
    public string Reason { get; private set; } = "";
    public NativeInstallGrant? Grant { get; private set; }
    // The mode of the last granted plan. It outlives the grant: the done page
    // says which system starts by default (#948).
    public bool SwitchKeep { get; private set; }
    // What the review page warns about before Install, for the grant it confirms.
    public IReadOnlyList<string> GraphicsWarnings => CanInstall ? Grant!.GraphicsWarnings : Array.Empty<string>();
    // An error event, or the engine's own status, said that the confirmed
    // install stopped. A cancel that did not finish says neither.
    private bool stopped;
    // The install failed and nothing runs any more: Back leaves it.
    public bool CanLeaveFailure { get { lock (stateLock) return state == InstallGateState.Failed && Progress is not null && stopped; } }
    // The cancel did not finish, so the install may still run in this session.
    public bool CancelUnfinished { get { lock (stateLock) return state == InstallGateState.Failed && Progress is not null && !stopped; } }
    public bool CanCancel => State == InstallGateState.Started || CancelUnfinished;
    public bool CanInstall => State == InstallGateState.Granted && Grant is not null;
    private DateTimeOffset checkStarted;
    // How long the engine has been checking the current plan, or null when no
    // check runs. The check can need a second elevation and needs the engine's own
    // observation of the system and storage, so it can take minutes; the
    // window shows this time so the person sees the check is still running.
    public TimeSpan? CheckElapsed => State == InstallGateState.Preparing ? time.GetUtcNow() - checkStarted : null;

    public InstallGate(IEngineConnector connector, string brandId, TimeProvider? time = null)
    {
        if (string.IsNullOrWhiteSpace(brandId)) throw new ArgumentException("Brand identity is required", nameof(brandId));
        this.connector = connector;
        this.brandId = brandId;
        this.time = time ?? TimeProvider.System;
    }

    public async Task PrepareAsync(InstallConfig plan, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(plan);
        if (!await gate.WaitAsync(0, cancellationToken)) return;
        try
        {
            if (State is not (InstallGateState.Idle or InstallGateState.Granted or InstallGateState.Refused or InstallGateState.Failed or InstallGateState.Cancelled) || CancelUnfinished) return;
            await CloseSessionAsync();
            Progress = null;
            SwitchKeep = false;
            checkStarted = time.GetUtcNow();
            State = InstallGateState.Preparing;
            Reason = "";
            // The view shows the running check now. A check that starts after
            // another one ended, as in ReplaceAsync, has no caller to update it.
            Changed?.Invoke();
            sessionId = Guid.NewGuid().ToString("N");
            var attempt = await connector.ConnectAsync(new ConnectRequest(sessionId, Install: true, FromAssessment: true), cancellationToken);
            if (attempt.Outcome != ConnectionOutcome.Connected || attempt.Session is not IInstallEngineSession opened)
            {
                if (attempt.Session is not null) await attempt.Session.DisposeAsync();
                Refuse(attempt.Reason ?? "The install session is unavailable.");
                return;
            }
            session = opened;
            var grant = await opened.PrepareInstallAsync(plan, cancellationToken);
            string? mismatch = Mismatch(grant, plan);
            if (mismatch is not null) { await CloseSessionAsync(); Refuse(mismatch); return; }
            Grant = grant;
            SwitchKeep = grant.SwitchKeep;
            State = InstallGateState.Granted;
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            string? cleanup = await CloseSessionAfterFailureAsync();
            if (cleanup is null) State = InstallGateState.Idle;
            else Refuse(cleanup);
        }
        catch (Exception error)
        {
            // The plan check failed. Closing its session can fail too (an
            // engine still busy past its disconnect deadline); that must not
            // leave the gate in Preparing with no reason, which looks like a
            // check still running and disables the form for good.
            string reason = error is OperationCanceledException
                ? "The engine did not finish checking this plan in time."
                : error.Message;
            string? cleanup = await CloseSessionAfterFailureAsync();
            Refuse(cleanup is null ? reason : $"{reason} {cleanup}");
        }
        finally
        {
            gate.Release();
            // Every outcome reaches the view, including the early returns.
            Changed?.Invoke();
        }
    }

    // Closes the session of a failed check. Returns why cleanup failed, or null.
    private async Task<string?> CloseSessionAfterFailureAsync()
    {
        try { await CloseSessionAsync(); return null; }
        catch (Exception error) { return string.IsNullOrWhiteSpace(error.Message) ? "The engine session did not close." : error.Message; }
    }

    // Confirming sends only the grant's intent. The engine runs the plan it
    // granted, never a plan supplied with the confirmation. Progress is
    // subscribed first, so no early event of the install is lost.
    public async Task ConfirmAsync(IEnumerable<StepDefinition> steps, CancellationToken cancellationToken = default)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (!CanInstall || session is null) throw new InvalidOperationException("No granted install plan");
            var progress = new InstallProgress(steps);
            Progress = progress;
            stopped = false;
            State = InstallGateState.Confirming;
            session.ProgressReceived += OnProgress;
            try
            {
                await session.ConfirmInstallAsync(Grant!, cancellationToken);
                lock (stateLock) { if (state == InstallGateState.Confirming) state = InstallGateState.Started; }
            }
            // The install ran and ended, only the answer was lost: OnProgress
            // already shows that end.
            catch (Exception) when (Ended) { }
            catch (Exception error)
            {
                session.ProgressReceived -= OnProgress;
                Grant = null;
                Progress = null;
                await CloseSessionAsync();
                State = InstallGateState.Failed;
                Reason = error.Message;
            }
        }
        finally { gate.Release(); }
        Changed?.Invoke();
    }

    private void OnProgress(ProgressEvent update)
    {
        lock (stateLock)
        {
            // An install that a cancel did not stop still reports its end.
            if (Progress is null || !(state is InstallGateState.Confirming or InstallGateState.Started or InstallGateState.Cancelling || CancelUnfinished)) return;
            Progress.Apply(update);
            if (Progress.Error is not null) stopped = true;
            // A cancel in progress shows this end itself, once the engine answers.
            if (state != InstallGateState.Cancelling) ShowEnd();
        }
        Changed?.Invoke();
    }

    // Takes the state from the end that the install itself reported. False
    // when it reported none. The caller holds stateLock.
    private bool ShowEnd()
    {
        if (Progress is { Done: true }) { state = InstallGateState.Finished; return true; }
        if (Progress?.Error is { } error) { state = InstallGateState.Failed; Reason = error; return true; }
        return false;
    }

    // The engine sets its status before it sends the last event, so the status
    // can bring the end of the install first. The caller holds stateLock.
    private void ApplyEnd(InstallStatus status)
    {
        if (Progress is null or { Done: true } or { Error: not null }) return;
        if (status.Done) Progress.Apply(new ProgressEvent { Step = "done", Percent = 100, Done = true });
        else if (!string.IsNullOrEmpty(status.Error)) Progress.Apply(new ProgressEvent { Step = "error", Message = status.Error, Error = status.Error });
    }

    private bool Ended { get { lock (stateLock) return Progress is { Done: true } or { Error: not null }; } }

    // Cancel goes through the install session; the session stays open until
    // the engine reports the install stopped, because closing it is itself a
    // cancellation request that must not race the first one. A cancel that did
    // not finish keeps the session too, and can be asked for again.
    public async Task CancelAsync(CancellationToken cancellationToken = default)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (!CanCancel || session is null) return;
            State = InstallGateState.Cancelling;
            Changed?.Invoke();
            try
            {
                await session.CancelInstallAsync(cancellationToken);
                using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
                deadline.CancelAfter(TimeSpan.FromMinutes(5));
                InstallStatus status;
                while ((status = await session.GetInstallStatusAsync(deadline.Token)).Running) await Task.Delay(500, deadline.Token);
                bool ended;
                lock (stateLock)
                {
                    stopped = true;
                    ApplyEnd(status);
                    ended = ShowEnd();
                }
                // An install that failed or finished before the cancel reached
                // it was not cancelled. It keeps its session, as it does
                // without a cancel: Back or the restart needs it.
                if (!ended)
                {
                    session.ProgressReceived -= OnProgress;
                    await CloseSessionAsync();
                    State = InstallGateState.Cancelled;
                }
            }
            catch (Exception error)
            {
                lock (stateLock)
                {
                    // The install can end before the cancel reaches it.
                    if (!ShowEnd()) { state = InstallGateState.Failed; Reason = error is OperationCanceledException ? "The installation did not stop in time." : error.Message; }
                }
            }
        }
        finally { gate.Release(); }
        Changed?.Invoke();
    }

    // Back on the progress page of a failed install: its session closes and its
    // progress goes, so the review page shows and a new check can start.
    public async Task LeaveFailureAsync()
    {
        await gate.WaitAsync();
        try
        {
            if (!CanLeaveFailure) return;
            if (session is not null) session.ProgressReceived -= OnProgress;
            string? cleanup = await CloseSessionAfterFailureAsync();
            Progress = null;
            Reason = "";
            if (cleanup is null) State = InstallGateState.Idle;
            else Refuse(cleanup);
        }
        finally { gate.Release(); }
        Changed?.Invoke();
    }

    // Only a finished install of this session can request the restart.
    public async Task RebootAsync(CancellationToken cancellationToken = default)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (State != InstallGateState.Finished || session is null) throw new InvalidOperationException("No finished installation");
            State = InstallGateState.Restarting;
            try { await session.RebootAsync(cancellationToken); }
            catch (Exception error) { State = InstallGateState.Finished; Reason = error.Message; throw; }
        }
        finally { gate.Release(); }
    }

    // Checks a changed plan: waits for a check that still runs on the old plan,
    // discards it, then starts the new one. PrepareAsync alone returns at once
    // while another check holds the gate, so the changed plan got no check.
    public async Task ReplaceAsync(InstallConfig plan, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(plan);
        await InvalidateAsync();
        await PrepareAsync(plan, cancellationToken);
    }

    // A form change discards the grant and its session. A started install
    // keeps its session: closing it would cancel the running install.
    public async Task InvalidateAsync()
    {
        await gate.WaitAsync();
        try
        {
            if (State is not (InstallGateState.Preparing or InstallGateState.Granted or InstallGateState.Refused)) return;
            await CloseSessionAsync();
            State = InstallGateState.Idle;
            Reason = "";
        }
        finally { gate.Release(); }
    }

    private string? Mismatch(NativeInstallGrant grant, InstallConfig plan)
    {
        string encryption = plan.Encryption.Length == 0 ? "none" : plan.Encryption;
        if (grant is null || grant.SchemaVersion != 1 || grant.Session != sessionId || grant.BrandId != brandId || !LowerHex32.IsMatch(grant.IntentId))
            return "The engine's install grant does not belong to this session.";
        if (grant.ImageRef != plan.ImageRef || grant.StorageDrive != plan.StorageDrive || grant.DiskSizeGB != plan.DiskSizeGB || grant.Encryption != encryption)
            return "The engine granted a different plan from the one on screen.";
        if (plan.ProfileAccounts is not null &&
            (grant.ProfileAccounts.Count != plan.ProfileAccounts.Count || plan.ProfileAccounts.Any(expected =>
                !grant.ProfileAccounts.Any(actual => actual.WindowsDir == expected.WindowsDir && actual.LinuxUser == expected.LinuxUser))))
            return "The engine granted different profile accounts from the ones on screen.";
        return null;
    }

    private void Refuse(string reason)
    {
        Grant = null;
        State = InstallGateState.Refused;
        Reason = string.IsNullOrWhiteSpace(reason) ? "The engine refused this plan." : reason;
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

// The words beside the install controls for each gate state.
public static class InstallGateText
{
    public const string Checking = "Checking this plan with the engine";
    public const string CheckingWait = "Windows can ask for permission. The engine reads this computer and its storage. This can take a few minutes. Nothing changes until you confirm.";

    public static string Status(InstallGateState state, string reason, TimeSpan? checkElapsed = null) => state switch
    {
        InstallGateState.Preparing => checkElapsed is { } elapsed && elapsed >= TimeSpan.FromSeconds(1)
            ? $"{Checking} ({Elapsed(elapsed)}). {CheckingWait}" : Checking,
        InstallGateState.Granted => "The engine accepted this plan. Nothing changes until you confirm.",
        InstallGateState.Refused or InstallGateState.Failed => reason,
        InstallGateState.Confirming => "Starting the installation",
        InstallGateState.Started => "The installation started. Keep this window open.",
        InstallGateState.Cancelling => "Cancelling the installation",
        InstallGateState.Cancelled => "The installation was cancelled.",
        _ => "",
    };

    // "45 s", "1 min 05 s": whole seconds, so the text changes once a second.
    public static string Elapsed(TimeSpan elapsed)
    {
        long seconds = Math.Max(0, (long)elapsed.TotalSeconds);
        return seconds < 60 ? $"{seconds} s" : $"{seconds / 60} min {seconds % 60:00} s";
    }
}
