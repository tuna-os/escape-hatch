using System.Text;

namespace Wootc.Shell.Core.MediaWriter;

public enum HelperOutcomeKind { Succeeded, Failed, Cancelled, ElevationDeclined }

// What one helper run ended with. Succeeded needs both the subcommand's
// result event (done for build, medium, write and system --out; signature for
// check-image; the event of the same name for catalog, drives, version,
// moves, systems, system and listings) and exit code 0 (helper/PROTOCOL.md); anything else
// is a failure, a cancellation or a declined elevation, never an assumed
// success.
public sealed record HelperOutcome(HelperOutcomeKind Kind, int? ExitCode, HelperEvent? Result, string ErrorKind, string Message)
{
    public bool Succeeded => Kind == HelperOutcomeKind.Succeeded;
    public HelperDone? Done => Result as HelperDone;
}

public interface IMediaHelper
{
    Task<HelperOutcome> RunAsync(IReadOnlyList<string> arguments, bool elevated, Action<HelperEvent> onEvent, CancellationToken cancellationToken);
}

public sealed class MediaHelperClient : IMediaHelper
{
    public const string HelperFileName = "tunaos-media-helper.exe";
    public const int ExitOk = 0, ExitCancelled = 130;

    private readonly string helperPath;
    private readonly IHelperProcessLauncher launcher;
    private readonly string workDirectory;
    private readonly TimeSpan pollInterval;
    private readonly TimeSpan cancelGrace;

    // workDirectory holds the --events and --cancel-file of each run; an
    // elevated helper must be able to write there.
    public MediaHelperClient(string helperPath, IHelperProcessLauncher launcher, string workDirectory, TimeSpan? pollInterval = null, TimeSpan? cancelGrace = null)
    {
        this.helperPath = helperPath;
        this.launcher = launcher;
        this.workDirectory = workDirectory;
        this.pollInterval = pollInterval ?? TimeSpan.FromMilliseconds(200);
        this.cancelGrace = cancelGrace ?? TimeSpan.FromSeconds(15);
    }

    // Runs one subcommand to its end. Cancelling the token creates the
    // cancel file, which the helper polls; a helper that has not stopped
    // after the grace period is killed where the shell is allowed to.
    // onEvent runs on the caller's synchronization context.
    public async Task<HelperOutcome> RunAsync(IReadOnlyList<string> arguments, bool elevated, Action<HelperEvent> onEvent, CancellationToken cancellationToken)
    {
        string run = Guid.NewGuid().ToString("N");
        string eventsPath = Path.Combine(workDirectory, $"events-{run}.jsonl");
        string cancelPath = Path.Combine(workDirectory, $"cancel-{run}");
        try
        {
            Directory.CreateDirectory(workDirectory);
            File.WriteAllBytes(eventsPath, []);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            return new(HelperOutcomeKind.Failed, null, null, "storage", $"The media helper's event file could not be created in {workDirectory}: {error.Message}");
        }
        string lastStandardError = "";
        try
        {
            if (cancellationToken.IsCancellationRequested) return new(HelperOutcomeKind.Cancelled, null, null, "cancelled", "Cancelled.");
            var launch = new HelperLaunch(helperPath, [.. arguments, "--events", eventsPath, "--cancel-file", cancelPath], elevated,
                line => { if (!string.IsNullOrWhiteSpace(line)) Volatile.Write(ref lastStandardError, line.Trim()); });
            IHelperProcess process;
            try { process = launcher.Start(launch); }
            catch (HelperElevationDeclinedException)
            {
                return new(HelperOutcomeKind.ElevationDeclined, null, null, "permission", "Windows did not give administrator permission, so nothing was written.");
            }
            catch (FileNotFoundException)
            {
                return new(HelperOutcomeKind.Failed, null, null, "engine", $"{HelperFileName} is missing beside this app. Reinstall the app.");
            }
            using (process)
            {
                HelperEvent? result = null;
                HelperError? error = null;
                bool cancelRequested = false;
                Func<HelperEvent, bool> isResult = arguments.Count == 0 ? _ => false : arguments[0] switch
                {
                    "catalog" => update => update is HelperCatalog,
                    "drives" => update => update is HelperDrives,
                    "version" => update => update is HelperVersion,
                    "moves" => update => update is HelperMoves,
                    "check-image" => update => update is HelperSignature,
                    "systems" => update => update is HelperSystems,
                    "listings" => update => update is HelperListings,
                    // With --out it downloads the installer and ends with done.
                    "system" when !arguments.Contains("--out") => update => update is HelperSystem,
                    _ => update => update is HelperDone,
                };
                void Receive(HelperEvent received)
                {
                    if (isResult(received)) result = received;
                    else if (received is HelperError failed) error = failed;
                    onEvent(received);
                }
                using var registration = cancellationToken.Register(() =>
                {
                    cancelRequested = true;
                    try { File.WriteAllText(cancelPath, "cancel"); }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                    _ = KillAfterGraceAsync(process);
                });
                await TailAsync(eventsPath, process.Exited, Receive);
                int exitCode = await process.Exited;
                return Classify(exitCode, result, error, Volatile.Read(ref cancelRequested), Volatile.Read(ref lastStandardError));
            }
        }
        finally
        {
            TryDelete(eventsPath);
            TryDelete(cancelPath);
        }
    }

