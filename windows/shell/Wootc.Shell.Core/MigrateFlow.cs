using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// The pages of "Move This Computer to a New System". Each page is one step, in
// the order of the Linux and macOS apps: choose a system, apps, account and
// disk, review, progress, done. Mode comes first and also leads to the USB
// writer. Status covers the automatic startup read. Manage covers an
// installation that the engine found at startup.
public enum MigratePage { Mode, Status, System, Apps, Account, Review, Progress, Done, Manage }

// What the status page offers: start the startup read again, or read the
// list of systems again.
public enum MigrateRetry { None, Connect, ReadConfiguration }

public sealed record MigrateStatus(string Title, string Body, bool Busy, MigrateRetry Retry, string RetryLabel);

// The facts that select the page. Requested is the step that the person
// went to with Next or Back.
public sealed record MigrateView(ConnectionState Connection, StartupRoute Route, bool Configured,
    InstallGateState Gate, bool HasProgress, MigratePage Requested, bool LogonContinue = false);

public static class MigrateFlow
{
    public const string Intro = "The app reads this PC first. It changes nothing until you confirm the installation.";
    public const string SystemIntro = "Choose the system to install beside Windows. Stable systems are first in the list.";
    public const string AccountIntro = "Make the account that you use to sign in to Linux. Then choose where Linux keeps its disk.";
    public const string Next = "Next";
    public const string Back = "Back";
    public const string CheckAgain = "Check again";
    public const string Stable = "Stable";
    // The tag of a system that its own project calls a preview.
    public const string Preview = "Preview";
    public const string NotTested = SwitchStrings.NotTested;
    // "Show untested systems" (#313): the switch above the list, and what it says
    // once it is on, and under each untested system.
    public const string ShowExperimental = "Show untested systems";
    public const string ExperimentalWarningTitle = "These systems have not passed an install test";
    public const string ExperimentalWarning = "An untested system may not install or start. Back up your files before you choose one.";
    public const string ExperimentalNote = "Not tested yet: this system has not passed an install test.";

    public static MigratePage Page(MigrateView view)
    {
        // The install of this session keeps its progress and done pages,
        // whatever happens to the startup connection.
        if (view.HasProgress && view.Gate is InstallGateState.Finished or InstallGateState.Restarting) return MigratePage.Done;
        if (view.HasProgress && view.Gate is InstallGateState.Confirming or InstallGateState.Started or InstallGateState.Cancelling or InstallGateState.Failed)
            return MigratePage.Progress;
        // The mode page needs nothing from the engine: the read of this PC
        // goes on behind it, and its page shows after Next.
        if (view.Requested == MigratePage.Mode) return MigratePage.Mode;
        // The logon route (ADR 0006): before any engine connects, the Continue
        // screen shows from the protected status file.
        if (view.Connection != ConnectionState.Ready) return view.LogonContinue && view.Connection == ConnectionState.Offline ? MigratePage.Manage : MigratePage.Status;
        // An installation that exists: Manage, until Reinstall reads the list of systems.
        if (view.Route != StartupRoute.Assessment && (!view.Configured || view.Requested == MigratePage.Manage)) return MigratePage.Manage;
        if (!view.Configured) return MigratePage.Status;
        return view.Requested is MigratePage.Apps or MigratePage.Account or MigratePage.Review ? view.Requested : MigratePage.System;
    }

    // The page that opens the window. An accepted link and the E2E drive have already
    // chosen the mode.
    public static MigratePage First(bool modeChosen) => modeChosen ? MigratePage.System : MigratePage.Mode;

    // The page to request once the startup read ends: an installation that
    // it found opens its manage page without a click on Next.
    public static MigratePage AfterRead(MigratePage requested, bool installationFound) =>
        requested == MigratePage.Mode && installationFound ? MigratePage.Manage : requested;

    // Where Next goes.
    public static MigratePage After(MigratePage page, StartupRoute route) => page switch
    {
        MigratePage.Mode => route == StartupRoute.Assessment ? MigratePage.System : MigratePage.Manage,
        MigratePage.System => MigratePage.Apps,
        MigratePage.Apps => MigratePage.Account,
        MigratePage.Account => MigratePage.Review,
        _ => page,
    };

    // Where Back goes. The list of systems of a reinstall came from the manage page.
    public static MigratePage Before(MigratePage page, StartupRoute route) => page switch
    {
        MigratePage.Review => MigratePage.Account,
        MigratePage.Account => MigratePage.Apps,
        MigratePage.Apps => MigratePage.System,
        MigratePage.System when route != StartupRoute.Assessment => MigratePage.Manage,
        _ => MigratePage.Mode,
    };

    // The step line above the title of a form page.
    public static string Step(MigratePage page) => page switch
    {
        MigratePage.System => "Step 1 of 4",
        MigratePage.Apps => "Step 2 of 4",
        MigratePage.Account => "Step 3 of 4",
        MigratePage.Review => "Step 4 of 4",
        _ => "",
    };

