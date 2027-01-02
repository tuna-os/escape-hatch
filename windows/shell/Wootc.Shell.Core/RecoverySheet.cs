using System.Text;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// What the done screen says after a save: the file is there, or it is not.
public sealed record RecoverySheetResult(bool Saved, string Message);

// The recovery steps as plain text, saved from the review page (before the
// install starts) or from the done screen, to print or to keep on a phone: the
// app cannot help while the PC does not start. The steps come from windows/docs/user-guide.md ("Before you restart"), RestartGuide
// and MigrateFlow.WayBack. It promises nothing about files or apps beyond
// docs/data-contract.json.
public static class RecoverySheet
{
    public const string SupportUrl = "https://github.com/tuna-os/escape-hatch/blob/main/docs/support.md";
    // The longest line, so that a printout does not cut words off.
    public const int Width = 72;
    public const string Button = "Save these instructions";
    public const string Hint = "Print the file, or keep a photo or a copy of it on your phone. You can restart without saving it.";

    public static string FileName(DateOnly day) => $"linux-recovery-steps-{day:yyyy-MM-dd}.txt";

    public static string Text(Branding brand, DateOnly day, ConfigurationImage? image = null, bool switchKeep = false)
    {
        // The buttons carry the names that the manage page gives them.
        var shown = BrandIdentity.ForScreens(brand, null);
        string name = shown.Name, app = shown.ProductName;
        string bootMenu = "Press your PC's boot menu key while it starts (often F12, F11, F9 or Esc) and choose Windows Boot Manager.";
        var sheet = new StringBuilder();
        void Line(string text = "") => sheet.Append(text).Append("\r\n");
        void Paragraph(string text, string first = "", string rest = "")
        {
            var line = new StringBuilder(first);
            bool empty = true;
            foreach (string word in text.Split(' ', StringSplitOptions.RemoveEmptyEntries))
            {
                if (!empty && line.Length + 1 + word.Length > Width)
                {
                    Line(line.ToString());
                    line.Clear().Append(rest);
                    empty = true;
                }
                if (!empty) line.Append(' ');
                line.Append(word);
                empty = false;
            }
            Line(line.ToString());
        }
        void Section(string heading)
        {
            Line();
            Line(heading.ToUpperInvariant());
            Line();
        }
        void Steps(params string[] steps)
        {
            for (int index = 0; index < steps.Length; index++) Paragraph(steps[index], $"{index + 1}. ", "   ");
        }
        void Item(string text) => Paragraph(text, "- ", "  ");

        Paragraph($"{app}: what to do if something is wrong");
        Paragraph($"Saved on {day:yyyy-MM-dd}. Print this, or keep a photo or a copy on your phone.");
        Paragraph("The way back to Windows is unproven: it has not run on a real PC.");
        Paragraph("Installing does not remove Windows. If BitLocker is on, keep your recovery key at hand.");

        // The restart that follows the save runs the installer first: say so
        // before any step that turns the PC off.
        var guide = RestartGuide.For(shown, switchKeep);
        string FromGuide(string id) => guide.Sections.Single(section => section.Id == id).Text;
        Section(guide.Title);
        Paragraph(FromGuide("RestartSee"));

        Section($"If {name} does not start");
        Steps(
            "Wait while the installation screen shows. After the installation, or if the screen stays black or frozen, hold the power button until the PC is off. Then turn it on.",
            bootMenu,
            $"In Windows, open {app} and follow what it shows.");
        Paragraph($"If {app} says that it could not finish setting up, choose {MaintenanceScreen.ReadDetails}, then {MaintenanceText.KeepWindows}.");

        Section("If Windows is not on the startup list");
        Steps(
            "Do not erase any drive.",
            "Restart the PC. If a startup menu appears, choose Windows. It waits only a few seconds.",
            "If Windows does not start, try Windows Boot Manager in the boot menu of the PC.",
            "If neither is there, ask for help before you change anything.");

        Section("How to go back to Windows");
        Paragraph(FromGuide("RestartWindows"));
        Paragraph($"When {name} works, you can also open {SwitchStrings.GoBack} from your apps there.");
        Paragraph($"If that does not work: restart. {bootMenu}");
        Paragraph($"To remove {name}, start Windows, open {app}, choose {MaintenanceScreen.ReadDetails}, then {MaintenanceText.Uninstall(shown)}. " +
            $"Your Linux files stay unless you tick {MaintenanceText.DeleteData}. " +
            "If the app offers to delete Linux and give its space back to Windows, removing it deletes your Linux files. Ask for help first.");

        Section($"How to try {name} again");
        Steps(
            $"In Windows, open {app}.",
            $"Choose {MaintenanceText.Continue} if it shows.",
            $"If not, choose {MaintenanceScreen.ReadDetails}, allow the administrator prompt, then choose {MaintenanceText.RestartInto(shown)}");

        Section("What not to do");
        Item("Do not turn the PC off while the installation screen shows.");
        Item("Do not erase or reformat any drive.");
        Item($"Do not choose {MaintenanceText.Reinstall}.");

        if (MokGuide.For(image, brand) is { } mok)
        {
            Section(mok.Title);
            Paragraph(mok.Intro);
            Paragraph(mok.When);
            Paragraph($"Password: {mok.Password}");
            foreach (string note in mok.Notes) Item(note);
            Line();
            for (int index = 0; index < mok.Steps.Count; index++)
            {
                Paragraph($"Screen: {mok.Steps[index].Screen}", $"{index + 1}. ", "   ");
                Paragraph(mok.Steps[index].Keys, "   ", "   ");
            }
            Line();
            Paragraph(mok.After);
            Paragraph(mok.Missed);
            Paragraph($"The same steps with pictures: {MokGuide.ShortUrl}");
        }

        Section("Help");
        Line(SupportUrl);
        return sheet.ToString();
    }

    // pick shows the save dialog and returns the chosen path, or null for
    // Cancel, which does nothing. A failure is a message, never a crash.
    public static async Task<RecoverySheetResult?> SaveAsync(string text, DateOnly day,
        Func<string, Task<string?>> pick, Func<string, string, Task> write)
    {
        try
        {
            if (await pick(FileName(day)) is not { Length: > 0 } path) return null;
            await write(path, text);
            return new(true, $"Saved to {path}. Print it, or copy it to your phone.");
        }
        catch (Exception error)
        {
            return new(false, $"The file was not saved: {error.Message} Try another folder, or take a photo of the steps on this screen.");
        }
    }
}
