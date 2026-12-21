using System.ComponentModel;
using System.Diagnostics;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.Win32.SafeHandles;
using Wootc.Shell.Core;

namespace Wootc.Shell.Native;

public sealed class NativeEngineConnector : IBrandedEngineConnector
{
    private readonly string directory;
    private readonly Action<NativeDiagnosticObservation>? observe;
    private long observationGeneration;
    // The elevated engine of the last assessment connection. It listens for one
    // install connection, so that connection needs no second permission prompt.
    private readonly NativeRetainedEngineSlot retained = new();
    private static bool Alive(Process process) { try { return !process.HasExited; } catch (InvalidOperationException) { return false; } }
    public NativeEngineConnector(string directory, Action<NativeDiagnosticObservation>? observe = null) { this.directory = directory; this.observe = observe; }
    // The brand of the protected package the last session authenticated.
    public string? AuthenticatedBrandId { get; private set; }
    // The brand of the protected package beside the app, before any session.
    // Null when the package does not verify; the engine session authenticates it again.
    public Task<string?> ReadPackageBrandIdAsync() => Task.Run<string?>(() =>
    {
        try { return ProtectedPackage.Read(directory).Manifest.BrandId; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException) { return null; }
    });
    internal static string DescribeFailure(Exception? error)
    {
        string kind = error switch { null => "none", OperationCanceledException => "deadline", Win32Exception => "win32", UnauthorizedAccessException => "access", InvalidDataException => "protocol", IOException => "io", _ => "unexpected" };
        return $"Failure:{kind}; HResult:{error?.HResult ?? 0}; NativeCode:{(error as Win32Exception)?.NativeErrorCode ?? 0}";
    }
    internal Action<string, Exception?, Process?> BeginObservation()
    {
        long generation = Interlocked.Increment(ref observationGeneration);
        var diagnostic = new NativeDiagnosticState();
        bool IsCurrent() => Interlocked.Read(ref observationGeneration) == generation;
        return (stage, error, engine) =>
        {
            string projection = diagnostic.Project(stage, error, engine);
            if (IsCurrent()) observe?.Invoke(new NativeDiagnosticObservation(projection, IsCurrent));
        };
    }

