using System.Text.Json;

namespace Wootc.Shell.Core;

// The native window's drive loop, the counterpart of startE2EDrive in
// the removed Wails drive loop (#346). Each tick reads the harness directive through
// the engine, performs at most one command through the view, and reports the
// view's state back through the engine. The engine binds every report to the
// directive it returned, so a report for another run is never written.
//
// Drive mode is diagnostic: no failure here may break the window. A failed
// read is retried on the next tick; a malformed, changed or second directive
// is never followed.

// The engine side of the loop: E2EDriveDirective, E2EDriveReport and
// E2EDriveReady over the authenticated configuration session.
public interface IE2EDriveChannel
{
    Task<string> ReadDirectiveAsync(CancellationToken cancellationToken);
    Task ReportAsync(string state, CancellationToken cancellationToken);
    Task ReadyAsync(string state, CancellationToken cancellationToken);
}

// The window side: what is on screen, and the controls a person would use.
public interface IE2EDriveView
{
    DriveObservation Observe();
    // Fill the form from the directive through the configuration view-model.
    DriveMappingObservation MapInstall(E2EDriveDirective directive);
    // The install controls a person uses. True only when the engine accepted
    // the confirmation and the install started. The plan check behind it can
    // take minutes (a second elevation, then PrepareNativeInstall); the loop
    // never awaits it inside a tick, so the window keeps reporting meanwhile.
    Task<bool> ClickInstallAsync();
    // Check the MOK guide's "I'm ready" box on the done screen.
    void AcknowledgeMok();
    // The Manage screen's "Move…" button, through the same confirm and grant
    // path as a real click: it reads the installation, then answers the
    // confirmation itself. True when the engine accepted the move; false when
    // Move is not offered. The loop never awaits it inside a tick.
    Task<bool> ClickManageMoveAsync();
    Task RebootAsync();
}

public sealed class E2EDriveLoop
{
    public const int PollMilliseconds = 2000;
    private readonly IE2EDriveChannel channel;
    private readonly IE2EDriveView view;
    // The Install click whose plan check or confirmation is still running.
    private Task<bool>? pendingClick;
    // The Manage Move click, still at its confirmation or running.
    private Task<bool>? pendingMove;
    private int moveAttempts;
    public const int MaxMoveAttempts = 3;
    public bool MovePending => pendingMove is { IsCompleted: false };
    public E2EDriveSession Session { get; } = new();
    // True while the engine is still checking or confirming the clicked plan.
    public bool InstallPending => pendingClick is not null;

    public E2EDriveLoop(IE2EDriveChannel channel, IE2EDriveView view)
    {
        this.channel = channel ?? throw new ArgumentNullException(nameof(channel));
        this.view = view ?? throw new ArgumentNullException(nameof(view));
    }

    // The readiness marker carries only the schema and the screen, as the
    // Wails loop's does; it binds to no directive.
    public static string ReadyState(DriveScreen screen)
    {
        using var buffer = new MemoryStream();
        using (var writer = new Utf8JsonWriter(buffer))
        {
            writer.WriteStartObject();
            writer.WriteNumber("schemaVersion", 1);
            writer.WriteString("screen", screen.ToString().ToLowerInvariant());
            writer.WriteEndObject();
        }
        return System.Text.Encoding.UTF8.GetString(buffer.ToArray());
    }

