namespace Wootc.Shell.Core;

// Opt-in counts of the steps that people reach (docs/funnel.md). No UI.
//
// Off until the person says yes. A request names the step and nothing else,
// and a failure is ignored: counting never gets in the way. It matches the
// Linux app's funnel.py and the Mac app's Funnel.swift; change all three together.
public sealed class Funnel
{
    // The GoatCounter account that bootables.org counts into.
    public const string Endpoint = "https://bootables.goatcounter.com/count";
    // GoatCounter drops a User-Agent without a space and a slash.
    public const string UserAgent = "Escape Hatch/app";
    private const int MaxChoiceBytes = 16;
    public static readonly TimeSpan Timeout = TimeSpan.FromSeconds(5);
    // The app_ prefix keeps these apart from the counts of the website.
    public static readonly IReadOnlyList<string> Events =
    [
        "app_open",
        "app_image_chosen",
        "app_download_started",
        "app_download_finished",
        "app_preflight_pass",
        "app_preflight_fail",
        "app_keep_chosen",
        "app_move_finished",
        "app_move_failed",
    ];

    // The file of the person's choice: only "yes" or "no".
    public static string DefaultPath() => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Escape Hatch", "funnel");

    private readonly string? path;
    private readonly HttpClient? client;
    private readonly object sync = new();
    private readonly HashSet<string> sent = [];
    private readonly List<Task> requests = [];
    private bool on;
    private bool staleConsent;
    private bool answered;
    private bool unsaved;

    // path: where the choice is stored. handler: how a request leaves; null
    // for a funnel that never sends and never asks. A funnel that cannot send
    // is never on.
    public Funnel(string? path, HttpMessageHandler? handler)
    {
        if (path is null || handler is null) return;
        this.path = path;
        client = new HttpClient(handler, disposeHandler: true) { Timeout = Timeout };
        // Anything but a stored "yes" is off, also an unreadable value.
        try
        {
            // A file of any other size is not a choice this app wrote.
            on = new FileInfo(path).Length <= MaxChoiceBytes
                && File.ReadAllText(path, System.Text.Encoding.ASCII).Trim() == "yes";
        }
        catch (Exception) { on = false; }
    }

    // A funnel that never sends and never asks.
    public static Funnel Unavailable => new(null, null);

    // The real one, for the app.
    public static Funnel Live(string? path = null) =>
        new(path ?? DefaultPath(), new HttpClientHandler { UseCookies = false, AllowAutoRedirect = false });

    // The screen gallery: the switch shows, and no request can leave.
    public static Funnel Silent(string path) => new(path, new NoTransport());

    public bool Available => client is not null;

    public bool Enabled { get { lock (sync) return on; } }

    // No choice is stored yet and none was given in this run, also when it
    // could not be stored: the question is not asked again then.
    public bool ShouldAsk { get { lock (sync) return Available && !answered && !File.Exists(path!) && !Directory.Exists(path!); } }

    // The last answer could not be stored, so the next start asks again or
    // reads an older choice. Counting still follows the answer in this run.
    public bool Unsaved { get { lock (sync) return unsaved; } }

    // The last answer was not stored and no choice file or folder exists, so
    // the next start asks again (the test of ShouldAsk). Otherwise an old file
    // is read then, and anything but "yes" is off.
    public bool AsksAgain { get { lock (sync) return unsaved && !File.Exists(path!) && !Directory.Exists(path!); } }

    // For tests: runs after a request is built and before it may start.
    internal Func<Task>? BeforeRequest;

    // An opt-out that could not be stored: the file may still say "yes" and
    // counting would resume at the next start. The view must tell the person.
    public bool StaleConsent { get { lock (sync) return staleConsent; } }

    // Returns whether the choice is stored. Counting follows the choice at once
    // either way.
    public bool SetEnabled(bool enabled)
    {
        if (!Available) return false;
        lock (sync) { on = enabled; answered = true; staleConsent = false; unsaved = false; }
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path!)!);
            File.WriteAllText(path!, enabled ? "yes\n" : "no\n", System.Text.Encoding.ASCII);
            return true;
        }
        catch (Exception)
        {
            if (!enabled)
            {
                // An old "yes" must not stay.
                // A deleted file is no stored "no" either: the next start asks again.
                try { File.Delete(path!); }
                catch (Exception)
                {
                    lock (sync) staleConsent = File.Exists(path!);
                }
            }
            lock (sync) unsaved = true;
            return false;
        }
    }

    // The start of the app counts only when the person had already said yes.
    // Saying yes later is not a launch: that step is not sent then.
    public void Launch() => Send("app_open");

    // Each step once per run, and only while on. A step that was reached
    // before the person said yes is not sent later: it is not remembered.
    public void Send(string name)
    {
        if (client is null || !Events.Contains(name)) return;
        lock (sync)
        {
            if (!on || !sent.Add(name)) return;
            requests.Add(Task.Run(() => RequestAsync(name)));
        }
    }

    private async Task RequestAsync(string name)
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, $"{Endpoint}?p=funnel/{name}&e=true");
            request.Headers.UserAgent.Clear();
            request.Headers.TryAddWithoutValidation("User-Agent", UserAgent);
            if (BeforeRequest is { } gate) await gate().ConfigureAwait(false);
            Task<HttpResponseMessage> sending;
            // The check and the start of the request are one step under the
            // lock, so that no request starts after SetEnabled(false) returned.
            lock (sync)
            {
                if (!on) return;
                sending = client!.SendAsync(request, HttpCompletionOption.ResponseHeadersRead);
            }
            using var response = await sending.ConfigureAwait(false);
        }
        catch (Exception) { /* no queue and no retry */ }
    }

    // For tests: until the requests so far have ended.
    public Task WaitAsync()
    {
        Task[] pending;
        lock (sync) pending = [.. requests];
        return Task.WhenAll(pending);
    }

    private sealed class NoTransport : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken) =>
            Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.NoContent));
    }
}