    public static string Title(MigratePage page) => page switch
    {
        MigratePage.Mode => SwitchStrings.StartTitle,
        MigratePage.System => "Choose a system",
        MigratePage.Apps => "Apps and appearance",
        MigratePage.Account => "Your account and disk",
        MigratePage.Review => "Check and confirm",
        _ => "",
    };

    // The status page, from the connection and the read of the list of systems.
    // A standard account is told that an administrator's password is
    // needed before Windows asks for it.
    public static MigrateStatus Status(ConnectionState connection, string? problem, bool configurationFailed, WindowsAccount account = WindowsAccount.Administrator) => connection switch
    {
        ConnectionState.Offline => new("Checking this PC",
            account == WindowsAccount.Standard
                ? "The app must read this PC before it can offer a system. " + WindowsAccountText.AdministratorPassword
                : "The app must read this PC before it can offer a system. Windows asks for administrator permission first.", false, MigrateRetry.Connect, "Check this PC"),
        ConnectionState.RequestingPermission => new("Checking this PC",
            account == WindowsAccount.Standard
                ? WindowsAccountText.AdministratorPassword + " Then the app reads this PC."
                : "Windows asks for administrator permission. Then the app reads this PC.", true, MigrateRetry.None, ""),
        ConnectionState.PermissionDeclined => new("Administrator permission is necessary",
            !string.IsNullOrEmpty(problem) ? problem
                : account == WindowsAccount.Standard ? WindowsAccountText.PasswordNotGiven
                : "Windows did not give administrator permission. Choose Try again, then choose Yes when Windows asks.",
            false, MigrateRetry.Connect, "Try again"),
        ConnectionState.Unavailable => new("The app could not read this PC",
            string.IsNullOrEmpty(problem) ? "Choose Try again." : problem, false, MigrateRetry.Connect, "Try again"),
        ConnectionState.DisconnectPending => new("Closing the connection", problem ?? "", true, MigrateRetry.None, ""),
        _ => configurationFailed
            ? new("The list of systems is not available",
                "The app could not read the list of systems. Open Details below to see why, or choose Try again.", false, MigrateRetry.ReadConfiguration, "Try again")
            : new("Checking this PC", "Reading the list of systems for this PC…", true, MigrateRetry.None, ""),
    };

    // Stable systems first; the engine's order stays inside each group.
    public static IReadOnlyList<ConfigurationImage> Ordered(IEnumerable<ConfigurationImage> images) =>
        images.OrderBy(image => image.Status == "green" ? 0 : 1).ToArray();

    public static string StatusLabel(ConfigurationImage image) => image.Status == "green" ? Stable : NotTested;

    // The display rule (catalog/README.md "Display names" in the monorepo):
    // the desktop first for a TunaOS image, the product name first for any other.
    public const string TunaOSRegistry = "ghcr.io/tuna-os/";

    private static bool IsTunaOS(ConfigurationImage image) => image.ImageRef.StartsWith(TunaOSRegistry, StringComparison.Ordinal);

    // "TunaOS GNOME (Fedora base)", or "Bluefin". The code name is never part of it.
    public static string ImageTitle(ConfigurationImage image)
    {
        if (!IsTunaOS(image)) return image.ListedName.Length != 0 ? image.ListedName : image.Name;
        string title = $"TunaOS {(image.DesktopName.Length == 0 ? image.Name : image.DesktopName)}";
        return image.Distinguisher.Length == 0 ? title : $"{title} ({image.Distinguisher} base)";
    }

    // "Based on Fedora 44", or "GNOME, based on Universal Blue (Fedora)".
    public static string ImageSubtitle(ConfigurationImage image)
    {
        string basedOn = image.Base.Length == 0 ? "" : $"Based on {image.Base}";
        if (IsTunaOS(image)) return basedOn;
        if (image.DesktopName.Length != 0 && image.Base.Length != 0) return $"{image.DesktopName}, based on {image.Base}";
        return image.DesktopName.Length != 0 ? image.DesktopName : basedOn;
    }

    // Small print under a TunaOS entry: "Code name: Bonito", or "" when the
    // title already shows the name.
    public static string ImageCodeName(ConfigurationImage image) =>
        IsTunaOS(image) && image.DesktopName.Length != 0 && image.Name.Length != 0 ? $"Code name: {image.Name}" : "";

    // The second line of an entry in the list of systems: the subtitle, then the status.
    public static string ImageDetail(ConfigurationImage image) =>
        ImageSubtitle(image) is { Length: > 0 } subtitle ? $"{subtitle} · {StatusLabel(image)}" : StatusLabel(image);