    private static HelperOutcome Classify(int exitCode, HelperEvent? result, HelperError? error, bool cancelRequested, string lastStandardError)
    {
        if (exitCode == ExitOk && result is not null) return new(HelperOutcomeKind.Succeeded, exitCode, result, "", "");
        if (exitCode == ExitCancelled || error?.Kind == "cancelled" || (cancelRequested && exitCode != ExitOk))
            return new(HelperOutcomeKind.Cancelled, exitCode, null, "cancelled", "Cancelled.");
        if (error is not null)
            return new(HelperOutcomeKind.Failed, exitCode, null, error.Kind, error.Message.Length != 0 ? error.Message : $"The media helper failed ({error.Kind}).");
        string detail = lastStandardError.Length == 0 ? "" : $" Last message: {lastStandardError}";
        return exitCode == ExitOk
            ? new(HelperOutcomeKind.Failed, exitCode, null, "engine", "The media helper finished without reporting a result." + detail)
            : new(HelperOutcomeKind.Failed, exitCode, null, "engine", $"The media helper stopped with exit code {exitCode}." + detail);
    }

    // Reads the events file while the helper runs, then once more after it
    // exited, so every byte it wrote is seen. A partial last line waits for
    // its newline; the line left at exit is read as the final one.
    private async Task TailAsync(string eventsPath, Task<int> exited, Action<HelperEvent> receive)
    {
        using var stream = new FileStream(eventsPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        var decoder = new UTF8Encoding(false).GetDecoder();
        var pending = new StringBuilder();
        var bytes = new byte[64 * 1024];
        var characters = new char[Encoding.UTF8.GetMaxCharCount(bytes.Length)];
        while (true)
        {
            bool finished = exited.IsCompleted;
            int read;
            while ((read = await stream.ReadAsync(bytes)) > 0)
            {
                int count = decoder.GetChars(bytes, 0, read, characters, 0);
                pending.Append(characters, 0, count);
                Deliver(pending, receive);
            }
            if (finished) break;
            await Task.WhenAny(exited, Task.Delay(pollInterval));
        }
        string last = pending.ToString();
        if (HelperEventParser.Parse(last) is { } final) receive(final);
    }

    private static void Deliver(StringBuilder pending, Action<HelperEvent> receive)
    {
        string text = pending.ToString();
        int end = text.LastIndexOf('\n');
        if (end < 0) return;
        foreach (string line in text[..end].Split('\n'))
            if (HelperEventParser.Parse(line.TrimEnd('\r')) is { } received) receive(received);
        pending.Remove(0, end + 1);
    }

    private async Task KillAfterGraceAsync(IHelperProcess process)
    {
        if (await Task.WhenAny(process.Exited, Task.Delay(cancelGrace)) != process.Exited) process.Kill();
    }

    private static void TryDelete(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}
