using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

public enum InstallStepState { Pending, Active, Done, Error }
public sealed record InstallStepView(string Id, string Label, InstallStepState State);

// The progress view applies install:progress events the way the legacy
// frontend does (the removed Wails frontend, #346): the newest step is current, and
// every catalogue step before a newly started one is complete. Labels come
// from the engine's step catalogue; matching uses step IDs only.
public sealed class InstallProgress
{
    public const string BitLockerStep = "Saving your BitLocker recovery key";
    public const string ArmStep = "Making Linux bootable on your machine";
    private readonly IReadOnlyList<StepDefinition> steps;
    private readonly HashSet<string> completed = new(StringComparer.Ordinal);
    private readonly List<string> hardwareWarnings = new();
    public IReadOnlyList<string> HardwareWarnings => hardwareWarnings;
    public string Step { get; private set; } = "";
    public string Message { get; private set; } = "";
    public double Percent { get; private set; }
    public string? Error { get; private set; }
    private readonly List<string> warnings = [];
    public IReadOnlyList<string> Warnings => warnings;
    private readonly List<string> hostChanges = [];
    // What the engine reported as changed outside the installation folder.
    public IReadOnlyList<string> HostChanges => hostChanges;
    public bool Done { get; private set; }
    // The last catalogue step that started: a failure names it, because the
    // failure event itself carries no catalogue step.
    private string lastStep = "";

    public InstallProgress(IEnumerable<StepDefinition> catalogue)
    {
        var installer = (catalogue ?? throw new ArgumentNullException(nameof(catalogue))).Where(step => step.Owner == "installer").ToArray();
        if (installer.Length == 0 || installer.Any(step => string.IsNullOrEmpty(step.Id) || string.IsNullOrEmpty(step.Label)) ||
            installer.Select(step => step.Id).Distinct(StringComparer.Ordinal).Count() != installer.Length)
            throw new InvalidDataException("Installer step catalogue is invalid");
        steps = installer;
    }

    public void Apply(ProgressEvent update)
    {
        ArgumentNullException.ThrowIfNull(update);
        if (Done) return;
        Step = !string.IsNullOrEmpty(update.PhaseId) ? update.PhaseId : update.Step;
        Message = update.Message;
        if (update.Message.StartsWith("Hardware compatibility WARNING", StringComparison.Ordinal) && !hardwareWarnings.Contains(update.Message))
            hardwareWarnings.Add(update.Message);
        // A failure event carries no percent of its own (it is 0): the bar
        // stays where the install stopped.
        if (!string.IsNullOrEmpty(update.Error)) Error = update.Error;
        else if (double.IsFinite(update.Percent)) Percent = Math.Clamp(update.Percent, 0, 100);
        if (update.Warnings is not null)
            foreach (string warning in update.Warnings)
                if (warning.Length != 0 && !warnings.Contains(warning, StringComparer.Ordinal)) warnings.Add(warning);
        if (update.HostChanges is not null)
            foreach (string change in update.HostChanges)
                if (change.Length != 0 && !hostChanges.Contains(change, StringComparer.Ordinal)) hostChanges.Add(change);
        if (update.Done) { Done = true; return; }
        int index = IndexOf(Step);
        if (index >= 0) lastStep = Step;
        for (int earlier = 0; earlier < index; earlier++) completed.Add(steps[earlier].Id);
    }

    private int IndexOf(string id)
    {
        for (int index = 0; index < steps.Count; index++) if (steps[index].Id == id) return index;
        return -1;
    }

    public string StepLabel => steps.FirstOrDefault(step => step.Id == Step)?.Label ?? (Step.Length != 0 ? Step : "Starting…");

    // The label of the step that a stopped install was in, or "" before the first.
    public string LastStepLabel => steps.FirstOrDefault(step => step.Id == lastStep)?.Label ?? "";

    // From the step that arms the one-time startup entry, "nothing changed"
    // is no longer true. The legacy screen says what is true at each point.
    public bool PastArm => completed.Contains(ArmStep) || (Step == ArmStep && Error is null);

