using System.Diagnostics;
using Wootc.Shell.Core;

namespace Wootc.Shell.Native;

// The Windows side of the logon-open mode (LogonContinue). It runs before any
// window exists, so it may block, and a failure means: show nothing.
public static class LogonContinueStart
{
    public static bool ShouldOpen()
    {
        try
        {
            string app = Environment.ProcessPath ?? "";
            var windowsStart = DateTimeOffset.UtcNow - TimeSpan.FromMilliseconds(Environment.TickCount64);
            var waited = Stopwatch.StartNew();
            while (true)
            {
                var status = LogonStatusRoute.ReadStatus(ProtectedLogonStatus.CandidatePaths(), ProtectedLogonStatus.Read);
                switch (LogonContinue.Decide(status, windowsStart, app, AlreadyOpen(app), waited.Elapsed))
                {
                    case LogonContinueStep.Open:
                        WriteOpenRecord(app);
                        return true;
                    case LogonContinueStep.Exit:
                        return false;
                }
                Thread.Sleep(LogonContinue.PollInterval);
            }
        }
        catch (Exception) { return false; }
    }

    // Another process of this same file in this Windows session.
    private static bool AlreadyOpen(string app)
    {
        using var self = Process.GetCurrentProcess();
        bool open = false;
        foreach (var other in Process.GetProcessesByName(self.ProcessName))
        {
            using (other)
            {
                try
                {
                    open |= other.Id != self.Id && other.SessionId == self.SessionId &&
                        string.Equals(other.MainModule?.FileName, app, StringComparison.OrdinalIgnoreCase);
                }
                // It ended, or it belongs to another account.
                catch (Exception error) when (error is InvalidOperationException or System.ComponentModel.Win32Exception) { }
            }
        }
        return open;
    }

    // For the E2E harness, which compares the process ID with the app it sees.
    // Written before the window, so the record exists when the window does.
    private static void WriteOpenRecord(string app)
    {
        try
        {
            string folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "wootc");
            Directory.CreateDirectory(folder);
            File.WriteAllText(Path.Combine(folder, "logon-open.json"), LogonContinue.OpenRecord(app, Environment.ProcessId, DateTimeOffset.UtcNow));
        }
        catch (Exception) { }
    }
}