    public async Task TickAsync(CancellationToken cancellationToken = default)
    {
        string raw = "";
        try { raw = await channel.ReadDirectiveAsync(cancellationToken) ?? ""; }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch { /* A transient read failure: signal readiness and retry. */ }
        if (raw.StartsWith('﻿')) raw = raw[1..];
        if (raw.Length == 0)
        {
            // No directive yet. Readiness is observable before one exists.
            try { await channel.ReadyAsync(ReadyState(view.Observe().Screen), cancellationToken); }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
            catch { /* Best effort; the next tick retries. */ }
            return;
        }
        E2EDriveDirective directive;
        DriveCommand command;
        try
        {
            directive = E2EDriveDirective.Parse(raw);
            command = Session.Next(directive, view.Observe());
        }
        catch (Exception error) when (error is InvalidDataException or JsonException)
        {
            // A malformed directive, another run, or a second install
            // directive: never followed, never reported against.
            return;
        }
        switch (command)
        {
            case DriveCommand.MapInstall:
                try
                {
                    var outcome = view.MapInstall(directive);
                    Session.MarkMapped(directive);
                    // A refused target is reported, not swallowed. An image
                    // mismatch is reported through imageMismatch instead.
                    if (!outcome.Mapped && !outcome.ImageMismatch)
                        Session.MarkRefused(outcome.BlockedReason.Length != 0 ? outcome.BlockedReason : "The drive directive could not be mapped.");
                }
                catch (Exception error) when (error is not OperationCanceledException)
                {
                    Session.MarkMapped(directive);
                    Session.MarkRefused("The drive directive could not be mapped: " + error.Message);
                }
                break;
            case DriveCommand.ClickInstall:
                // Before the click: a click whose handler partly ran is never replayed.
                Session.MarkInstallRequested();
                try { pendingClick = view.ClickInstallAsync(); }
                catch (Exception error) when (error is not OperationCanceledException) { pendingClick = Task.FromException<bool>(error); }
                break;
            case DriveCommand.ClickManageMove:
                if (pendingMove is not null) break;
                moveAttempts++;
                try { pendingMove = view.ClickManageMoveAsync(); }
                catch (Exception error) when (error is not OperationCanceledException) { pendingMove = Task.FromException<bool>(error); }
                break;
            case DriveCommand.AcknowledgeMok:
                // The next tick observes the box and then restarts.
                try { view.AcknowledgeMok(); }
                catch (Exception error) when (error is not OperationCanceledException) { /* The next tick asks again. */ }
                break;
            case DriveCommand.Reboot:
                Session.MarkRebootDriven();
                try
                {
                    await view.RebootAsync();
                    Session.MarkRebootResult(null);
                }
                catch (Exception error) when (error is not OperationCanceledException)
                {
                    // The report carries the failure; the done screen stays up.
                    Session.MarkRebootResult(string.IsNullOrWhiteSpace(error.Message) ? error.GetType().Name : error.Message);
                }
                break;
        }
        // The click's outcome, once the engine answered. Until then the
        // window reports what it shows, every tick, and the clicked control
        // is neither offered nor refused (installBtnDisabled null): the plan
        // check took about two minutes in native E2E runs 38923119161 and
        // 38931058878, and a tick that awaited it wrote no report at all.
        if (pendingClick is { IsCompleted: true } finished)
        {
            pendingClick = null;
            Settle(finished);
        }
        if (pendingMove is { IsCompleted: true } moved)
        {
            pendingMove = null;
            if (moved.IsCompletedSuccessfully && moved.Result) Session.MarkManageMoveRequested();
            else
            {
                Session.MarkManageMoveFailure(moved.IsFaulted ? moved.Exception!.GetBaseException().Message : "Move is not offered");
                // Not offered yet: read again next tick, a few times. A fault
                // may have part-run the click, so it is never replayed.
                if (moveAttempts >= MaxMoveAttempts || moved.IsFaulted) Session.MarkManageMoveRequested();
            }
        }
        var observed = view.Observe();
        if (pendingClick is not null) observed = observed with { InstallButtonDisabled = null };
        string? report = Session.Report(directive, observed);
        if (report is null) return;
        try { await channel.ReportAsync(report, cancellationToken); }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch { /* The next tick reports again. */ }
    }

    private void Settle(Task<bool> click)
    {
        bool started = click.IsCompletedSuccessfully && click.Result;
        if (started) { Session.MarkInstallDriven(); return; }
        string? failure = click.IsFaulted ? click.Exception!.GetBaseException().Message
            : click.IsCanceled ? "the click was cancelled" : null;
        // The click is never replayed, so an install that did not start ends
        // this drive. Say why, or the harness sees a disabled form with no
        // error and waits for nothing (native E2E run 38849303170).
        var after = view.Observe();
        string reason = !string.IsNullOrWhiteSpace(after.Error) ? after.Error
            : !string.IsNullOrWhiteSpace(failure) ? "The install could not start: " + failure
            : "The engine did not grant this plan, so the install did not start." +
              (string.IsNullOrWhiteSpace(after.Hint) ? "" : " " + after.Hint);
        Session.MarkRefused(reason);
    }
}