    public IReadOnlyList<InstallStepView> Steps => steps.Select(step =>
    {
        bool active = Step == step.Id || (Error is not null && lastStep == step.Id);
        var state = completed.Contains(step.Id) ? InstallStepState.Done
            : active && Error is null ? InstallStepState.Active
            : active ? InstallStepState.Error : InstallStepState.Pending;
        return new InstallStepView(step.Id, step.Label, state);
    }).ToArray();
}

// The legacy progress and done screens' own words
// (the removed Wails screens, #346), HTML removed.
// InstallProgressTextTests compares every line with those files.
public static class InstallProgressText
{
    public static string Title(Branding brand, ConfigurationImage? image = null) => $"Installing {BrandIdentity.SystemName(brand, image)}";
    public static string Subtitle(ConfigurationImage? image) => image is null ? ""
        : string.Join(" — ", new[] { MigrateFlow.ImageTitle(image), MigrateFlow.ImageSubtitle(image) }.Where(part => part.Length != 0));
    public const string Cancel = "Cancel";

    // Marks an error and the step that failed. It is text, not a colour, so
    // it also shows in high contrast.
    public const string FailedMark = "✖ ";

    // The title and the step line of an install that stopped.
    public static string FailedTitle(Branding brand, ConfigurationImage? image = null) => $"{BrandIdentity.SystemName(brand, image)} was not installed";
    public static string FailedStep(InstallProgress progress) => progress.LastStepLabel.Length == 0
        ? "The installation stopped" : $"The installation stopped at this step: {progress.LastStepLabel}";

    // The title, the step line and the message of the progress page. After a
    // cancel that did not finish, the install may still run: nothing here
    // says that it stopped.
    public static (string Title, string Step, string Message) Head(InstallGate gate, Branding brand, ConfigurationImage? image = null)
    {
        var progress = gate.Progress ?? throw new ArgumentException("No install to show", nameof(gate));
        // The notes show the error of a failed install.
        if (gate.CanLeaveFailure) return (FailedTitle(brand, image), FailedStep(progress), "");
        if (gate.CancelUnfinished) return ("The cancellation did not finish", progress.StepLabel, "The installation may still be running. Keep this window open, or cancel again.");
        return (Title(brand, image), progress.StepLabel, progress.Message);
    }

    public static string BitLockerKeyCopy(string storageDrive, Branding brand) =>
        $"A copy of your recovery key is stored at {(storageDrive.Length != 0 ? storageDrive : "C")}:\\wootc\\install, readable only by administrators, until Linux first starts. Linux then moves it into its own disk and seals it to this PC, so it can reach your files on every boot. Deleting your Linux data when you uninstall {brand.ProductName} erases it.";

    public static string ErrorLine(string error) => FailedMark + error;

    // One line of the step list.
    public static string StepLine(InstallStepView step) => step.State == InstallStepState.Error ? FailedMark + step.Label : step.Label;

    public const string NothingOutsideChanged = "Your files and Windows are unharmed — nothing outside the installation folder was changed. You can safely close this and try again.";

    // Said only after changes that leave the files and the startup alone.
    public const string FilesUnharmed = "Your files are unharmed and Windows stays your default system.";

    // The engine's ids for a change outside the installation folder
    // (HostChange* in app/install_contract.go).
    public const string DiskChange = "disk";
    public const string PowerChange = "power";
    public const string StartupFilesChange = "startup-files";
    public const string StartupEntryChange = "startup-entry";
    public const string AppsEntryChange = "apps-entry";

    public static string ChangeLabel(string change) => change switch
    {
        DiskChange => "the space on drive C:",
        PowerChange => "hibernation and Fast Startup",
        StartupFilesChange => "the startup files on the EFI system partition",
        StartupEntryChange => "the one-time startup entry and the tasks that guard it",
        AppsEntryChange => "the entry in the Windows list of apps",
        _ => "other Windows settings",
    };

