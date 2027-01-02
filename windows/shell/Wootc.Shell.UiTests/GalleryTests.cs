using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;
using FlaUI.Core;
using FlaUI.Core.AutomationElements;
using FlaUI.Core.Capturing;
using FlaUI.Core.Definitions;
using FlaUI.Core.Input;
using FlaUI.Core.WindowsAPI;
using FlaUI.UIA3;
using Xunit;

namespace Wootc.Shell.UiTests;

// The native screen gallery: the gallery build of the real shell (its engine
// is recorded fixtures, see Wootc.Shell.Gallery) is driven through every
// screen. Each screen is reached and its actions activated with the keyboard
// only, every control that takes focus has an accessible name, and one
// screen is shown under the Windows high-contrast setting. Screenshots and
// gallery.json go to WOOTC_NATIVE_GALLERY_OUT, an artifact, never git.
public sealed class GalleryTests
{
    private static string Executable => Environment.GetEnvironmentVariable("WOOTC_NATIVE_GALLERY_EXE")
        ?? throw new InvalidOperationException("The published gallery executable is required");
    // The same build with the released app's brand. The install guide's USB
    // writer pictures come from it, so that they show what readers see.
    private static string ReleaseBrandExecutable => Environment.GetEnvironmentVariable("WOOTC_NATIVE_GALLERY_RELEASE_BRAND_EXE")
        ?? throw new InvalidOperationException("The gallery executable with the released brand is required");
    private static string Output => Environment.GetEnvironmentVariable("WOOTC_NATIVE_GALLERY_OUT")
        ?? throw new InvalidOperationException("The gallery output folder is required");
    private static readonly ControlType[] Interactive = [ControlType.Button, ControlType.CheckBox, ControlType.ComboBox, ControlType.Edit, ControlType.Spinner, ControlType.Slider];

    private sealed record Shot(string Screen, string File, string Scene, string[] ReachedByKeyboard, string Palette);

    private sealed class Session : IDisposable
    {
        private readonly Process process;
        private readonly Application application;
        public readonly UIA3Automation Automation = new();
        public readonly Window Window;
        public readonly string Scene;

        public Session(string scene, bool linuxWindow = false, string? executable = null, IReadOnlyDictionary<string, string>? environment = null)
        {
            Scene = scene;
            string exe = executable ?? Executable;
            var start = new ProcessStartInfo(exe) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(exe)! };
            start.Environment["WOOTC_NATIVE_GALLERY_SCENE"] = scene;
            if (linuxWindow) start.Environment["WOOTC_EXPERIMENTAL_VM"] = "1";
            else start.Environment.Remove("WOOTC_EXPERIMENTAL_VM");
            start.Environment.Remove("WOOTC_NATIVE_GALLERY_FUNNEL");
            foreach (var (name, value) in environment ?? new Dictionary<string, string>()) start.Environment[name] = value;
            process = Process.Start(start) ?? throw new InvalidOperationException("The gallery did not start");
            _ = process.Handle;
            application = Application.Attach(process.Id);
            Window = application.GetMainWindow(Automation, TimeSpan.FromSeconds(30)) ?? throw new InvalidOperationException("The gallery window did not appear");
            Assert.EndsWith("— Screen gallery (recorded fixtures)", Window.Title);
            if (Window.Patterns.Window.IsSupported) Window.Patterns.Window.Pattern.SetWindowVisualState(WindowVisualState.Maximized);
            Window.Focus();
        }

        public AutomationElement? Maybe(string id) => Window.FindFirstDescendant(cf => cf.ByAutomationId(id));
        public AutomationElement Find(string id) => Maybe(id) ?? throw new InvalidOperationException($"Gallery element {id} is absent");

