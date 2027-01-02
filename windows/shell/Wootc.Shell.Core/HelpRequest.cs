using System.Text;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// The "Get Help" draft of a failed install: a title, a text to save and a link
// that opens the GitHub issue form with its fields filled in. No UI. It is the
// twin of linux/tunaos_media_writer/help_request.py.
//
// Issues are public, so the draft holds only the app's own sentences and names
// from the catalog. Nothing that a tool printed (InstallProgress.Error, the
// gate's reason, a log) and no path, user or computer name or image reference
// goes in.
public sealed record HelpDraft(string Title, string Text, string Url)
{
    // The saved draft: it is also read without this app.
    public string FileText => $"{Text}\r\n\r\n{HelpRequest.NoAccount}\r\n";
}

public static class HelpRequest
{
    public const string IssuesUrl = "https://github.com/tuna-os/escape-hatch/issues/new";
    // In .github/ISSUE_TEMPLATE/.
    public const string Template = "newcomer-help.yml";
    // Short enough to type.
    public const string FormUrl = IssuesUrl + "?template=" + Template;
    // The ids of the form's fields, in its order.
    public static readonly IReadOnlyList<string> FieldIds =
        ["stopped", "app-said", "old-starts", "expected", "computer", "old-system", "new-system", "diagnostics"];
    // Browsers and GitHub refuse much longer links.
    public const int UrlLimit = 6000;

    public const string Button = "Get Help";
    public const string DialogTitle = "Get help with this installation";
    public const string OpenButton = "Open on GitHub";
    public const string SaveButton = "Save Draft";
    public const string CloseButton = "Close";
    public const string FillIn = "(fill this in)";
    public const string OldSystem = "Windows";

    // What the app cannot say after a failure that did not report what it changed.
    public const string SafetyUnknown = "The app does not know whether Windows was changed. Restart the computer and say here whether Windows starts.";

    public const string GoBackFirst = "If your computer does not start, or you are at risk of losing files, go back to Windows first. Ask for help after that.";
    public const string NoAccountSteps =
        "Without a GitHub account: choose Open on GitHub, then Sign up, and follow the steps on github.com. " +
        "You only need an email address. Then choose Open on GitHub again, read the text, and choose Submit new issue.";
    public const string SendLater =
        "To send it later or from a phone: choose Save Draft, copy the file to the phone or another computer, and paste its text into an issue at " +
        FormUrl + ".";
    // Only after the app names a folder on its page.
    public const string NoReport =
        "The app makes no report for you to send. If it shows a line that says where the installation details were saved, you can attach those files after you read them.";

    // Said under the saved draft: the file is also read without this app.
    public const string NoAccount = SendLater + "\r\n\r\nThis issue is public. Before you post text or a photo, remove passwords, recovery keys, names of people and of the computer, and serial numbers.";

    public static readonly IReadOnlyDictionary<string, string> Headings = new Dictionary<string, string>
    {
        ["stopped"] = "Where it stopped",
        ["app-said"] = "What the app said",
        ["old-starts"] = "Does the old system still start?",
        ["expected"] = "What you expected",
        ["computer"] = "Computer maker and model",
        ["old-system"] = "Old system",
        ["new-system"] = "New system",
        ["diagnostics"] = "Diagnostics (optional)",
    };

    // What the person does without a GitHub account, and later: shown in the dialog.
    public static IReadOnlyList<string> Guidance => [GoBackFirst, NoAccountSteps, SendLater, NoReport];

    // The old system's state in the app's words. Only an engine report of the
    // failure says what changed; without one it is not known.
    public static string Safety(InstallProgress progress) =>
        progress.Error is null ? SafetyUnknown : InstallProgressText.ErrorCalm(progress.HostChanges);

