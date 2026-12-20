using System.Text.Json;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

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

    // The file the engine writes on each fixed drive: <drive>:\wootc\install\.
    public static IEnumerable<string> CandidatePaths(IEnumerable<string> fixedDriveRoots) =>
        fixedDriveRoots.Select(root => Path.Combine(root, "wootc", "install", FileName));

    // The startup snapshot for the Continue screen, or null when the file is
    // malformed or says anything but "Continue is offered after a deployed
    // install". Null means: take today's flow (Check this PC).
    public static StartupSnapshot? Parse(string? json)
    {
        if (string.IsNullOrWhiteSpace(json) || System.Text.Encoding.UTF8.GetByteCount(json) > MaxBytes) return null;
        try
        {
            using var document = JsonDocument.Parse(json);
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return null;
            if (!root.TryGetProperty("schemaVersion", out var schema) || schema.ValueKind != JsonValueKind.Number || !schema.TryGetInt32(out int version) || version != 1) return null;
            if (!root.TryGetProperty("verdict", out var verdict) || verdict.ValueKind != JsonValueKind.String || verdict.GetString() != "deployed") return null;
            if (!root.TryGetProperty("canContinue", out var canContinue) || canContinue.ValueKind != JsonValueKind.True) return null;
            return new StartupSnapshot(
                new InstallStatus { Existing = true },
                new RecoveryVerdict { Verdict = "deployed", CanContinue = true },
                new LifecycleState { State = "deployed" });
        }
        catch (JsonException) { return null; }
    }

    // Reads the first readable candidate. Any failure to read is "no route".
    public static StartupSnapshot? Read(IEnumerable<string> candidatePaths, Func<string, string?> readFile)
    {
        StartupSnapshot? found = null;
        foreach (string path in candidatePaths)
        {
            string? text;
            try { text = readFile(path); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { continue; }
            var snapshot = Parse(text);
            if (snapshot is null) continue;
            // Two drives claiming a status is ambiguous: take today's flow.
            if (found is not null) return null;
            found = snapshot;
        }
        return found;
    }
}