    // The accessible name of one entry in the list of systems.
    public static string ImageName(ConfigurationImage image) =>
        $"{ImageTitle(image)}, {ImageDetail(image)}" + (image.Preview ? $", {Preview}" : "") + (image.Experimental ? $". {ExperimentalNote}" : image.Admitted ? "" : $". {image.AdmissionBlockedReason}");

    // Why Next is not available on the system page, or "".
    public static string SystemProblem(ConsumerConfiguration model) =>
        model.SelectedImage is not { } image ? "Choose a system."
        : !model.CanChoose(image) ? image.AdmissionBlockedReason : "";

    // The listed system that cannot move onto this PC, for the USB stick
    // offer (#945), or null. An untested system is not one: the switch
    // opts into it.
    public static string? StickImageRef(ConsumerConfiguration model) =>
        model.SelectedImage is { Admitted: false, Experimental: false } image ? model.EffectiveImageRef(image) : null;

    // The review page: the plan in plain words.
    // A standard account's install runs as the administrator who typed
    // the password; the engine then copies no setting it can read only for
    // its own account, and the page says so instead of promising the look.
    public static IReadOnlyList<string> Review(ConsumerConfiguration model, WindowsAccount account = WindowsAccount.Administrator)
    {
        var lines = new List<string>();
        if (model.SelectedImage is { } image)
        {
            lines.Add($"The app installs {ImageTitle(image)} beside Windows.");
            if (image.Experimental) lines.Add($"{ImageTitle(image)} has not passed an install test yet. It may not install or start.");
        }
        lines.Add($"Your user name is {model.Username}.");
        if (model.Hostname.Length != 0) lines.Add($"The computer name is {model.Hostname}.");
        if (model.SelectedStorage is { } storage) lines.Add(storage.NewVolume
            ? $"Linux gets a {model.DiskSizeGb} GB disk on a new drive. The app makes it from free space on drive {storage.DriveLetter}:, which stays encrypted."
            : $"Linux gets a {model.DiskSizeGb} GB disk on drive {storage.DriveLetter}:.");
        lines.Add(model.Encryption switch
        {
            "luks-passphrase" => "A passphrase protects the Linux disk.",
            "tpm2-luks" => "The TPM chip of this PC protects the Linux disk.",
            _ => "The Linux disk is not encrypted.",
        });
        if (account == WindowsAccount.Standard) lines.Add(WindowsAccountText.WhatMovesForAStandardAccount);
        else if (model.WindowsLook) lines.Add("Linux uses a familiar Windows appearance.");
        if (model.ReplaceWindows) lines.Add(ReplaceWindowsReview(model.DiskSizeGb));
        var apps = model.DetectedApps.Where(app => model.IsAppSelected(app.Flatpak)).Select(app => app.Name).ToArray();
        if (apps.Length == 1) lines.Add($"The app installs 1 app from Flathub: {apps[0]}.");
        else if (apps.Length > 1) lines.Add($"The app installs {apps.Length} apps from Flathub: {string.Join(", ", apps)}.");
        if (model.SwitchKeep) lines.Add(KeepWindowsDetail);
        lines.Add("Windows and your files stay on this PC.");
        return lines;
    }

    // "Replace Windows": the choice on the account page and its review line.
    // Plain words only: Windows stays until the person is sure.
    public const string ReplaceWindowsChoice = "Replace Windows when I am sure";
    public const string ReplaceWindowsDetail = "The app sets aside space on drive C: now, and Linux moves there later. Windows stays until you are sure. Then Linux can remove Windows, keep your files and use all the space. Until then, you can go back to Windows and give the space back.";
    // Engine sets aside diskSizeGB GiB root + 2 GiB boot + 16 MiB slack (linux_room.go linuxRoomBytes); rounded up to whole GB, so diskSizeGb + 3.
    public static string ReplaceWindowsReview(int diskSizeGb) =>
        $"The app sets aside {diskSizeGb + 3} GB on drive C: for when you replace Windows. Windows stays until you are sure.";

    // "Switch now, keep the old system" (#948). The shared help for it names a
    // "Previous system" start entry, which the Windows path does not make, so
    // this app says what it does: wootc-keep-default only puts Linux first.
    public const string KeepWindowsDetail = "Linux becomes the default start after its first good start. Windows stays in the computer's start menu.";
    public static string SwitchModeDetail(bool keep) => keep ? KeepWindowsDetail : SwitchStrings.TryHelp;

    // The manage page's line for a startup route without its own screen.
    public static string ManageNote(StartupRoute route) => route == StartupRoute.Progress
        ? "An installation is running on this PC. Keep the PC on until it finishes." : "";

    // The done page's way back to Windows only.
    public static string WayBack(Branding brand, bool switchKeep = false) =>
        (switchKeep ? $"After its first good start, {brand.Name} is the default system. Windows stays in the computer's start menu. " : "Windows stays the default system. ") +
        $"To remove {brand.Name} later, start Windows, open {brand.ProductName} and choose {MaintenanceText.Uninstall(brand)}.";
}
