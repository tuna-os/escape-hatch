using System.ComponentModel;
using System.Diagnostics;

namespace Wootc.Shell.Native;

// Declined: the person answered No (ERROR_CANCELLED). PolicyBlocked: Windows
// policy refused the request without a prompt (ERROR_ACCESS_DISABLED_BY_POLICY),
// e.g. ConsentPromptBehaviorUser=0 for a standard user, observed on hosted
// Windows. Both are refusals: no engine exists and nothing was changed.
internal sealed record RunasResult(Process? Process, bool Declined, bool PolicyBlocked = false);
internal static class RunasLaunch
{
    public static ProcessStartInfo Create(string engine, string session, int sourcePid, bool install = false, bool thenInstall = false)
    {
        if (!Path.IsPathFullyQualified(engine) || !ProtectedPackage.LowerHex(session, 32) || sourcePid <= 0)
            throw new InvalidDataException("Invalid retained native launch context");
        var start = new ProcessStartInfo(engine) { UseShellExecute = true, Verb = "runas", WorkingDirectory = Path.GetDirectoryName(engine)! };
        start.ArgumentList.Add("--native-serve"); start.ArgumentList.Add("--session"); start.ArgumentList.Add(session);
        start.ArgumentList.Add("--source-pid"); start.ArgumentList.Add(sourcePid.ToString(System.Globalization.CultureInfo.InvariantCulture));
        // A separate install-purpose engine; the assessment engine never gains it.
        if (install) { start.ArgumentList.Add("--purpose"); start.ArgumentList.Add("install"); }
        // The same elevated process then waits for one new install-purpose
        // connection (ADR 0006, decision 2). An install-purpose launch never
        // chains.
        else if (thenInstall) start.ArgumentList.Add("--then-install");
        return start;
    }
    // The pipe session of the install connection to a retained engine. The
    // engine derives the same name from the assessment session; the new
    // session id of the install connection travels in the hello.
    public static string InstallPipeSession(string assessmentSession)
    {
        if (!ProtectedPackage.LowerHex(assessmentSession, 32)) throw new InvalidDataException("Invalid retained native session");
        var sum = System.Security.Cryptography.SHA256.HashData(System.Text.Encoding.UTF8.GetBytes("wootc-install-connection:" + assessmentSession));
        return Convert.ToHexString(sum, 0, 16).ToLowerInvariant();
    }
    public static async Task<RunasResult> StartAsync(ProcessStartInfo request, Func<ProcessStartInfo, Process?> launch)
    {
        try { return new(await Task.Run(() => launch(request)), false); }
        catch (Win32Exception error) when (error.NativeErrorCode == 1223) { return new(null, true); }
        catch (Win32Exception error) when (error.NativeErrorCode == 1260) { return new(null, true, true); }
    }
}