// Plain-language words of the consent, as in the Linux and Mac apps.
public static class FunnelText
{
    public const string Heading = "Share Which Steps You Reach?";
    public const string Body = "This helps to find where people get stuck. Only the names of steps are counted, such as “download started”, by the counting service GoatCounter. No files and no names are sent, but the service sees the IP address of the request, as any website does. You can turn this off at any time on the start page.";
    public const string No = "Don’t Share";
    public const string Yes = "Share";
    public const string Switch = "Share step counts";
    public const string NotSaved = "Your choice to stop sharing could not be saved. Nothing is sent now, but sharing may start again the next time this app opens. Delete the file “%LocalAppData%\\Escape Hatch\\funnel” to keep it off.";
    public const string YesNotSaved = "Your choice to share could not be saved. Steps are counted until this app closes, and you will be asked again the next time it opens.";
    public const string YesNotSavedOff = "Your choice to share could not be saved. Steps are counted until this app closes, and sharing is off again the next time it opens.";
    public const string NotSavedAsked = "Your choice to stop sharing could not be saved. Nothing is sent now, and you will be asked again the next time this app opens.";
    public const string SwitchSubtitle = "Only the names of the steps you reach. No files or names. The counting service sees your IP address.";
}

// What the start page does with each answer, apart from the WinUI controls.
// Saying yes never sends a step: "app_open" is for the next start.
public static class FunnelAnswers
{
    public static bool Answer(Funnel funnel, bool share) => funnel.SetEnabled(share);

    // Closing the question, or leaving the start page unanswered, is a no.
    public static bool Dismiss(Funnel funnel) => funnel.ShouldAsk && Answer(funnel, false);

    public static bool Toggle(Funnel funnel, bool isOn) => isOn == funnel.Enabled || Answer(funnel, isOn);
}

// Counts the steps that the writer and the install gate reach. Only a change
// counts, so a step reached before the person said yes is not sent later.
public static class FunnelWatch
{
    public static void Writer(Funnel funnel, MediaWriter.MediaWriterFlow flow)
    {
        var sync = new object();
        var before = flow.Screen;
        bool downloading = false;
        flow.Changed += () =>
        {
            lock (sync)
            {
                var screen = flow.Screen;
                if (screen == MediaWriter.WriterScreen.Confirm && before != MediaWriter.WriterScreen.Confirm) funnel.Send("app_image_chosen");
                before = screen;
                if (downloading)
                {
                    // The download ended well when the write goes on. A failed
                    // or cancelled one is not counted.
                    bool working = screen == MediaWriter.WriterScreen.Working;
                    bool after = working && (flow.Stage == MediaWriter.WriterStage.Writing || (flow.Phase.Length != 0 && flow.Phase != "download"));
                    if (after || screen == MediaWriter.WriterScreen.Done) funnel.Send("app_download_finished");
                    if (!working || after) downloading = false;
                }
                else if (screen == MediaWriter.WriterScreen.Working && flow.Phase == "download")
                {
                    downloading = true;
                    funnel.Send("app_download_started");
                }
            }
        };
    }

    public static void Gate(Funnel funnel, InstallGate gate)
    {
        var sync = new object();
        var before = gate.State;
        bool keeping = false, kept = false, moving = false;
        gate.Changed += () =>
        {
            lock (sync)
            {
                var state = gate.State;
                if (state == InstallGateState.Granted) { keeping = gate.Grant is { SwitchKeep: true, ReplaceWindows: not true }; kept = false; moving = false; }
                if (before == InstallGateState.Preparing && state != before)
                {
                    if (state == InstallGateState.Granted) funnel.Send("app_preflight_pass");
                    else if (state is InstallGateState.Refused or InstallGateState.Failed) funnel.Send("app_preflight_fail");
                }
                // The end can arrive while confirming, before any Started is
                // seen, and a confirmation that failed outright also ends a move.
                if (state is InstallGateState.Confirming or InstallGateState.Started or InstallGateState.Cancelling
                    || (before == InstallGateState.Granted && state is InstallGateState.Finished or InstallGateState.Failed)) moving = true;
                // A confirmation that failed outright is still a keep that was chosen.
                if (!kept && (state is InstallGateState.Started or InstallGateState.Finished
                    || (state == InstallGateState.Failed && moving)))
                {
                    kept = true;
                    if (keeping) funnel.Send("app_keep_chosen");
                }
                if (moving && state != before)
                {
                    if (state == InstallGateState.Finished) funnel.Send("app_move_finished");
                    else if (state == InstallGateState.Failed) funnel.Send("app_move_failed");
                }
                if (state is InstallGateState.Finished or InstallGateState.Failed or InstallGateState.Cancelled) moving = false;
                before = state;
            }
        };
    }
}
