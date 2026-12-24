using System.Globalization;
using System.Text.Json;

namespace Wootc.Shell.Core;

public enum LogonContinueStep { Open, Wait, Exit }

// The logon-open mode (ADR 0006). After an install from a standard account,
// a scheduled task of that person starts this app at logon with one fixed
// argument, without elevation. The app shows its window only when this Windows
// start offers Continue, and otherwise ends without a word. The mode only shows
// things: it starts no engine and asks for no elevation.
public static class LogonContinue
{
    // logonOpenArgument in app/recovery_tasks.go.
    public const string Argument = "--logon-continue";

    // The startup task (SYSTEM) writes the status, and it can finish after logon.
    public static readonly TimeSpan WaitLimit = TimeSpan.FromMinutes(3);
    public static readonly TimeSpan PollInterval = TimeSpan.FromSeconds(5);

    public static bool Requested(IReadOnlyList<string> arguments) => arguments.Count == 1 && arguments[0] == Argument;

    // status is null when no drive holds one readable, protected status.
    public static LogonContinueStep Decide(LogonStatus? status, DateTimeOffset windowsStart, string appPath, bool alreadyOpen, TimeSpan waited)
    {
        if (alreadyOpen) return LogonContinueStep.Exit;
        // A status from an earlier Windows start says nothing about this one.
        if (status?.WrittenAt is not { } writtenAt || writtenAt < windowsStart)
            return waited < WaitLimit ? LogonContinueStep.Wait : LogonContinueStep.Exit;
        return status.OffersContinue && appPath.Length != 0 && string.Equals(status.ShellPath, appPath, StringComparison.OrdinalIgnoreCase)
            ? LogonContinueStep.Open
            : LogonContinueStep.Exit;
    }

    // The same fields as LogonOpenRecord in app/logon_open.go.
    public static string OpenRecord(string path, int processId, DateTimeOffset openedAt) => JsonSerializer.Serialize(new
    {
        path,
        processId,
        openedAt = openedAt.UtcDateTime.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture),
    });
}
