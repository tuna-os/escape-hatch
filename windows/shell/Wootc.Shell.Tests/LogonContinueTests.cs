using System.Text.Json;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class LogonContinueTests
{
    private const string App = @"C:\Program Files\app\Wootc.Shell.exe";
    private static readonly DateTimeOffset WindowsStart = new(2026, 12, 24, 9, 0, 0, TimeSpan.Zero);

    private static LogonStatus Status(string verdict = "deployed", bool canContinue = true, int writtenAfterStart = 20, string shellPath = App) =>
        new(verdict, canContinue, WindowsStart.AddSeconds(writtenAfterStart), shellPath);

    private static LogonContinueStep Decide(LogonStatus? status, bool alreadyOpen = false, int waited = 0, string app = App) =>
        LogonContinue.Decide(status, WindowsStart, app, alreadyOpen, TimeSpan.FromSeconds(waited));

    [Fact]
    public void AFreshContinueForThisAppOpensTheWindow()
    {
        Assert.Equal(LogonContinueStep.Open, Decide(Status()));
        Assert.Equal(LogonContinueStep.Open, Decide(Status(writtenAfterStart: 0)));
        // The startup task may finish long after logon.
        Assert.Equal(LogonContinueStep.Open, Decide(Status(), waited: 179));
        // Windows paths do not depend on case.
        Assert.Equal(LogonContinueStep.Open, Decide(Status(shellPath: App.ToUpperInvariant())));
    }

    [Fact]
    public void AStaleOrMissingStatusIsWaitedForAndThenGivenUp()
    {
        foreach (var status in new[] { null, Status(writtenAfterStart: -1), Status() with { WrittenAt = null } })
        {
            Assert.Equal(LogonContinueStep.Wait, Decide(status));
            Assert.Equal(LogonContinueStep.Wait, Decide(status, waited: 179));
            Assert.Equal(LogonContinueStep.Exit, Decide(status, waited: 180));
        }
    }

    [Fact]
    public void EveryOtherFreshStatusExitsAtOnce()
    {
        Assert.Equal(LogonContinueStep.Exit, Decide(Status(canContinue: false)));
        foreach (string verdict in new[] { "healthy", "failed", "interrupted", "one-shot-never-booted", "" })
            Assert.Equal(LogonContinueStep.Exit, Decide(Status(verdict)));
        foreach (string path in new[] { "", @"C:\Program Files\old\Wootc.Shell.exe", @"C:\Users\Public\Wootc.Shell.exe", "Wootc.Shell.exe" })
            Assert.Equal(LogonContinueStep.Exit, Decide(Status(shellPath: path)));
        Assert.Equal(LogonContinueStep.Exit, Decide(Status(shellPath: ""), app: ""));
    }

    [Fact]
    public void AnOpenCopyOfTheAppIsNeverDoubled()
    {
        Assert.Equal(LogonContinueStep.Exit, Decide(Status(), alreadyOpen: true));
        Assert.Equal(LogonContinueStep.Exit, Decide(null, alreadyOpen: true));
    }

    [Fact]
    public void OnlyTheFixedArgumentAloneAsksForThisMode()
    {
        Assert.True(LogonContinue.Requested(["--logon-continue"]));
        Assert.False(LogonContinue.Requested([]));
        Assert.False(LogonContinue.Requested(["--LOGON-CONTINUE"]));
        Assert.False(LogonContinue.Requested(["--logon-continue", "--migrate=bluefin"]));
        // The window behaves as if the person had opened the app: no link.
        Assert.Null(LaunchLink.FromArguments([LogonContinue.Argument]));
    }

    [Fact]
    public void TheStatusTheEngineWritesIsRead()
    {
        // LogonStatus in app/standard_account.go: RFC 3339 with nanoseconds.
        const string json = """{"schemaVersion":1,"verdict":"deployed","canContinue":true,"writtenAt":"2026-12-24T09:00:20.123456789Z","shellPath":"C:\\Program Files\\app\\Wootc.Shell.exe","shellHash":"ab"}""";
        var paths = LogonStatusRoute.CandidatePaths([@"C:\", @"D:\"]).ToList();
        var status = LogonStatusRoute.ReadStatus(paths, path => path.StartsWith('D') ? json : throw new FileNotFoundException());
        Assert.NotNull(status);
        Assert.Equal(LogonContinueStep.Open, Decide(status));
        Assert.Equal(LogonContinueStep.Wait, Decide(LogonStatusRoute.ReadStatus(paths, _ => null)));
        // Two drives that both hold a status are ambiguous.
        Assert.Null(LogonStatusRoute.ReadStatus(paths, _ => json));
        // Without a usable date the status is never fresh.
        Assert.Equal(LogonContinueStep.Wait, Decide(LogonStatusRoute.ReadStatus(paths.Take(1), _ => json.Replace("2026-12-24T", "yesterday"))));
    }

    [Fact]
    public void TheOpenRecordHasTheFieldsTheHarnessCompares()
    {
        using var record = JsonDocument.Parse(LogonContinue.OpenRecord(App, 4242, WindowsStart));
        Assert.Equal(App, record.RootElement.GetProperty("path").GetString());
        Assert.Equal(4242, record.RootElement.GetProperty("processId").GetInt32());
        Assert.Equal("2026-12-24T09:00:00Z", record.RootElement.GetProperty("openedAt").GetString());
        Assert.Equal(3, record.RootElement.EnumerateObject().Count());
    }
}