    // What is true after a failure. Only the engine's own reports decide
    // what is said to have changed (#614). A disk or startup change can be
    // partial and is not observed again, so only the changes known to leave
    // the files and the startup alone keep the claim that they are unharmed.
    public static string ErrorCalm(IReadOnlyList<string> hostChanges)
    {
        if (hostChanges.Count == 0) return NothingOutsideChanged;
        bool disk = hostChanges.Contains(DiskChange, StringComparer.Ordinal);
        bool harmless = hostChanges.All(change => change is PowerChange or AppsEntryChange);
        var lines = new List<string>();
        if (harmless) lines.Add(FilesUnharmed);
        lines.Add($"The app changed, or started to change, this outside the installation folder: {string.Join("; ", hostChanges.Select(ChangeLabel).Distinct())}.");
        if (disk) lines.Add("Drive C: may be partly resized, and BitLocker on it may be paused until the next restart.");
        if (hostChanges.Contains(StartupEntryChange, StringComparer.Ordinal))
            lines.Add("After a failure the app removes the startup entry again. If that does not work, it tries again the next time Windows starts.");
        // The engine refuses a second change to the space on C: until the first
        // is given back, and a new install over old startup files is unproven.
        lines.Add(harmless ? "You can safely close this and try again."
            : disk ? "Before you try again, remove this installation. If the app offers to give the space back to Windows, accept it."
            : "Before you try again, remove this installation.");
        return string.Join(" ", lines);
    }

    public static string Calm(bool pastArm, Branding brand) => pastArm
        ? $"Your files and Windows stay untouched. {brand.ProductName} has added a one-time startup entry for the setup boot — everything else lives in one folder, Windows stays your default, and you can undo this at any time."
        : "Your files and Windows stay untouched. Everything here goes into one folder — until Linux is proven working, nothing permanent changes, and you can undo this at any time.";

    // What the progress view shows for the current event stream.
    // keyStaged is false when the engine's grant says the install stages no
    // recovery key (a standard-account install, NativeInstallGrant.WindowsDriveClosed).
    // failure is the gate's reason when it is Failed without an error event (a
    // cancel that did not finish): then only the reason is known to be true.
    public static IReadOnlyList<string> Notes(InstallProgress progress, string storageDrive, Branding brand, bool keyStaged = true, string? failure = null)
    {
        var lines = new List<string>();
        if (progress.Error is { } error) { lines.Add(ErrorLine(error)); lines.Add(ErrorCalm(progress.HostChanges)); }
        else if (failure is not null) lines.Add(ErrorLine(failure));
        foreach (string warning in progress.Warnings) lines.Add("Hardware compatibility warning: " + warning);
        if (progress.Step == InstallProgress.BitLockerStep && keyStaged) lines.Add(BitLockerKeyCopy(storageDrive, brand));
        lines.AddRange(progress.HardwareWarnings);
        // The note of a running install is not true for one that stopped.
        if (progress.Error is null && failure is null) lines.Add(Calm(progress.PastArm, brand));
        return lines;
    }

    public static string DoneTitle(Branding brand, ConfigurationImage? image = null) => $"{BrandIdentity.SystemName(brand, image)} setup is ready";

    public static string DoneBody(ConfigurationImage? image, Branding brand) =>
        $"Preparation for {(image is null || MigrateFlow.ImageTitle(image).Length == 0 ? brand.Name : MigrateFlow.ImageTitle(image))} is complete. " +
        "Choose Restart now to begin the Linux installation. Keep your PC plugged in. " +
        "Installation time depends on your computer and any downloads it needs.";

    public const string DoneSafety =
        "Linux has not finished installing yet. If startup fails, you may need to select Windows Boot Manager from your PC's boot menu or use Windows recovery. " +
        "If BitLocker is enabled, keep its recovery key available before rebooting.";

    // An image that queues MOK enrollment gets the illustrated guide
    // (MokGuide) on the done screen, with its password; no sentence here.

    public const string SaveWork = "Save any open work first — the restart closes other apps without asking.";
    public const string RebootLater = "Restart later";
    public const string RebootNow = "Restart now";

    // The done screen's message when the restart request fails.
    public const string RebootFailedTitle = "Windows did not restart";
    public static string RebootFailed(string error) =>
        (error.Trim() + "\nTry again, or save your work and restart Windows from the Start menu. The setup continues after the restart.").TrimStart();
}
