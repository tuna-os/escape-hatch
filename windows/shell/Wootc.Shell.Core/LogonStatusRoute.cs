using System.Globalization;
using System.Text.Json;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// What install\logon-status.json says (LogonStatus in app/standard_account.go).
// WrittenAt is null when the file has no usable date.
public sealed record LogonStatus(string Verdict, bool CanContinue, DateTimeOffset? WrittenAt, string ShellPath, bool KeyRequestPending = false)
{
    public bool OffersContinue => Verdict == "deployed" && CanContinue;
}

// The pre-connection route (ADR 0006). When the app opens at logon after a
// standard-account install, the shell reads install\logon-status.json
// without elevation and shows the Continue screen before any engine
// connects. The caller reads only a file whose owner and DACL prove that
// SYSTEM or Administrators wrote it (LogonStatusProtection). The route only
// shows things: it never acts. Continue launches the elevated maintenance-purpose engine,
// which re-reads its own state and refuses if anything changed.
public static class LogonStatusRoute
{
    public const int MaxBytes = 64 << 10;
    public const string FileName = "logon-status.json";

    // The Continue screen from the file stays only while the engine has not
    // refused or failed. After that the person takes today's flow (Check this PC).
    public static bool StaysAfter(MaintenanceGateState state) => state is not (MaintenanceGateState.Refused or MaintenanceGateState.Failed);

    // Why the engine refused or failed, or "". Leaving the route disposes the
    // gate and hides its panel, so the window keeps this text for the page the
    // person lands on.
    public static string FailureOf(MaintenanceGate? gate) =>
        gate is { State: MaintenanceGateState.Refused or MaintenanceGateState.Failed } ? gate.Reason : "";

    // The reason shows until the person checks this PC.
    public static string ShownFailure(string failure, ConnectionState connection) =>
        connection == ConnectionState.Offline ? failure : "";

    // The file the engine writes on each fixed drive: <drive>:\wootc\install\.
    public static IEnumerable<string> CandidatePaths(IEnumerable<string> fixedDriveRoots) =>
        fixedDriveRoots.Select(root => Path.Combine(root, "wootc", "install", FileName));

    // The status in the file, or null when the file is malformed.
    public static LogonStatus? ParseStatus(string? json)
    {
        if (string.IsNullOrWhiteSpace(json) || System.Text.Encoding.UTF8.GetByteCount(json) > MaxBytes) return null;
        try
        {
            using var document = JsonDocument.Parse(json);
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return null;
            if (!root.TryGetProperty("schemaVersion", out var schema) || schema.ValueKind != JsonValueKind.Number || !schema.TryGetInt32(out int version) || version != 1) return null;
            if (!root.TryGetProperty("verdict", out var verdict) || verdict.ValueKind != JsonValueKind.String) return null;
            bool canContinue = root.TryGetProperty("canContinue", out var offered) && offered.ValueKind == JsonValueKind.True;
            DateTimeOffset? writtenAt = root.TryGetProperty("writtenAt", out var written) && written.ValueKind == JsonValueKind.String &&
                DateTimeOffset.TryParse(written.GetString(), CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var date) ? date : null;
            string shellPath = root.TryGetProperty("shellPath", out var shell) && shell.ValueKind == JsonValueKind.String ? shell.GetString()! : "";
            bool keyRequestPending = root.TryGetProperty("keyRequestPending", out var pending) && pending.ValueKind == JsonValueKind.True;
            return new LogonStatus(verdict.GetString()!, canContinue, writtenAt, shellPath, keyRequestPending);
        }
        catch (JsonException) { return null; }
    }

    // The startup snapshot for the Continue screen, or null when the file is
    // malformed or says anything but "Continue is offered after a deployed
    // install". Null means: take today's flow (Check this PC).
    public static StartupSnapshot? Parse(string? json) => ParseStatus(json) is { OffersContinue: true } status
        ? new StartupSnapshot(
            new InstallStatus { Existing = true },
            new RecoveryVerdict { Verdict = "deployed", CanContinue = true },
            new LifecycleState { State = "deployed" },
            KeyRequestPending: status.KeyRequestPending)
        : null;

    // The Continue screen from the one drive that offers it.
    public static StartupSnapshot? Read(IEnumerable<string> candidatePaths, Func<string, string?> readFile) => ReadOne(candidatePaths, readFile, Parse);

    // The status from the one drive that holds one, whatever it says.
    public static LogonStatus? ReadStatus(IEnumerable<string> candidatePaths, Func<string, string?> readFile) => ReadOne(candidatePaths, readFile, ParseStatus);

    // Reads every candidate. Any failure to read is "no route".
    private static T? ReadOne<T>(IEnumerable<string> candidatePaths, Func<string, string?> readFile, Func<string?, T?> parse) where T : class
    {
        T? found = null;
        foreach (string path in candidatePaths)
        {
            string? text;
            try { text = readFile(path); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { continue; }
            var parsed = parse(text);
            if (parsed is null) continue;
            // Two drives claiming a status is ambiguous: take today's flow.
            if (found is not null) return null;
            found = parsed;
        }
        return found;
    }
}