        public async Task<AutomationElement> WaitFor(string id, Func<AutomationElement, bool>? ready = null, int seconds = 30)
        {
            using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(seconds));
            while (true)
            {
                var element = Maybe(id);
                // WinUI reports no Name for an empty TextBlock: not ready yet.
                bool isReady;
                try { isReady = element is not null && (ready is null || ready(element)); }
                catch (FlaUI.Core.Exceptions.PropertyNotSupportedException) { isReady = false; }
                if (isReady) return element!;
                if (deadline.IsCancellationRequested) throw new InvalidOperationException($"Gallery element {id} did not become ready in scene {Scene}; status={Maybe("ConnectionStatus")?.Properties.Name.ValueOrDefault}");
                await Task.Delay(100);
            }
        }

        // Tab until the element has focus. Every focused control on the way
        // must have an accessible name.
        public List<string> Visited = new();
        public async Task TabTo(string id, int limit = 160)
        {
            for (int presses = 0; presses <= limit; presses++)
            {
                var focused = Automation.FocusedElement();
                string focusedId = focused?.Properties.AutomationId.ValueOrDefault ?? "";
                if (focused is not null && Interactive.Contains(focused.Properties.ControlType.ValueOrDefault))
                {
                    Assert.False(string.IsNullOrWhiteSpace(focused.Properties.Name.ValueOrDefault), $"A focusable {focused.Properties.ControlType.ValueOrDefault} ({focusedId}) has no accessible name in scene {Scene}");
                    if (focusedId.Length != 0 && !Visited.Contains(focusedId)) Visited.Add(focusedId);
                }
                if (focusedId == id) return;
                Keyboard.Type(VirtualKeyShort.TAB);
                await Task.Delay(60);
            }
            throw new InvalidOperationException($"Keyboard focus never reached {id} in scene {Scene}; visited {string.Join(",", Visited)}");
        }

        public async Task Press(string id)
        {
            await TabTo(id);
            Assert.True(Find(id).IsEnabled, $"{id} is not enabled in scene {Scene}");
            Keyboard.Type(VirtualKeyShort.SPACE);
            await Task.Delay(200);
        }

        // Tab until a row of a list has focus. A row has no automation id.
        public async Task TabToListItem(int limit = 40)
        {
            for (int presses = 0; presses <= limit; presses++)
            {
                if (Automation.FocusedElement()?.Properties.ControlType.ValueOrDefault == ControlType.ListItem) return;
                Keyboard.Type(VirtualKeyShort.TAB);
                await Task.Delay(60);
            }
            throw new InvalidOperationException($"Keyboard focus never reached a list row in scene {Scene}");
        }

        // Every listed control is reachable with Tab from where focus is now.
        public async Task<string[]> Reach(params string[] ids)
        {
            foreach (string id in ids) await TabTo(id);
            return ids;
        }

        public void Dispose()
        {
            try { if (!process.HasExited) { Window.Close(); if (!process.WaitForExit(10000)) process.Kill(); } }
            finally { application.Dispose(); Automation.Dispose(); process.Dispose(); }
        }
    }

    private readonly List<Shot> shots = new();

    private async Task Capture(Session session, string screen, string focusId, string[] reached)
    {
        await session.TabTo(focusId); // focus scrolls the screen into view
        await Task.Delay(600);
        Directory.CreateDirectory(Output);
        string file = screen + ".png";
        FlaUI.Core.Capturing.Capture.Element(session.Window).ToFile(Path.Combine(Output, file));
        string palette = session.Find("ProductName").Properties.HelpText.ValueOrDefault ?? "";
        shots.Add(new(screen, file, session.Scene, reached, palette));
    }

    // From the start to a confirmed install, with the keyboard only. Each
    // screen is captured only when asked: the gallery holds one picture of it.
    private async Task ToConfirmedInstall(Session session, bool capture)
    {
        // Without a picture, the screen still gets the time to settle.
        Task Shoot(string screen, string focusId, string[] reached) => capture ? Capture(session, screen, focusId, reached) : Task.Delay(600);
        // The mode page: moving this PC is selected at start.
        await session.WaitFor("ModeNext");
        await Shoot("startup", "ModeNext", await session.Reach("ModeNext"));
        await session.Press("ModeNext");
        // Step 1: the system. The startup read and the list of systems load without a click.
        await session.WaitFor("ImageChoice0");
        await session.TabTo("ImageChoice0");
        Keyboard.Type(VirtualKeyShort.SPACE);
        await session.WaitFor("SystemNext", element => element.IsEnabled, 10);
        await Shoot("system", "SystemNext", await session.Reach("SystemBack", "SystemNext"));
        await session.Press("SystemNext");
        // Step 2: the apps. The recorded configuration detects three (native-gallery/configuration.json).
        await session.WaitFor("AppsNext");
        await Shoot("apps", "AppsNext", await session.Reach("LinuxWindowsLook", "AppChoice0", "AppChoice1", "AppChoice2", "AppsBack", "AppsNext"));
        await session.Press("AppsNext");
        // Step 3: the account and the disk.
        await session.WaitFor("LinuxUsername");
        foreach (var (id, text) in new[] { ("LinuxUsername", "gallery_user"), ("LinuxPassword", "public gallery password"), ("LinuxPasswordConfirmation", "public gallery password"), ("LinuxHostname", "gallery-pc") })
        {
            await session.TabTo(id);
            Keyboard.Type(text);
            await Task.Delay(100);
        }
        var storage = session.Find("StorageChoice").AsComboBox(); storage.Expand(); storage.Select(0); storage.Collapse();
        var encryption = session.Find("LinuxEncryption").AsComboBox(); encryption.Expand(); encryption.Select(1); encryption.Collapse();
        var size = session.Find("LinuxDiskSize");
        if (size.Patterns.RangeValue.IsSupported) size.Patterns.RangeValue.Pattern.SetValue(20);
        await session.WaitFor("PrepareInstall", element => element.IsEnabled, 10);
        await Shoot("account", "PrepareInstall", await session.Reach("LinuxUsername", "LinuxPassword", "LinuxPasswordConfirmation", "LinuxHostname", "StorageChoice", "LinuxEncryption", "SwitchModeTry", "AccountBack", "PrepareInstall"));
        await session.Press("PrepareInstall");
        // Step 4: the plan in plain words, after the engine's check.
        await session.WaitFor("InstallLinux", element => element.IsEnabled);
        Assert.NotEmpty(session.Find("ReviewLine0").Name);
        Assert.True(session.Find("ReviewSaveRecoverySheet").IsEnabled);
        await Shoot("review", "InstallLinux", await session.Reach("ReviewBack", "ReviewSaveRecoverySheet", "InstallLinux"));
        Assert.Null(session.Maybe("ReadVMStatus")); // the unproven Linux window needs an opt-in
        await session.Press("InstallLinux");
        await session.WaitFor("InstallConfirmation");
        // The button waits for the backup answer; the waiver needs no typing.
        Assert.False(session.Find("PrimaryButton").IsEnabled);
        foreach (string id in new[] { "InstallSummaryKept", "InstallSummaryGoBack", "InstallSummaryPowerLoss" })
            Assert.NotEmpty(session.Find(id).Name);
        await session.Press("BackupWaive");
        await session.WaitFor("PrimaryButton", element => element.IsEnabled, 10);
        await Shoot("install-confirm", "PrimaryButton", await session.Reach("BackupHave", "BackupWaive", "PrimaryButton"));
        Assert.NotEmpty(session.Find("PrimaryButton").Name);
        Keyboard.Type(VirtualKeyShort.SPACE);
    }

    // One session of the gallery. When it fails, failure.png shows the window
    // at that moment; a picture that cannot be taken must not
    // hide why the scene failed.
    private static async Task Scene(string scene, Func<Session, Task> steps, bool linuxWindow = false, string? executable = null, IReadOnlyDictionary<string, string>? environment = null)
    {
        using var session = new Session(scene, linuxWindow, executable, environment);
        try { await steps(session); }
        catch
        {
            try
            {
                Directory.CreateDirectory(Output);
                FlaUI.Core.Capturing.Capture.Element(session.Window).ToFile(Path.Combine(Output, "failure.png"));
            }
            catch { /* The scene's own exception says more. */ }
            throw;
        }
    }

    // Opting in, through the prompt or the switch, counts later steps only:
    // app_open is never sent in the run that was already open.
    [Fact]
    public async Task OptingInSendsNoAppOpenInTheRunAlreadyOpen()
    {
        string sent = Path.Combine(Path.GetTempPath(), "Escape Hatch screen gallery", "funnel-sent");
        await Scene("fresh", async session =>
        {
            var yes = await session.WaitFor("FunnelYes");
            yes.Patterns.Invoke.Pattern.Invoke();
            var toggle = (await session.WaitFor("FunnelSwitch", e => e.Patterns.Toggle.IsSupported)).Patterns.Toggle.Pattern;
            await session.WaitFor("FunnelSwitch", _ => toggle.ToggleState.Value == FlaUI.Core.Definitions.ToggleState.On);
            toggle.Toggle();
            await session.WaitFor("FunnelSwitch", _ => toggle.ToggleState.Value == FlaUI.Core.Definitions.ToggleState.Off);
            toggle.Toggle();
            await session.WaitFor("FunnelSwitch", _ => toggle.ToggleState.Value == FlaUI.Core.Definitions.ToggleState.On);
            await Task.Delay(2000);
            Assert.DoesNotContain("app_open", File.ReadAllText(sent));
            Assert.Equal("", File.ReadAllText(sent).Trim());
        }, environment: new Dictionary<string, string> { ["WOOTC_NATIVE_GALLERY_FUNNEL"] = "ask" });
    }

    [Fact]
    public async Task EveryNativeScreenIsReachableByKeyboardAndCaptured()
    {
        try
        {
            await Scene("fresh", async fresh =>
            {
                await ToConfirmedInstall(fresh, capture: true);
                await fresh.WaitFor("ProgressTitle", element => element.Name.Length != 0);
                await fresh.WaitFor("ProgressStep", element => element.Name != "Starting…" && element.Name.Length != 0);
                await Capture(fresh, "progress", "CancelInstall", Array.Empty<string>());
                await fresh.WaitFor("DoneTitle", element => element.Name.Length != 0, 45);
                Assert.NotEmpty(fresh.Find("DoneWayBack").Name);
                foreach (string id in new[] { "RestartGuideTitle", "RestartSee", "RestartWindows", "RestartMissing" })
                    Assert.NotEmpty(fresh.Find(id).Name);
                // The gallery installs its first system, bluefin, whose
                // catalog entry has mokEnroll: the done screen shows the MOK
                // guide, and Restart now waits for "I'm ready", which the
                // keyboard checks.
                Assert.False(fresh.Find("RebootNow").IsEnabled, "Restart now is enabled before I'm ready");
                Assert.NotEmpty(fresh.Find("MokGuidePassword").Name);
                // Saving the recovery steps is optional and does not wait for "I'm ready".
                Assert.True(fresh.Find("SaveRecoverySheet").IsEnabled, "Save these instructions is disabled");
                await Capture(fresh, "done-mok-guide", "MokGuideLink", await fresh.Reach("MokGuideLink"));
                await fresh.Press("MokReady");
                await fresh.WaitFor("RebootNow", element => element.IsEnabled, 10);
                await Capture(fresh, "done", "RebootNow", await fresh.Reach("RebootLater", "RebootNow"));
                // The gallery engine refuses the restart: the done screen
                // shows the failure, and Restart now can be tried again.
                // A closed InfoBar has no visible text.
                static bool ShowsText(AutomationElement bar) => !bar.IsOffscreen
                    && bar.FindAllDescendants(cf => cf.ByControlType(ControlType.Text)).Any(text => !text.IsOffscreen && text.Name.Length != 0);
                Assert.False(fresh.Maybe("RebootFailure") is { } closed && ShowsText(closed), "A restart failure shows before Restart now");
                await fresh.Press("RebootNow");
                await fresh.WaitFor("RebootFailure", ShowsText, 10);
                await fresh.WaitFor("RebootNow", element => element.IsEnabled, 10);
                await Capture(fresh, "done-restart-failed", "RebootNow", await fresh.Reach("RebootLater", "RebootNow"));
            });
            await Scene("install-failed", async failed =>
            {
                await ToConfirmedInstall(failed, capture: false);
                // The install stopped: Back takes the place of Cancel.
                // It can be below the viewport until focus scrolls to it.
                await failed.WaitFor("ProgressBack", element => element.IsEnabled);
                Assert.True(failed.Maybe("CancelInstall") is not { } cancel || cancel.Properties.IsOffscreen.ValueOrDefault, "Cancel still shows after the install stopped");
                Assert.False(string.IsNullOrEmpty(failed.Find("ProgressTitle").Properties.Name.ValueOrDefault), "The failed page has no title");
                string? step = failed.Find("ProgressStep").Properties.Name.ValueOrDefault;
                Assert.False(string.IsNullOrEmpty(step), "The failed page has no step");
                Assert.NotEqual("error", step);
                // The bar stays where the install stopped.
                Assert.True(failed.Find("InstallProgressBar").Patterns.RangeValue.Pattern.Value.Value > 0, "The progress bar is empty after the install stopped");
                // A panel has no automation element of its own; its first note has.
                Assert.False(string.IsNullOrEmpty(failed.Find("ProgressNote0").Properties.Name.ValueOrDefault), "The failed page has no note");
                // The step list marks the failed step in its visible text, not
                // only in the help text.
                var marked = Assert.Single(failed.Window.FindAllDescendants(cf => cf.ByHelpText("Error")));
                Assert.StartsWith("✖", marked.Properties.Name.ValueOrDefault ?? "", StringComparison.Ordinal);
                // The page moves focus to Back itself. Leave it then, so that
                // Tab must find it.
                await failed.WaitFor("ProgressBack", element => element.Properties.HasKeyboardFocus.ValueOrDefault, 10);
                Keyboard.Type(VirtualKeyShort.TAB);
                await Task.Delay(60);
                await Capture(failed, "install-failed", "ProgressBack", await failed.Reach("ProgressBack"));
                Assert.False(failed.Find("ProgressBack").Properties.IsOffscreen.ValueOrDefault, "Back is out of view with keyboard focus on it");
                // Get Help shows the whole draft and does not send it.
                await failed.Press("GetHelp");
                await failed.WaitFor("HelpDraft", element => !element.Properties.IsOffscreen.ValueOrDefault, 10);
                Assert.False(string.IsNullOrEmpty(failed.Find("HelpDraft").Patterns.Value.Pattern.Value.ValueOrDefault), "The Get Help draft is empty");
                await failed.WaitFor("HelpOpen");
                await failed.WaitFor("HelpSave");
                await Capture(failed, "install-failed-help", "HelpOpen", []);
                // Make a Report closes Help and previews the report: the text, Save and Open on GitHub, none of them sent.
                await failed.Press("HelpReport");
                await failed.WaitFor("ReportText", element => !element.Properties.IsOffscreen.ValueOrDefault, 10);
                Assert.False(string.IsNullOrEmpty(failed.Find("ReportText").Patterns.Value.Pattern.Value.ValueOrDefault), "The report is empty");
                await failed.WaitFor("ReportSave");
                await failed.WaitFor("ReportOpenIssue");
                Assert.Null(failed.Maybe("HelpDraft"));
                await Capture(failed, "install-failed-report", "ReportSave", []);
                Keyboard.Type(VirtualKeyShort.ESCAPE);
                await failed.WaitFor("ProgressBack", element => element.IsEnabled);
                await failed.Press("ProgressBack");
                await failed.WaitFor("ReviewBack", element => element.IsEnabled);
                await failed.WaitFor("ReviewBack", element => element.Properties.HasKeyboardFocus.ValueOrDefault, 10);
                Assert.True(failed.Maybe("ProgressTitle") is not { } title || title.Properties.IsOffscreen.ValueOrDefault, "The progress page still shows after Back");
            });
            // The other mode: the USB installer, with a tested image and then an untested one.
            await Scene("fresh", async writer =>
            {
                await writer.WaitFor("ModeNext");
                // The mode choices are one column: Down selects the USB installer.
                await writer.TabTo("MigrateMode");
                Keyboard.Type(VirtualKeyShort.DOWN);
                await writer.WaitFor("WriteMode", element => element.AsRadioButton().IsChecked);
                await writer.Press("ModeNext");
                await writer.WaitFor("WriterImageChoice");
                Assert.Null(writer.Maybe("WriterUntestedWarning"));
                await Capture(writer, "writer", "WriterImageChoice", await writer.Reach("WriterImageChoice"));
                // Two tested images, then the untested ones.
                var images = writer.Find("WriterImageChoice").AsComboBox(); images.Expand(); images.Select(2); images.Collapse();
                await writer.WaitFor("WriterUntestedWarning");
                await Capture(writer, "writer-untested", "WriterImageChoice", await writer.Reach("WriterImageChoice"));
            });
            // A whole USB write in the released brand. The sticks are recorded
            // and the job only replays progress.
            await Scene("fresh", executable: ReleaseBrandExecutable, steps: async usb =>
            {
                await usb.WaitFor("ModeNext");
                await usb.TabTo("MigrateMode");
                Keyboard.Type(VirtualKeyShort.DOWN);
                await usb.WaitFor("WriteMode", element => element.AsRadioButton().IsChecked);
                await Capture(usb, "usb-start", "ModeNext", await usb.Reach("ModeNext"));
                await usb.Press("ModeNext");
                await usb.WaitFor("WriterImageChoice");
                await usb.WaitFor("WriterDriveChoice", element => element.FindAllChildren(cf => cf.ByControlType(ControlType.ListItem)).Length == 2);
                await usb.TabToListItem();
                Keyboard.Type(VirtualKeyShort.SPACE);
                await usb.WaitFor("WriterContinue", element => element.IsEnabled, 10);
                await Capture(usb, "usb-choose", "WriterContinue", await usb.Reach("WriterRefreshDrives", "WriterContinue"));
                // The fields for an image of one's own, and a refusal by their form.
                await usb.Press("WriterOwnImage");
                await usb.Press("WriterOwnImageCheck");
                await usb.WaitFor("WriterOwnImageStatus", element => element.Name.Length != 0, 10);
                await Capture(usb, "usb-own-image", "WriterOwnImageCheck", await usb.Reach("WriterOwnImageField", "WriterOwnImageSigner", "WriterOwnImageCheck"));
                await usb.Press("WriterOwnImage");
                await Capture(usb, "usb-this-computer", "WriterMove", await usb.Reach("WriterMove"));
                // The list, twice: its head with the first suggestion, then
                // the project groups down to a preview. A row that takes focus
                // scrolls only as far as it must.
                await Capture(usb, "usb-systems", "WriterSystem:ublue-os/bazzite", await usb.Reach("WriterSystemSearch", "WriterSystem:ublue-os/bazzite"));
                await Capture(usb, "usb-systems-rows", "WriterSystem:tuna-os/marlin-gnome", await usb.Reach("WriterSystem:tuna-os/yellowfin-gnome", "WriterSystem:tuna-os/marlin-gnome"));
                // A system's page, in its colour; Back returns to the list.
                await usb.Press("WriterSystem:ublue-os/bazzite");
                await usb.WaitFor("WriterSystemContinue", element => element.IsEnabled, 10);
                // The page stands alone, without the stick step above it.
                foreach (string hidden in new[] { "WriterImageChoice", "WriterDriveChoice", "WriterContinue", "WriterMove", "WriterSystemSearch" })
                    Assert.Null(usb.Maybe(hidden));
                // The page's own Back is the only one.
                Assert.Null(usb.Maybe("ModeBack"));
                await Capture(usb, "usb-system", "WriterSystemContinue", await usb.Reach("WriterSystemBack", "WriterComputerChoice", "WriterSystemScreenshots", "WriterSystemContinue"));
                await usb.Press("WriterSystemBack");
                await usb.WaitFor("WriterSystemSearch");
                await usb.Press("WriterContinue");
                await usb.WaitFor("WriterErase");
                // Only the writer's own Back and Cancel show from here to the end of the write.
                Assert.Null(usb.Maybe("ModeBack"));
                await Capture(usb, "usb-confirm", "WriterErase", await usb.Reach("WriterBack", "WriterErase"));
                await usb.Press("WriterErase");
                double Done() => usb.Maybe("WriterProgressBar")?.Patterns.RangeValue.Pattern.Value.Value ?? 0;
                await usb.WaitFor("WriterProgressBar", _ => Done() > 0);
                double building = Done();
                Assert.Null(usb.Maybe("ModeBack"));
                await Capture(usb, "usb-building", "WriterCancel", await usb.Reach("WriterCancel"));
                await usb.WaitFor("WriterProgressBar", _ => Done() > building);
                await Capture(usb, "usb-writing", "WriterCancel", await usb.Reach("WriterCancel"));
                await usb.WaitFor("WriterResultTitle", element => element.Name.Length != 0);
                await usb.WaitFor("ModeBack");
                await Capture(usb, "usb-done", "WriterStartOver", await usb.Reach("WriterStartOver"));
            });
            await Scene("interrupted", async interrupted =>
            {
                await interrupted.WaitFor("InstallRecovery", element => element.Name.Length != 0);
                // The engine's actions for this attempt, and no others (#610).
                await interrupted.WaitFor("ResumeInstall", element => element.IsEnabled);
                await interrupted.WaitFor("RemoveLinux", element => element.IsEnabled);
                Assert.Null(interrupted.Maybe("TryAgain"));
                Assert.Null(interrupted.Maybe("RepairBoot"));
                // This shot shows the Details area open, with the engine status.
                await DetailsArea.OpenAsync(interrupted.Window);
                await interrupted.WaitFor("ConnectionStatus", element => element.Name == "Ready");
                await Capture(interrupted, "interrupted", "ReadConfiguration", await interrupted.Reach("ResumeInstall", "ReadInstallation", "RemoveLinux", "DisconnectEngine", "ReadConfiguration"));
            });
            await Scene("manage", async manage =>
            {
                await manage.WaitFor("ReadInstallation", element => element.IsEnabled);
                await manage.Press("ReadInstallation");
                await manage.WaitFor("ManageCardTitle");
                var reached = await manage.Reach("DeleteLinuxData", "GiveSpaceBack", "RestartIntoLinux", "Reinstall", "UninstallLinux", "CloseWindow");
                Assert.Null(manage.Maybe("ReadVMStatus"));
                await Capture(manage, "manage", "UninstallLinux", reached);
                await manage.Press("UninstallLinux");
                await manage.WaitFor("MaintenanceConfirmation");
                await Capture(manage, "manage-uninstall-confirm", "CloseButton", await manage.Reach("CloseButton"));
                Keyboard.Type(VirtualKeyShort.ESCAPE);
                await manage.WaitFor("ReadInstallation", element => element.IsEnabled);
            });
            await Scene("manage", linuxWindow: true, steps: async optedIn =>
            {
                await optedIn.WaitFor("ReadVMStatus", element => element.IsEnabled);
                await optedIn.Press("ReadVMStatus");
                await optedIn.WaitFor("VMTitle", element => element.Name.StartsWith("Linux is shut down", StringComparison.Ordinal));
                await Capture(optedIn, "linux-window", "StartLinuxAgain", await optedIn.Reach("StartLinuxAgain"));
            });
            await Scene("recovery", async recovery =>
            {
                await recovery.WaitFor("RecoveryTitle");
                await recovery.Press("ReadInstallation");
                await recovery.WaitFor("RecoveryBootState");
                var reached = await recovery.Reach("RemoveLinux", "KeepWindowsOnly", "RepairBoot");
                await Capture(recovery, "recovery", "RemoveLinux", reached);
                // Get Help shows the whole draft and does not send it.
                await recovery.Press("MaintenanceGetHelp");
                await recovery.WaitFor("HelpDraft", element => !element.Properties.IsOffscreen.ValueOrDefault, 10);
                Assert.False(string.IsNullOrEmpty(recovery.Find("HelpDraft").Patterns.Value.Pattern.Value.ValueOrDefault), "The Get Help draft is empty");
                await recovery.WaitFor("HelpOpen");
                await recovery.WaitFor("HelpSave");
                await Capture(recovery, "recovery-help", "HelpOpen", []);
                Keyboard.Type(VirtualKeyShort.ESCAPE);
            });
            using (HighContrast.On())
            {
                await Task.Delay(2000);
                await Scene("fresh", async contrast =>
                {
                    Assert.Equal("Palette: high-contrast", contrast.Find("ProductName").Properties.HelpText.ValueOrDefault);
                    await contrast.WaitFor("ModeNext");
                    await contrast.Press("ModeNext");
                    await contrast.WaitFor("ImageChoice0");
                    await Capture(contrast, "startup-high-contrast", "ImageChoice0", await contrast.Reach("ImageChoice0"));
                });
            }
        }
        finally
        {
            Directory.CreateDirectory(Output);
            File.WriteAllText(Path.Combine(Output, "gallery.json"), JsonSerializer.Serialize(new { source = "recorded fixtures (shell/Wootc.Shell.Gallery)", shots }, new JsonSerializerOptions { WriteIndented = true }));
        }
        string[] screens = ["startup", "system", "apps", "account", "review", "install-confirm", "progress", "done-mok-guide", "done", "done-restart-failed", "install-failed", "install-failed-help", "install-failed-report", "writer", "writer-untested", "usb-start", "usb-choose", "usb-own-image", "usb-this-computer", "usb-systems", "usb-systems-rows", "usb-system", "usb-confirm", "usb-building", "usb-writing", "usb-done", "interrupted", "manage", "manage-uninstall-confirm", "linux-window", "recovery", "recovery-help", "startup-high-contrast"];
        Assert.Equal(screens, shots.Select(shot => shot.Screen));
        foreach (var shot in shots) Assert.True(new FileInfo(Path.Combine(Output, shot.File)).Length > 0);
    }

    // Turns the Windows high-contrast setting on for one block and restores
    // the setting the runner had before.
    private sealed class HighContrast : IDisposable
    {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct HIGHCONTRAST { public int cbSize; public int dwFlags; public IntPtr lpszDefaultScheme; }
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool SystemParametersInfoW(int action, int size, ref HIGHCONTRAST value, int update);
        private const int GetHighContrast = 0x0042, SetHighContrast = 0x0043, On_ = 0x1, SendChange = 0x2;
        private readonly int previous;

        private HighContrast(int previous) => this.previous = previous;

        public static HighContrast On()
        {
            var current = new HIGHCONTRAST { cbSize = Marshal.SizeOf<HIGHCONTRAST>() };
            if (!SystemParametersInfoW(GetHighContrast, current.cbSize, ref current, 0)) throw new InvalidOperationException($"High contrast read failed: {Marshal.GetLastWin32Error()}");
            var wanted = new HIGHCONTRAST { cbSize = current.cbSize, dwFlags = current.dwFlags | On_ };
            if (!SystemParametersInfoW(SetHighContrast, wanted.cbSize, ref wanted, SendChange)) throw new InvalidOperationException($"High contrast could not be turned on: {Marshal.GetLastWin32Error()}");
            return new(current.dwFlags);
        }

        public void Dispose()
        {
            var restore = new HIGHCONTRAST { cbSize = Marshal.SizeOf<HIGHCONTRAST>(), dwFlags = previous };
            SystemParametersInfoW(SetHighContrast, restore.cbSize, ref restore, SendChange);
        }
    }
}
