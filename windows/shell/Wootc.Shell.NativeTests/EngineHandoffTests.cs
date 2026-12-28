using System.Diagnostics;
using Wootc.Shell.Core;
using Wootc.Shell.Native;
using Xunit;

namespace Wootc.Shell.NativeTests;

// #294, ADR 0006 decision 2: one elevated engine process serves the
// assessment and then one install session.
public sealed class EngineHandoffTests
{
    private const string Assessment = "0123456789abcdef0123456789abcdef";
    private const string Install = "fedcba9876543210fedcba9876543210";

    // A process that ends when its input closes, as the engine ends with its pipes.
    private static Process Owned() => Process.Start(new ProcessStartInfo(OperatingSystem.IsWindows() ? "cmd.exe" : "cat", OperatingSystem.IsWindows() ? "/c pause" : "")
        { UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true, CreateNoWindow = true })!;

    private static void End(Process engine)
    {
        try { if (!engine.HasExited) { engine.Kill(); engine.WaitForExit(5000); } }
        catch (InvalidOperationException) { } // Disposed by the last session after it exited.
    }

    // Opening the install pipe and closing it ends the waiting engine.
    private sealed class EndsEngine(Process engine) : MemoryStream
    {
        protected override void Dispose(bool disposing) { if (disposing) engine.StandardInput.Close(); base.Dispose(disposing); }
    }

    private static EngineHandoff Handoff(Process engine, List<string> opened) => new(engine, Assessment, (session, process, _) =>
    {
        Assert.Same(engine, process);
        opened.Add(session);
        return Task.FromResult<Stream>(new EndsEngine(engine));
    });

    // The value native_handoff.go's nativeInstallPipeSession gives (its test pins the same pair).
    [Fact]
    public void TheInstallPipeNameIsTheOneTheEngineDerives()
    {
        using var engine = Process.GetCurrentProcess();
        Assert.Equal("8ce2172e5d1509c8259044cbc839795b", Handoff(engine, []).PipeSession);
    }

    // #627: Offers does not take the account kind, so an administrator's
    // assessment offers the handoff as a standard account's does.
    [Fact]
    public void EveryAssessmentKeepsItsEngineForTheInstallAndNoInstallDoes()
    {
        Assert.True(EngineHandoff.Offers(new(Assessment)));
        Assert.False(EngineHandoff.Offers(new(Install, Install: true, FromAssessment: true)));
        Assert.False(EngineHandoff.Offers(new(Install, Install: true)));
    }

    [Fact]
    public void TheEngineIsTakenOnce()
    {
        var engine = Owned();
        try
        {
            var handoff = Handoff(engine, []);
            Assert.True(handoff.TryTake());
            Assert.True(handoff.InstallOpen);
            Assert.False(handoff.TryTake());
            // Nothing was sent: the engine still waits, so the next check may take it.
            handoff.Return();
            Assert.False(handoff.InstallOpen);
            Assert.True(handoff.TryTake());
        }
        finally { End(engine); }
    }

    [Fact]
    public void AnEngineThatEndedIsNotTaken()
    {
        var engine = Owned();
        engine.StandardInput.Close(); engine.Kill(); engine.WaitForExit(5000);
        Assert.False(Handoff(engine, []).TryTake());
        engine.Dispose();
    }

    // Without this the elevated engine would wait for the install for 15
    // minutes, and Disconnect would report a pending engine.
    [Fact]
    public async Task ClosingTheAssessmentEndsAnEngineNobodyTook()
    {
        var engine = Owned();
        var opened = new List<string>();
        try
        {
            var handoff = Handoff(engine, opened);
            var assessment = new NativeEngineSession(Stream.Null, engine, TimeSpan.FromSeconds(5), handoff: handoff);
            await assessment.DisposeAsync();
            Assert.Equal(new[] { handoff.PipeSession }, opened);
            Assert.False(handoff.TryTake());
            Assert.Throws<InvalidOperationException>(() => engine.HasExited); // Observed exiting, then released.
        }
        finally { End(engine); }
    }

    [Fact]
    public async Task ARetriedDisconnectEndsTheUnusedEngineAgain()
    {
        var engine = Owned();
        int opens = 0;
        try
        {
            var handoff = new EngineHandoff(engine, Assessment, (_, _, _) => ++opens == 1
                ? Task.FromException<Stream>(new IOException("busy")) : Task.FromResult<Stream>(new EndsEngine(engine)));
            var assessment = new NativeEngineSession(Stream.Null, engine, TimeSpan.FromSeconds(2), handoff: handoff);
            await Assert.ThrowsAsync<IOException>(async () => await assessment.DisposeAsync());
            await assessment.DisposeAsync();
            Assert.Equal(2, opens);
        }
        finally { End(engine); }
    }

    // Disconnect during an install session must not end or wait for the
    // engine that serves it; the install session observes the exit.
    [Fact]
    public async Task TheInstallSessionOwnsTheEngineAfterTheAssessmentCloses()
    {
        var engine = Owned();
        var opened = new List<string>();
        try
        {
            var handoff = Handoff(engine, opened);
            var assessment = new NativeEngineSession(Stream.Null, engine, TimeSpan.FromMilliseconds(100), handoff: handoff);
            Assert.True(handoff.TryTake());
            var install = new NativeEngineSession(Stream.Null, engine, TimeSpan.FromMilliseconds(100), installSession: Install, handoff: handoff);
            await assessment.DisposeAsync();
            Assert.Empty(opened);
            Assert.False(engine.HasExited);
            // Cleanup is reported only after the shared process exits.
            await Assert.ThrowsAsync<IOException>(async () => await install.DisposeAsync());
            engine.StandardInput.Close(); engine.Kill(); engine.WaitForExit(5000);
            await install.DisposeAsync();
            Assert.Throws<InvalidOperationException>(() => engine.HasExited);
        }
        finally { End(engine); }
    }

    // The usual order: the install session ends first and the process with it.
    // The assessment then reports a disconnected engine, not a disposed handle.
    [Fact]
    public async Task TheAssessmentOutlivesTheInstallSessionWithoutADisposedProcess()
    {
        var engine = Owned();
        try
        {
            var handoff = Handoff(engine, []);
            var assessment = new NativeEngineSession(Stream.Null, engine, TimeSpan.FromSeconds(5), handoff: handoff);
            Assert.True(handoff.TryTake());
            var install = new NativeEngineSession(Stream.Null, engine, TimeSpan.FromSeconds(5), installSession: Install, handoff: handoff);
            engine.StandardInput.Close(); engine.Kill(); engine.WaitForExit(5000);
            await install.DisposeAsync();
            Assert.False(handoff.TryTake());
            await Assert.ThrowsAsync<EndOfStreamException>(() => assessment.ReadConfigurationAsync(CancellationToken.None));
            await assessment.DisposeAsync();
            Assert.Throws<InvalidOperationException>(() => engine.HasExited);
        }
        finally { End(engine); }
    }
}