    public async Task<ConnectionAttempt> ConnectAsync(ConnectRequest request, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        var scopedObserve = BeginObservation();
        void Observe(string stage, Exception? error = null, Process? engine = null) => scopedObserve(stage, error, engine);
        if (!ProtectedPackage.LowerHex(request.SessionId, 32)) return new(ConnectionOutcome.Incompatible, Reason: "Invalid native session identity");
        Observe("package");
        // Reading the package hashes every file of the self-contained bundle
        // and inspects each ACL. That runs off the caller's thread: the
        // window calls this on its UI thread, once at startup and again for
        // each plan check, and must keep drawing and reporting meanwhile.
        var package = await Task.Run(() => ProtectedPackage.Read(directory), cancellationToken);
        using var sourceProcess = Process.GetCurrentProcess();
        var source = WindowsPeer.Observe(sourceProcess);
        // A standard account's runas becomes Windows' credential prompt, and
        // the engine then runs as the administrator who typed it.
        var account = WindowsAccountProbe.Current();
        if (!string.Equals(Path.GetFullPath(source.ImagePath), Path.Combine(package.Directory, "Wootc.Shell.exe"), StringComparison.OrdinalIgnoreCase))
            return new(ConnectionOutcome.Incompatible, Reason: "The shell is outside this protected preview package");
        // An install connection reuses the retained engine when it is still
        // the same protected engine and alive; otherwise it launches its own
        // (a second permission prompt). A retained engine serves one install.
        NativeRetainedEngine? reuse = null;
        NativeRetainedEngine? retired = null;
        if (request.Install)
            reuse = TakeReusableForInstall(retained, package.EnginePath, out retired);
        else
            retired = retained.Take();
        if (retired is not null) await RetireAsync(retired);
        Process? engine;
        string pipeSession = request.SessionId;
        if (reuse is not null)
        {
            // The engine listens on the install pipe while the assessment
            // connection stays open: reads and the drive channel keep working.
            engine = reuse.Engine;
            pipeSession = RunasLaunch.InstallPipeSession(reuse.AssessmentSession);
            Observe("launch", engine: engine);
        }
        else
        {
            var start = RunasLaunch.Create(package.EnginePath, request.SessionId, sourceProcess.Id, request.Install, thenInstall: !request.Install);
            // Do not abandon a pending interactive consent request. Any returned
            // process remains our responsibility through disconnect completion.
            Observe("launch");
            var launched = await RunasLaunch.StartAsync(start, Process.Start);
            if (launched.PolicyBlocked) return new(ConnectionOutcome.PermissionDeclined, Reason: "Windows policy on this computer does not let this account request administrator permission. Ask an administrator, then retry.");
            if (launched.Declined) return new(ConnectionOutcome.PermissionDeclined, Reason: WindowsAccountText.Declined(account));
            engine = launched.Process;
            if (engine is null) return new(ConnectionOutcome.Unavailable, Reason: "Windows did not return the launched engine process");
        }
        _ = engine.Handle;
        NamedPipeClientStream? pipe = null;
        string stage = "pipe-open";
        Observe(stage, engine: engine);
        try
        {
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            deadline.CancelAfter(TimeSpan.FromSeconds(15));
            string name = @"\\.\pipe\wootc-preview-" + pipeSession;
            while (pipe is null)
            {
                deadline.Token.ThrowIfCancellationRequested();
                if (engine.HasExited) throw new IOException("The engine refused this install context or package before connection");
                // GenericWrite includes FILE_CREATE_PIPE_INSTANCE. Request the
                // same narrow access mask as the engine's source-user ACE.
                var handle = CreateFile(name, 0x0012019b, 0, 0, 3, 0x40000000 | 0x00100000 | 0x00020000, 0);
                if (!handle.IsInvalid) pipe = new NamedPipeClientStream(PipeDirection.InOut, true, true, handle);
                else
                {
                    int error = Marshal.GetLastWin32Error(); handle.Dispose();
                    if (error is not (2 or 231)) throw new Win32Exception(error);
                    await Task.Delay(25, deadline.Token);
                }
            }
            stage = "peer";
            Observe(stage, engine: engine);
            WindowsPeer.VerifyPipeServer(pipe.SafePipeHandle, engine, source, package.EnginePath, account);
            stage = "hello-ready";
            Observe(stage, engine: engine);
            var hello = new NativeProtocol.Handshake { Kind = "hello", ProtocolVersion = 1, Session = request.SessionId, BuildId = package.Manifest.BuildId, BrandId = package.Manifest.BrandId };
            byte[] encoded = JsonSerializer.SerializeToUtf8Bytes(hello);
            await pipe.WriteAsync(encoded, deadline.Token); await pipe.WriteAsync(new byte[] { (byte)'\n' }, deadline.Token); await pipe.FlushAsync(deadline.Token);
            await NativeProtocol.ReadStartupAsync(pipe, hello, phase => { stage = phase; Observe(stage, engine: engine); }, deadline.Token);
            WindowsPeer.VerifyPipeServer(pipe.SafePipeHandle, engine, source, package.EnginePath, account);
            Observe("authenticated", engine: engine);
            AuthenticatedBrandId = package.Manifest.BrandId;
            var opened = new NativeEngineSession(pipe, engine, (phase, error) => Observe(phase, error, engine), package.Manifest.BrandId, request.Install ? request.SessionId : null, retainEngine: !request.Install);
            if (!request.Install)
            {
                var previous = retained.Replace(new NativeRetainedEngine(engine, package.EnginePath, request.SessionId));
                if (previous is not null && !ReferenceEquals(previous.Engine, engine)) await RetireAsync(previous);
            }
            return new(ConnectionOutcome.Connected, opened);
        }
        catch (Exception error)
        {
            Observe(stage, error, engine);
            // There has been no StartInstall RPC. Close the private transport
            // and await this exact retained engine; never kill by name/PID scan.
            if (pipe is not null) await pipe.DisposeAsync();
            if (reuse is not null)
            {
                bool exitedBeforeConnectionCompleted = !Alive(reuse.Engine);
                await RetireAsync(reuse);
                if (exitedBeforeConnectionCompleted) return await ConnectAsync(request, cancellationToken);
                throw;
            }
            using var cleanup = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            try { await engine.WaitForExitAsync(cleanup.Token); }
            catch (OperationCanceledException) { Observe("cleanup-pending", error, engine); return new(ConnectionOutcome.Unavailable, new NativeEngineSession(Stream.Null, engine), "Engine disconnect is still pending"); }
            Observe("cleanup-exited", error, engine);
            engine.Dispose();
            throw;
        }
    }

    internal static NativeRetainedEngine? TakeReusableForInstall(NativeRetainedEngineSlot slot, string enginePath, out NativeRetainedEngine? retired)
    {
        var candidate = slot.Take();
        if (candidate is not null && Alive(candidate.Engine) &&
            string.Equals(candidate.EnginePath, enginePath, StringComparison.OrdinalIgnoreCase))
        {
            retired = null;
            return candidate;
        }
        retired = candidate;
        return null;
    }

    internal static async Task RetireAsync(NativeRetainedEngine retained)
    {
        try
        {
            if (Alive(retained.Engine))
            {
                try { retained.Engine.Kill(); }
                catch (InvalidOperationException) when (!Alive(retained.Engine)) { }
                if (Alive(retained.Engine))
                {
                    using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(5));
                    await retained.Engine.WaitForExitAsync(deadline.Token);
                }
            }
        }
        finally { retained.Engine.Dispose(); }
    }

    [DllImport("kernel32.dll", EntryPoint = "CreateFileW", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafePipeHandle CreateFile(string name, uint access, uint share, nint security, uint creation, uint flags, nint template);
}

internal sealed record NativeRetainedEngine(Process Engine, string EnginePath, string AssessmentSession);

internal sealed class NativeRetainedEngineSlot
{
    private readonly object gate = new();
    private NativeRetainedEngine? engine;

    public NativeRetainedEngine? Take()
    {
        lock (gate)
        {
            var value = engine;
            engine = null;
            return value;
        }
    }

    public NativeRetainedEngine? Replace(NativeRetainedEngine value)
    {
        lock (gate)
        {
            var previous = engine;
            engine = value;
            return previous;
        }
    }
}

// A queued UI delivery must recheck its connection scope when it executes.
public sealed record NativeDiagnosticObservation(string Projection, Func<bool> IsCurrent);