    public static HelpDraft Build(InstallProgress progress, Branding brand, ConfigurationImage? image = null)
    {
        ArgumentNullException.ThrowIfNull(progress);
        ArgumentNullException.ThrowIfNull(brand);
        string title = InstallProgressText.FailedTitle(brand, image);
        string step = InstallProgressText.FailedStep(progress);
        var values = new Dictionary<string, string>
        {
            ["stopped"] = step,
            ["app-said"] = $"{title}\n\n{step}",
            ["old-starts"] = Safety(progress),
            ["old-system"] = OldSystem,
            ["new-system"] = BrandIdentity.SystemName(brand, image),
        };
        return Assemble(title, values);
    }

    // Manage, Recovery and Interrupted offer help when an installation stopped.
    public static bool OfferedOnMaintenance(StartupRoute route, StartupSnapshot? snapshot, MaintenanceGate? gate) => route switch
    {
        StartupRoute.Recovery or StartupRoute.Interrupted => snapshot is not null,
        StartupRoute.Manage => snapshot?.LastRun?.State == "failed" || gate?.State == MaintenanceGateState.Failed,
        _ => false,
    };

    // The draft of a stopped installation found at startup. Only the app's own
    // sentences go in: never the engine's error, verdict, log, gate reason,
    // boot check lines, a path or an image reference. The step is named only
    // when the catalog has a label for it.
    public static HelpDraft? BuildMaintenance(StartupRoute route, StartupSnapshot? snapshot, MaintenanceGate? gate, Branding brand, Func<string, string> stepLabel)
    {
        ArgumentNullException.ThrowIfNull(brand);
        ArgumentNullException.ThrowIfNull(stepLabel);
        if (!OfferedOnMaintenance(route, snapshot, gate)) return null;
        string title = MaintenanceText.RecoveryTitle(null, brand);
        string step = "The installation stopped";
        if (snapshot!.LastRun is { State: "failed" } failed)
        {
            string id = !string.IsNullOrEmpty(failed.PhaseId) ? failed.PhaseId : failed.Phase ?? "";
            string label = id.Length == 0 ? "" : stepLabel(id);
            if (label.Length != 0 && label != id) step += $" at this step: {label}";
        }
        string safety = route == StartupRoute.Recovery ? MaintenanceText.Safe : SafetyUnknown;
        if (gate?.Boot is { } boot) safety += " " + MaintenanceText.BootState(boot.BootState, brand);
        var values = new Dictionary<string, string>
        {
            ["stopped"] = step,
            ["app-said"] = $"{title}\n\n{step}",
            ["old-starts"] = safety,
            ["old-system"] = OldSystem,
            ["new-system"] = BrandIdentity.SystemName(brand, null),
        };
        return Assemble(title, values);
    }

    private static HelpDraft Assemble(string title, Dictionary<string, string> values)
    {
        // A catalog name has no fixed length: cut the values until the link fits.
        int limit = 1000;
        string url;
        while ((url = Link(title, values, limit)).Length >= UrlLimit && limit > 1) limit /= 2;
        values["diagnostics"] = NoReport;
        var text = new StringBuilder(title);
        foreach (string id in FieldIds)
            text.Append("\r\n\r\n").Append(Headings[id]).Append("\r\n").Append(values.GetValueOrDefault(id, FillIn));
        text.Append("\r\n\r\n").Append(FormUrl);
        return new HelpDraft(title, text.ToString(), url);
    }

    private static string Link(string title, Dictionary<string, string> values, int limit)
    {
        string Cut(string value) => value.Length <= limit ? value : value[..limit];
        var query = new List<string> { "template=" + Template, "title=" + Uri.EscapeDataString(Cut(title)) };
        query.AddRange(values.Select(pair => $"{pair.Key}={Uri.EscapeDataString(Cut(pair.Value))}"));
        return IssuesUrl + "?" + string.Join("&", query);
    }

    public static string FileName(DateOnly day) => $"install-help-draft-{day:yyyy-MM-dd}.txt";

    // The dialog's message after a browser or a save failure: plain words, no exception text.
    public const string BrowserFailed = "The browser did not open. Choose Save Draft, or copy the link from the text above, and open it on another device.";
    public const string SaveFailed = "The file was not saved. Try another folder, or copy the text above.";

    public static string Saved(string path) => $"Saved to {path}. Send it later, or from a phone.";
}
