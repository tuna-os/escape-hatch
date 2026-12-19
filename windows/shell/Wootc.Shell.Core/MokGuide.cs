using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// One step on the blue MokManager screen: the picture (a crop of a real
// MokManager frame, Assets/MokGuide), what the screen says and the keys.
public sealed record MokGuideStep(string Id, string Picture, string Screen, string Keys);

public sealed record MokGuideView(string Title, string Intro, string When, string Password,
    IReadOnlyList<string> Notes, IReadOnlyList<MokGuideStep> Steps, string After, string Missed,
    string Phone, string Ready);

// The guide for an image that asks for the one-time MOK enrollment (the
// catalog's mokEnroll, #248). Shim starts MokManager at the first start of
// the installed system: after the install restart, Windows starts again and
// the app opens with Continue (#270/#276); Continue restarts into the blue
// screen. The keys and screens come from the E2E MokManager driver
// (tests/e2e/run-e2e.sh mok_sequence) and the frames of runs 49969880594
// and 49926373647; the first screen is the screendump of run 50057659292.
public static class MokGuide
{
    // The same steps on the web (windows/pages/mok), published to GitHub
    // Pages, for the phone: the PC screen is gone when the blue screen shows.
    public const string PageUrl = "https://tuna-os.github.io/escape-hatch/mok/";
    public const string ShortUrl = "tuna-os.github.io/escape-hatch/mok";
    // Assets/MokGuide/qr.png encodes PageUrl (MokGuideTests checks both).
    public const string QrPicture = "qr.png";
    public const string AssetFolder = "MokGuide";

    public static readonly IReadOnlyList<string> Pictures =
        ["01-press-any-key.png", "02-enroll-mok.png", "03-continue.png", "04-yes.png", "05-password.png", "06-reboot.png"];

    public static bool Needed(ConfigurationImage? image) => !string.IsNullOrEmpty(image?.MokEnrollment);

    // Restart now waits for "I'm ready" only on an image that has the step.
    public static bool RestartAllowed(ConfigurationImage? image, bool acknowledged) => !Needed(image) || acknowledged;

    // The small print in the list of systems, so a person can choose an
    // image without the step. Null for an image without it.
    public static string? PickerNote(ConfigurationImage? image) =>
        Needed(image) ? "Asks you to confirm one blue screen when it first starts" : null;

    // The accessible name of a list entry, with the same note.
    public static string AccessibleName(ConfigurationImage image) =>
        PickerNote(image) is { } note ? $"{MigrateFlow.ImageName(image)}. {note}" : MigrateFlow.ImageName(image);

    // What the done screen tells the E2E drive report (its hint), so the
    // harness can assert the guide from the window: "" when it is hidden.
    public static string DriveHint(bool shown, bool acknowledged) =>
        !shown ? "" : acknowledged ? "mok-guide: shown, acknowledged" : "mok-guide: shown";

    public static MokGuideView? For(ConfigurationImage? image, Branding brand)
    {
        if (!Needed(image)) return null;
        string name = MigrateFlow.ImageTitle(image!) is { Length: > 0 } title ? title : brand.Name;
        string password = image!.MokEnrollment;
        return new(
            "Before you restart: one blue screen",
            $"{name} asks you to approve its security key one time. You do this on a blue screen. The mouse does not work there. Use the arrow keys and Enter.",
            $"This restart installs {name}. Then Windows starts again and this app opens. Click Continue. Your PC restarts and shows the blue screen.",
            password,
            [
                "Stay at your PC. The first blue screen waits only about 10 seconds for a key.",
                "Nothing shows on the screen when you type the password. This is normal.",
            ],
            [
                new("MokStep1", Pictures[0], "Press any key to perform MOK management", "Press any key at once, for example the Space bar."),
                new("MokStep2", Pictures[1], "Perform MOK management", "Press the Down arrow one time to select Enroll MOK. Then press Enter."),
                new("MokStep3", Pictures[2], "Enroll MOK", "Press the Down arrow one time to select Continue. Then press Enter."),
                new("MokStep4", Pictures[3], "Enroll the key(s)?", "Press the Down arrow one time to select Yes. Then press Enter."),
                new("MokStep5", Pictures[4], "Password:", $"Type {password} and press Enter."),
                new("MokStep6", Pictures[5], "Perform MOK management", "Reboot is selected. Press Enter."),
            ],
            $"Windows starts again and this app opens. Click Continue. {name} then starts.",
            $"If you miss the blue screen, nothing is lost. Windows and your files stay as they are. A black screen says {name} cannot start yet, and after a few seconds Windows starts. When this app opens, click Continue and the blue screen comes back.",
            $"Your PC screen is not available during these steps. Scan the code with your phone to keep the steps with you, or go to {ShortUrl}.",
            "I'm ready: I know the keys and the password");
    }
}
