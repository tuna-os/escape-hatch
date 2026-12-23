using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using Wootc.Shell.Core;

namespace Wootc.Shell.Native;

// One elevated engine process that serves the assessment session and then, on
// a second pipe, at most one install session (--then-install; ADR 0006,
// decision 2). It shares the process only: the install session has its own
// pipe, its own identity checks, its own session id and its own consent.
// The process handle is released when the last session has closed.
internal sealed class EngineHandoff(Process engine, string assessment, Func<string, Process, CancellationToken, Task<Stream>> open)
{
    private enum State { Waiting, Taken, Ended }
    private readonly object gate = new();
    private State state = State.Waiting;
    private bool assessmentOpen = true, installOpen;

    public Process Engine => engine;
    // The engine derives the same name (nativeInstallPipeSession). The name
    // carries no authority: both sides authenticate the peer process.
    public string PipeSession { get; } = Convert.ToHexString(
        SHA256.HashData(Encoding.ASCII.GetBytes("wootc-install-connection:" + assessment)), 0, 16).ToLowerInvariant();
    public bool InstallOpen { get { lock (gate) return installOpen; } }

    // Every assessment offers its engine, for a standard account and for an
    // administrator: the check and the first install then need one prompt. An
    // install engine serves no second session.
    public static bool Offers(ConnectRequest request) => !request.Install;

    // True once, while the engine still runs and waits for the install session.
    public bool TryTake()
    {
        lock (gate)
        {
            if (state != State.Waiting || engine.HasExited) return false;
            state = State.Taken;
            return installOpen = true;
        }
    }

    // The install pipe never opened, so the engine has not used its one session.
    public void Return()
    {
        lock (gate) { state = assessmentOpen ? State.Waiting : State.Ended; installOpen = false; }
    }

    // The assessment closes and no install session was taken: the engine would
    // stay elevated until its idle limit. A connection that closes before its
    // hello uses up the one install session, so the engine exits now.
    public async Task EndUnusedAsync()
    {
        lock (gate)
        {
            if (state != State.Waiting) return;
            state = State.Ended;
        }
        using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(5));
        try { await using var pipe = await open(PipeSession, engine, deadline.Token); }
        catch
        {
            // The engine has exited, or the caller's exit wait reports it as
            // pending and a retried disconnect asks it to end again.
            lock (gate) { if (!engine.HasExited) state = State.Waiting; }
        }
    }

    public void Release(bool install)
    {
        lock (gate)
        {
            if (install) installOpen = false; else assessmentOpen = false;
            if (!installOpen && !assessmentOpen) engine.Dispose();
        }
    }
}
