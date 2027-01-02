using System.Text.Json;
using Microsoft.UI;
using Microsoft.UI.Composition.SystemBackdrops;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Automation.Peers;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Wootc.Shell.Engine;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Native;
using XamlImage = Microsoft.UI.Xaml.Controls.Image;

namespace Wootc.Shell;

public sealed partial class MainWindow : Window, IE2EDriveView
{
    private const string E2EEnvironmentProbeDirectory = @"C:\ProgramData\wootc-e2e-msix";
    private readonly StartupController controller;
    private readonly IBrandedEngineConnector connector;
    private readonly Branding brand;
    private InstallGate? installGate;
    private MaintenanceGate? maintenanceGate;
    private VMGate? vmGate;
    private string configurationBrandId = "";
    private IReadOnlyList<StepDefinition> configurationSteps = Array.Empty<StepDefinition>();
    private ConsumerConfiguration? configuration;
    private bool updatingConfiguration;
    // Why the last configuration read failed, for the window and the drive
    // report; null while a read is pending or after one succeeded.
    private string? configurationError;
    // The image and drive whose install space is being read, if any.
    private (string ImageRef, string Drive)? installSpaceRequested;
    private long configurationGeneration;
    private CancellationTokenSource? configurationRead;
    private bool closing;
    private readonly bool observeFixtureInput = Environment.GetEnvironmentVariable("WOOTC_NATIVE_PREVIEW_INPUT_OBSERVATION") == "1";
    private int passwordChanges, confirmationChanges;
    // E2E drive mode (WOOTC_E2E_DRIVE=1), the counterpart of the Wails
    // frontend's startE2EDrive. The engine answers the drive channel only when
    // its own environment enables it too.
    private readonly bool driveMode = Environment.GetEnvironmentVariable("WOOTC_E2E_DRIVE") == "1";
    // Opt-in step counts. The drive mode and the screen gallery never send.
    private readonly Funnel funnel;
    private bool settingFunnel;
    // The kind of account the window runs in, from its own token.
    private readonly WindowsAccount account = WindowsAccountProbe.Current();
    private E2EDriveLoop? drive;
    private DispatcherQueueTimer? driveTimer;
    private bool driveTicking, driveConnectRequested;
    // Refreshes the plan check's elapsed time once a second while it runs.
    private DispatcherQueueTimer? checkTimer;
    // The "Write a USB Installer" mode; its helper runs only once the mode is shown.
    private readonly MediaWriterFlow writer;
    // The helper the writer runs; "Move This Computer" reads listings with it.
    private IMediaHelper? mediaHelper;
    // The Bootables listings of the helper's `moves`; empty until it answers.
    private IReadOnlyList<HelperMove> moves = [];
    private Task? movesRead;
    private readonly CancellationTokenSource movesCancel = new();
    // Machine policy, read once at start. The shell only presents it; the
    // engine reads and enforces the same policy on its own.
    private readonly OrganizationPolicy policy;
    private readonly ModeDecision modes;
    // A migrate link's image, handed to each configuration read so the list
    // of systems opens on it. Null without a link.
    private readonly MigrateRequest? migrateLink;
    // The step the person went to with Next or Back; MigrateFlow.Page
    // decides which page shows.
    private MigratePage requestedPage;
    private MigratePage? shownPage;
    // The last key or pointer press on the page was in the Details area.
    private bool detailsInput;
    // The image on the done screen, and the one its MOK guide was built for.
    private ConfigurationImage? doneImage;
    private string? mokGuideImageId;
    private readonly Dictionary<string, BitmapImage> mokPictures = new(StringComparer.Ordinal);
    // The automatic startup read: once, when "Move This Computer" first shows.
    private Task? startupRead;
    private bool loaded;
    // The Continue screen read from install\logon-status.json without
    // elevation (ADR 0006). It only shows things; the engine's own read
    // replaces it once connected.
    private StartupSnapshot? logonRoute;
    private bool logonRouteRead;
    // Why Continue on that route did not go on (LogonStatusRoute.FailureOf).
    private string continueFailure = "";

    public MainWindow()
    {
        WriteE2EEnvironmentProbe();
        InitializeComponent();
        // Mica where Windows supports it (Windows 11). Older Windows keeps
        // the plain theme background; Mica is never a prerequisite.
        if (MicaController.IsSupported()) SystemBackdrop = new MicaBackdrop();
        // The content draws under a Windows 11 title bar of its own.
        ExtendsContentIntoTitleBar = true;
        SetTitleBar(AppTitleBar);
        PlaceWindow();
        ShowAppIcon();
        // A wheel turn that no scrolling control took scrolls the page, so
        // the wheel keeps working wherever the pointer is (#311).
        WindowRoot.AddHandler(UIElement.PointerWheelChangedEvent, new Microsoft.UI.Xaml.Input.PointerEventHandler(PageWheel), false);
        // Tab counts where it arrives (its key up), every other key where it is pressed.
        WindowRoot.AddHandler(UIElement.KeyDownEvent, new Microsoft.UI.Xaml.Input.KeyEventHandler((_, args) => detailsInput = InDetails(args.OriginalSource)), true);
        WindowRoot.AddHandler(UIElement.KeyUpEvent, new Microsoft.UI.Xaml.Input.KeyEventHandler((_, args) => { if (args.Key == Windows.System.VirtualKey.Tab) detailsInput = InDetails(args.OriginalSource); }), true);
        WindowRoot.AddHandler(UIElement.PointerPressedEvent, new Microsoft.UI.Xaml.Input.PointerEventHandler((_, args) => detailsInput = InDetails(args.OriginalSource)), true);
        AppsDisclosure.Text = ConsumerConfiguration.AppsDisclosure;
        PreviewStatus.Text = MigrateFlow.Intro;
        SystemIntro.Text = MigrateFlow.SystemIntro;
        FunnelPrompt.Title = FunnelText.Heading;
        FunnelPrompt.Message = FunnelText.Body;
        FunnelYesButton.Content = FunnelText.Yes;
        AutomationProperties.SetName(FunnelYesButton, FunnelText.Yes);
        FunnelNoButton.Content = FunnelText.No;
        AutomationProperties.SetName(FunnelNoButton, FunnelText.No);
        FunnelSwitch.Header = FunnelText.Switch;
        AutomationProperties.SetName(FunnelSwitch, FunnelText.Switch);
        FunnelSwitch.OnContent = FunnelText.SwitchSubtitle;
        FunnelSwitch.OffContent = FunnelText.SwitchSubtitle;
        ShowExperimentalSwitch.Header = MigrateFlow.ShowExperimental;
        AutomationProperties.SetName(ShowExperimentalSwitch, MigrateFlow.ShowExperimental);
        ExperimentalWarning.Title = MigrateFlow.ExperimentalWarningTitle;
        ExperimentalWarning.Message = MigrateFlow.ExperimentalWarning;
        AccountIntro.Text = MigrateFlow.AccountIntro;
        SwitchModeTry.Content = SwitchStrings.TryName;
        AutomationProperties.SetName(SwitchModeTry, SwitchStrings.TryName);
        SwitchModeKeep.Content = SwitchStrings.KeepName;
        AutomationProperties.SetName(SwitchModeKeep, SwitchStrings.KeepName);
        SwitchModeChoice.SelectedIndex = 0;
        LinuxReplaceWindows.Content = MigrateFlow.ReplaceWindowsChoice;
        AutomationProperties.SetName(LinuxReplaceWindows, MigrateFlow.ReplaceWindowsChoice);
        LinuxReplaceWindowsDetail.Text = MigrateFlow.ReplaceWindowsDetail;
        foreach (var (step, title, page) in new[] { (SystemStep, SystemTitle, MigratePage.System), (AppsStep, AppsTitle, MigratePage.Apps), (AccountStep, AccountTitle, MigratePage.Account), (ReviewStep, ReviewTitle, MigratePage.Review) })
        { step.Text = MigrateFlow.Step(page); title.Text = MigrateFlow.Title(page); }
        // No golden path has passed its gate (docs/support-matrix.md). A notice only.
        PathNotice.Text = $"{SwitchStrings.NotTested}. {SwitchStrings.PathUntestedWarning}";
        ModeChoice.Header = MigrateFlow.Title(MigratePage.Mode);
        AutomationProperties.SetName(ModeChoice, MigrateFlow.Title(MigratePage.Mode));
        foreach (var next in new[] { ModeNextButton, SystemNextButton, AppsNextButton, PrepareInstallButton }) next.Content = MigrateFlow.Next;
        foreach (var back in new[] { ModeBackButton, SystemBackButton, AppsBackButton, AccountBackButton, ReviewBackButton, ProgressBackButton }) back.Content = MigrateFlow.Back;
        RecheckButton.Content = MigrateFlow.CheckAgain;
        SystemWriteUsbButton.Content = MediaWriterText.WriteMode;
        ThisComputerHeading.Text = MediaWriterText.ForThisComputer;
        OtherComputerHeading.Text = MediaWriterText.ForOtherComputer;
        OtherComputerDetail.Text = MediaWriterText.OtherComputerDetail;
        OtherComputerButton.Content = MediaWriterText.WriteMode;
        // The writer offers the way back to the move, where the move is allowed.
        WriterView.ShowLogo = (logo, letter, listing) => ShowListLogo(logo, letter, new ConfigurationImage(listing.Id, listing.Name, "", "",
            false, "", false, "", false, Logo: listing.Logo, LogoDark: listing.LogoDark));
        WriterView.ReportRequested += WriterReport_Requested;
        WriterView.MoveRequested += () =>
        {
            ModeChoice.SelectedIndex = 0;
            ShowMode();
        };
        RebootLaterButton.Content = InstallProgressText.RebootLater;
        RebootNowButton.Content = InstallProgressText.RebootNow;
        RebootFailure.Title = InstallProgressText.RebootFailedTitle;
        // A focused engine action in the Details area scrolls into view, for
        // a keyboard user and for UI Automation focus alike.
        foreach (var action in new[] { ConnectButton, DisconnectButton, ConfigurationButton })
            action.GotFocus += (_, _) => action.StartBringIntoView(new BringIntoViewOptions { AnimationDesired = false });
        // Back of a failed install gets focus in the same turn that shows it
        // and rebuilds the notes above it: scroll after the layout.
        ProgressBackButton.GotFocus += (_, _) => DispatcherQueue.TryEnqueue(DispatcherQueuePriority.Low, () =>
        {
            if (!closing && ProgressBackButton.FocusState != FocusState.Unfocused) ProgressBackButton.StartBringIntoView(new BringIntoViewOptions { AnimationDesired = false });
        });
        if (observeFixtureInput)
        {
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(LinuxPassword,"InputChangeSequence:0");
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(LinuxPasswordConfirmation,"InputChangeSequence:0");
        }
        // Local branding is available before any elevation or engine connection.
        string path = Path.Combine(AppContext.BaseDirectory, "Branding", "brand.json");
        string brandJson = File.ReadAllText(path);
        brand = JsonSerializer.Deserialize<Branding>(brandJson)
            ?? throw new InvalidDataException("Preview branding is missing");
        if (string.IsNullOrWhiteSpace(brand.ProductName) || string.IsNullOrWhiteSpace(brand.Name))
            throw new InvalidDataException("Preview branding has no product or distribution identity");
        WindowsReturnStatus.Visibility = OperatingSystem.IsWindows() ? Visibility.Visible : Visibility.Collapsed;
        Title = brand.ProductName;
        ProductName.Text = brand.ProductName;
        // Windows names the window by what its title bar shows, so the title
        // bar carries the whole window title.
        AppTitleBar.Title = Title;
        ApplyBrand(brand, BrandTheme.From(brand));
        ShowIdentity(null);
        // A switch between light and dark picks the other logo and shade.
        lookTheme = BrandRoot.ActualTheme;
        BrandRoot.ActualThemeChanged += (_, _) => { if (!refreshingTheme && BrandRoot.ActualTheme != lookTheme) RefreshImageLook(); };
        policy = RegistryPolicySource.ReadMachinePolicy(OrganizationPolicy.PolicyKey(brandJson));
        // The writer's list and links reach systems from outside the catalog;
        // policy or brand can limit that choice.
        funnel = CreateFunnel();
        writer = CreateWriter(ChoiceRefusals.For(policy, brand));
        FunnelWatch.Writer(funnel, writer);
        writer.Changed += () => DispatcherQueue.TryEnqueue(() =>
        {
            if (!closing && !MigrateShown) Show(ModeBackButton, requestedPage != MigratePage.Mode && writer.OffersLeave);
        });
        // A tunaos-media-writer:// link (the setup registers the scheme and
        // passes the link as the only argument) or --target/--migrate opens
        // its mode, unless policy turns that mode off. A build link opens the
        // writer; a migrate link opens "Move This Computer" on its system once the
        // list of systems has loaded.
        modes = ModeDecision.Decide(policy, LaunchLink.FromArguments(Environment.GetCommandLineArgs().Skip(1).ToArray()));
        migrateLink = modes.Launch?.Migrate;
        requestedPage = MigrateFlow.First(modeChosen: driveMode || modes.Launch is { Refusal: null });
#if NATIVE_GALLERY
        // Screen gallery build: recorded engine answers, no engine process.
        connector = Wootc.Shell.Gallery.GalleryConnector.FromEnvironment(AppContext.BaseDirectory);
        Title += " — Screen gallery (recorded fixtures)";
        AppTitleBar.Title = Title;
#else
        connector = new NativeEngineConnector(AppContext.BaseDirectory, diagnostic =>
            DispatcherQueue.TryEnqueue(() => { if (!closing && diagnostic.IsCurrent()) Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(ConnectionStatus, diagnostic.Projection); }));
#endif
        controller = new StartupController(brand, connector);
        InstallButton.Content = InstallDisclosure.ActionLabel(brand) + "…";
        ReviewSaveRecoverySheetButton.Content = RecoverySheet.Button;
        ReviewRecoverySheetHint.Text = RecoverySheet.Hint;
        ShowPolicy();
        ModeChoice.SelectedIndex = modes.Initial == ShellMode.Write ? 1 : 0;
        ModeChoice.SelectionChanged += (_, _) => ShowMode();
        if (modes.Launch?.Request is not null) writer.OpenLink(modes.Launch);
        ShowMode();
        // The startup read starts once the window shows, so the Windows
        // permission prompt never comes before the window.
        RootScroll.Loaded += (_, _) => { loaded = true; ShowMode(); };
        funnel.Launch();
#if !NATIVE_GALLERY
        if (driveMode) StartDrive();
#endif
        // Closing the window disconnects both sessions; the engine treats that
        // as a cancellation request for any running install.
        Closed += async (_, _) => { closing=true; writer.Cancel(); movesCancel.Cancel(); driveTimer?.Stop(); checkTimer?.Stop(); InvalidateConfigurationRead(); if (installGate is not null) await installGate.DisposeAsync(); if (maintenanceGate is not null) await maintenanceGate.DisposeAsync(); if (vmGate is not null) await vmGate.DisposeAsync(); await controller.DisposeAsync(); };
    }

    private static void WriteE2EEnvironmentProbe()
    {
        string request = Path.Combine(E2EEnvironmentProbeDirectory, "shell-environment.request");
        if (!File.Exists(request)) return;

        string drive = Environment.GetEnvironmentVariable("WOOTC_E2E_DRIVE") ?? "<unset>";
        string preload = Environment.GetEnvironmentVariable("WOOTC_PRELOAD") ?? "<unset>";
        try
        {
            File.WriteAllText(Path.Combine(E2EEnvironmentProbeDirectory, "shell-environment.txt"),
                $"shell-env: WOOTC_E2E_DRIVE={drive} WOOTC_PRELOAD={preload}");
            File.Delete(request);
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            System.Diagnostics.Trace.WriteLine($"MSIX E2E environment probe could not be written: {exception}");
        }
    }

    private Funnel CreateFunnel()
    {
#if NATIVE_GALLERY
        // A temporary choice, "no" unless WOOTC_NATIVE_GALLERY_FUNNEL=ask, which
        // leaves none so that the prompt shows. Requests go to a file, never out.
        string folder = Path.Combine(Path.GetTempPath(), "Escape Hatch screen gallery");
        string choice = Path.Combine(folder, "funnel");
        string sent = Path.Combine(folder, "funnel-sent");
        Directory.CreateDirectory(folder);
        if (Environment.GetEnvironmentVariable("WOOTC_NATIVE_GALLERY_FUNNEL") == "ask") File.Delete(choice);
        else File.WriteAllText(choice, "no\n");
        File.WriteAllText(sent, "");
        return new Funnel(choice, new Wootc.Shell.Gallery.GalleryFunnelTransport(sent));
#else
        return driveMode ? Funnel.Unavailable : Funnel.Live();
#endif
    }

    private void ShowFunnel()
    {
        settingFunnel = true;
        try
        {
            FunnelSwitch.Visibility = funnel.Available ? Visibility.Visible : Visibility.Collapsed;
            FunnelSwitch.IsOn = funnel.Enabled;
            FunnelPrompt.IsOpen = funnel.ShouldAsk;
        }
        finally { settingFunnel = false; }
    }

    private void AnswerFunnel(Action answer)
    {
        answer();
        FunnelPrompt.IsOpen = false;
        ShowFunnel();
        FunnelNotSaved.Message = funnel.Enabled ? (funnel.AsksAgain ? FunnelText.YesNotSaved : FunnelText.YesNotSavedOff) : funnel.StaleConsent ? FunnelText.NotSaved : FunnelText.NotSavedAsked;
        FunnelNotSaved.IsOpen = funnel.Unsaved;
    }

    private void FunnelYes_Click(object sender, RoutedEventArgs args) => AnswerFunnel(() => FunnelAnswers.Answer(funnel, true));
    private void FunnelNo_Click(object sender, RoutedEventArgs args) => AnswerFunnel(() => FunnelAnswers.Answer(funnel, false));

    // Closing the question means no.
    private void FunnelPrompt_Closed(InfoBar sender, InfoBarClosedEventArgs args)
    {
        if (!settingFunnel && funnel.ShouldAsk) AnswerFunnel(() => FunnelAnswers.Dismiss(funnel));
    }

    private void FunnelSwitch_Toggled(object sender, RoutedEventArgs args)
    {
        if (settingFunnel || FunnelSwitch.IsOn == funnel.Enabled) return;
        AnswerFunnel(() => FunnelAnswers.Toggle(funnel, FunnelSwitch.IsOn));
    }

    // The helper and its write-medium engine sit beside the shell; staged
    // images and the helper's event files go to the user's cache.
    private MediaWriterFlow CreateWriter(ChoiceRefusals refusals)
    {
        string cache = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Escape Hatch");
#if NATIVE_GALLERY
        // The gallery has no helper: a recorded catalog and recorded USB sticks,
        // and a job only replays progress. Its own cache folder keeps it away
        // from a staged image of the real app.
        cache = Path.Combine(Path.GetTempPath(), "Escape Hatch screen gallery");
        var helper = new Wootc.Shell.Gallery.GalleryMediaHelper();
#else
        var helper = new MediaHelperClient(Path.Combine(AppContext.BaseDirectory, MediaHelperClient.HelperFileName), new SystemHelperProcessLauncher(), Path.Combine(cache, "runs"));
#endif
        mediaHelper = helper;
        return new MediaWriterFlow(helper, cache, MediaWriterFlow.HostPlatform(), refusals.Bootables, refusals.Systems);
    }

    // "Move This Computer" is the selected mode, on the mode page and after it.
    private bool MigrateShown => modes.Initial != ShellMode.TurnedOff && ModeChoice.SelectedIndex != 1;

    private void ShowMode()
    {
        bool turnedOff = modes.Initial == ShellMode.TurnedOff;
        bool write = !turnedOff && ModeChoice.SelectedIndex == 1;
        MigratePanel.Visibility = turnedOff || write ? Visibility.Collapsed : Visibility.Visible;
        // The writer has its own page, after Next on the mode page.
        bool writing = write && requestedPage != MigratePage.Mode;
        WriterView.Visibility = writing ? Visibility.Visible : Visibility.Collapsed;
        WriterView.OfferMove(modes.MigrateAvailable);
        if (writing) WriterView.Start(writer);
        stickIdentity = writing;
        RenderIdentity();
        // The status reads by itself; the person does not start it.
        // A standard account first reads that an administrator's password is
        // needed, then starts the read with Check this PC.
        ReadLogonRoute();
        if (loaded && MigrateShown && modes.MigrateAvailable && logonRoute is null && WindowsAccountText.ReadsWhenOpened(account, driveMode)) _ = EnsureStartupReadAsync();
        RenderPage();
    }

    // A standard account's logon reopen: read the protected status file
    // without elevation. A missing, unreadable or malformed file leaves
    // logonRoute null, which is today's flow.
    private void ReadLogonRoute()
    {
        if (!loaded || logonRouteRead || account != WindowsAccount.Standard || driveMode) return;
        logonRouteRead = true;
        try
        {
            logonRoute = LogonStatusRoute.Read(ProtectedLogonStatus.CandidatePaths(), ProtectedLogonStatus.Read);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { logonRoute = null; }
        ShowFoundInstallation(logonRoute is not null);
    }

    // The manage page opens by itself, unless the person picked the writer.
    private void ShowFoundInstallation(bool found)
    {
        if (MigrateShown) requestedPage = MigrateFlow.AfterRead(requestedPage, found);
    }

    private Task EnsureStartupReadAsync() => startupRead ??= ConnectAsync();

    // A mode that policy turns off stays on screen, disabled, with the reason.
    // With both off, the window says the organization turned off the app.
    private void ShowPolicy()
    {
        ShowModeChoice(MigrateModeChoice, MediaWriterText.MigrateMode, MediaWriterText.MigrateModeDetail, modes.MigrateAvailable);
        ShowModeChoice(WriteModeChoice, MediaWriterText.WriteMode, MediaWriterText.WriteModeDetail, modes.WriteAvailable);
        PolicyNotice.Message = PolicyText.Managed;
        PolicyNotice.IsOpen = policy.IsManaged;
        PolicyLinkRefusal.Message = modes.LinkRefusal;
        PolicyLinkRefusal.IsOpen = modes.LinkRefusal.Length != 0;
        bool turnedOff = modes.Initial == ShellMode.TurnedOff;
        PolicyTurnedOff.Text = turnedOff ? PolicyText.AppTurnedOff(brand.ProductName) : "";
        PolicyTurnedOff.Visibility = turnedOff ? Visibility.Visible : Visibility.Collapsed;
    }

    private void ShowModeChoice(RadioButton choice, string label, string detail, bool available)
    {
        choice.IsEnabled = available;
        var second = new TextBlock { Text = available ? detail : PolicyText.TurnedOff, TextWrapping = TextWrapping.Wrap };
        // A disabled choice keeps the disabled text colour of the control.
        if (available) second.Style = (Style)RootScroll.Resources["SecondaryBodyTextBlockStyle"];
        var content = new StackPanel { Spacing = 2 };
        content.Children.Add(new TextBlock { Text = label, TextWrapping = TextWrapping.Wrap });
        content.Children.Add(second);
        choice.Content = content;
        AutomationProperties.SetName(choice, $"{label}. {second.Text}");
    }

    // The first size fits the card at the display's scale (WindowPlacement),
    // centred in the work area, so the window opens without wide empty space.
    private void PlaceWindow()
    {
        try
        {
            var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(this);
            uint dpi = GetDpiForWindow(hwnd);
            var area = Microsoft.UI.Windowing.DisplayArea.GetFromWindowId(AppWindow.Id, Microsoft.UI.Windowing.DisplayAreaFallback.Nearest).WorkArea;
            var place = WindowPlacement.Initial(dpi == 0 ? 1 : dpi / 96.0, area.X, area.Y, area.Width, area.Height);
            AppWindow.MoveAndResize(new Windows.Graphics.RectInt32(place.X, place.Y, place.Width, place.Height));
        }
        catch (Exception) { /* Windows keeps its own size. */ }
    }

    [System.Runtime.InteropServices.DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr hwnd);

    // The app's icon on the taskbar, in Alt+Tab and in the title bar.
    private void ShowAppIcon()
    {
        string icon = Path.Combine(AppContext.BaseDirectory, "Branding", "AppIcon.ico");
        if (!File.Exists(icon)) return;
        try
        {
            AppWindow.SetIcon(icon);
            AppTitleBar.IconSource = new ImageIconSource { ImageSource = new BitmapImage(new Uri(icon)) };
        }
        catch (Exception) { /* The window keeps the default icon. */ }
    }

    private void PageWheel(object sender, Microsoft.UI.Xaml.Input.PointerRoutedEventArgs args)
    {
        var point = args.GetCurrentPoint(RootScroll);
        if (point.Properties.IsHorizontalMouseWheel || RootScroll.ScrollableHeight <= 0) return;
        double offset = Math.Clamp(RootScroll.VerticalOffset - point.Properties.MouseWheelDelta, 0, RootScroll.ScrollableHeight);
        if (offset == RootScroll.VerticalOffset) return;
        RootScroll.ChangeView(null, offset, null, true);
        args.Handled = true;
    }

    // Local, validated brand assets render before any elevation request and
    // stay visible after a refusal. High contrast keeps the system palette.
    private void ApplyBrand(Branding brand, BrandTheme theme)
    {
        string palette = "system";
        if (new Windows.UI.ViewManagement.AccessibilitySettings().HighContrast) palette = "high-contrast";
        // A vendor-neutral brand keeps the person's own Windows accent colour.
        else if (theme.HasPalette && !BrandIdentity.IsVendorNeutral(brand))
        {
            ApplyPalette(theme);
            palette = "brand";
        }
        AutomationProperties.SetHelpText(ProductName, $"Palette: {palette}");
        // A vendor-neutral brand wears no distribution's mark (BrandIdentity).
        if (BrandIdentity.IsVendorNeutral(brand))
        {
            SystemMark.Visibility = Visibility.Visible;
            return;
        }
        string logo = Path.Combine(AppContext.BaseDirectory, "Branding", "logo.svg");
        if (File.Exists(logo))
        {
            AutomationProperties.SetName(BrandLogo, $"{brand.Name} logo");
            AutomationProperties.SetHelpText(BrandLogo, "Brand logo loading");
            BrandLogo.Visibility = Visibility.Visible;
            _ = LoadLogoAsync(logo);
        }
        else if (!string.IsNullOrWhiteSpace(brand.LogoEmoji))
        {
            BrandEmoji.Text = brand.LogoEmoji;
            AutomationProperties.SetName(BrandEmoji, brand.LogoEmoji);
            BrandEmoji.Visibility = Visibility.Visible;
        }
    }

    private async Task LoadLogoAsync(string path)
    {
        try
        {
            var source = new SvgImageSource { RasterizePixelHeight = 112 };
            using var stream = File.OpenRead(path);
            var status = await source.SetSourceAsync(stream.AsRandomAccessStream());
            if (status != SvgImageSourceLoadStatus.Success) throw new InvalidDataException($"SVG status {status}");
            BrandLogo.Source = source;
            AutomationProperties.SetHelpText(BrandLogo, "Brand logo loaded");
        }
        catch (Exception error)
        {
            // The product and distribution names remain; never fetch a fallback.
            BrandLogo.Visibility = Visibility.Collapsed;
            AutomationProperties.SetHelpText(BrandLogo, $"Brand logo failed: {error.GetType().Name}");
        }
    }

    // The header and the title bar follow the picked system for a
    // vendor-neutral brand; a vendor's own build keeps its name.
    // On the USB writer's screens the header is about the stick, not the
    // system picked for a move, which comes back when the person leaves.
    private ConfigurationImage? pickedForMove;
    private ConfigurationImage? identityShown;
    private bool? identityForStick;
    private bool stickIdentity;
    private void ShowIdentity(ConfigurationImage? picked)
    {
        pickedForMove = picked;
        RenderIdentity();
    }

    private void RenderIdentity()
    {
        var picked = stickIdentity ? null : pickedForMove;
        if (identityForStick == stickIdentity && Equals(identityShown, picked)) return;
        identityForStick = stickIdentity;
        identityShown = picked;
        DistributionName.Text = BrandIdentity.Subtitle(brand, picked, stickIdentity);
        AppTitleBar.Subtitle = BrandIdentity.TitleBarSubtitle(brand, picked, stickIdentity);
        if (!BrandIdentity.IsVendorNeutral(brand)) return;
        string letter = picked is null ? "" : BrandIdentity.Monogram(picked);
        SystemMarkLetter.Text = letter;
        SystemMarkLetter.Visibility = letter.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        // The mark is decoration: DistributionName already says the name.
        SystemMarkGlyph.Visibility = letter.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        ApplyImageAccent(picked);
        ShowMarkLogo(picked);
    }

    // The picked system's official logo in the header mark, on a plain card
    // surface so its own colours show. Until it loads, or if it fails, the
    // mark keeps the monogram on the accent.
    private void ShowMarkLogo(ConfigurationImage? picked)
    {
        SystemMarkLogo.Source = null;
        SystemMarkLogo.Visibility = Visibility.Collapsed;
        SystemMarkSurface.Visibility = Visibility.Collapsed;
        if (picked is null || highContrast) return;
        _ = ShowLogoAsync(SystemMarkLogo, picked, 112, () =>
        {
            if (!ReferenceEquals(identityShown, picked)) return false;
            SystemMarkSurface.Visibility = Visibility.Visible;
            SystemMarkLetter.Visibility = Visibility.Collapsed;
            return true;
        });
    }

    // Official logos come straight from the links in the Bootables listings.
    // Nothing is bundled or kept on disk; one download per link per run.
    private static readonly HttpClient LogoClient = new(new HttpClientHandler { AllowAutoRedirect = false }) { Timeout = TimeSpan.FromSeconds(15) };
    private readonly Dictionary<Uri, Task<byte[]?>> logoBodies = new();

    private Task<byte[]?> LogoBodyAsync(Uri logo)
    {
        if (!logoBodies.TryGetValue(logo, out var body)) logoBodies[logo] = body = DownloadLogoAsync(logo);
        return body;
    }

    private static async Task<byte[]?> DownloadLogoAsync(Uri logo)
    {
        try
        {
            using var response = await LogoClient.GetAsync(logo, HttpCompletionOption.ResponseHeadersRead);
            if (!response.IsSuccessStatusCode || response.Content.Headers.ContentLength > ImageLook.MaximumLogoBytes) return null;
            await using var stream = await response.Content.ReadAsStreamAsync();
            using var copy = new MemoryStream();
            var buffer = new byte[16384];
            for (int read; (read = await stream.ReadAsync(buffer)) > 0;)
            {
                if (copy.Length + read > ImageLook.MaximumLogoBytes) return null;
                copy.Write(buffer, 0, read);
            }
            var body = copy.ToArray();
            return ImageLook.LooksLikeLogo(logo, body) ? body : null;
        }
        catch (Exception) { return null; }
    }

    // Loads the system's logo for the current theme into target. shown runs
    // once the logo is ready and says whether target still wants it; on any
    // failure nothing changes, so the letter tile stays.
    private async Task ShowLogoAsync(XamlImage target, ConfigurationImage image, int pixelHeight, Func<bool> shown)
    {
        if (ImageLook.LogoFor(image, BrandRoot.ActualTheme == ElementTheme.Dark) is not { } logo) return;
        target.Tag = logo;
        var body = await LogoBodyAsync(logo);
        if (body is null || !Equals(target.Tag, logo)) return;
        try
        {
            ImageSource source;
            using var stream = new MemoryStream(body).AsRandomAccessStream();
            if (ImageLook.IsSvg(logo))
            {
                var svg = new SvgImageSource { RasterizePixelHeight = pixelHeight };
                if (await svg.SetSourceAsync(stream) != SvgImageSourceLoadStatus.Success) return;
                source = svg;
            }
            else
            {
                var bitmap = new BitmapImage { DecodePixelHeight = pixelHeight };
                await bitmap.SetSourceAsync(stream);
                source = bitmap;
            }
            if (!Equals(target.Tag, logo) || !shown()) return;
            target.Source = source;
            target.Visibility = Visibility.Visible;
        }
        catch (Exception) { /* The letter tile stays. */ }
    }

    // A vendor-neutral window takes its accent from the picked system's brand
    // colour, shaded for the theme so labels stay readable (ImageLook), and
    // keeps the person's Windows accent when the system has none. High
    // contrast keeps the system palette.
    private static readonly string[] AccentFillKeys = { "AccentButtonBackground", "AccentButtonBorderBrush", "AccentFillColorDefaultBrush" };
    private static readonly string[] AccentPointerOverKeys = { "AccentButtonBackgroundPointerOver", "AccentButtonBorderBrushPointerOver", "AccentFillColorSecondaryBrush" };
    private static readonly string[] AccentPressedKeys = { "AccentButtonBackgroundPressed", "AccentButtonBorderBrushPressed", "AccentFillColorTertiaryBrush" };
    private static readonly string[] AccentLabelKeys = { "AccentButtonForeground", "AccentButtonForegroundPointerOver", "AccentButtonForegroundPressed", "TextOnAccentFillColorPrimaryBrush" };
    private bool refreshingTheme;
    // The theme the accent and logos were last chosen for. The switch in
    // RefreshThemeResources ends on the same theme, so it never refreshes again.
    private ElementTheme lookTheme;

    private void ApplyImageAccent(ConfigurationImage? picked)
    {
        if (!BrandIdentity.IsVendorNeutral(brand) || highContrast) return;
        var color = ImageLook.ColorOf(picked);
        var keys = AccentFillKeys.Concat(AccentPointerOverKeys).Concat(AccentPressedKeys).Concat(AccentLabelKeys);
        if (color is null)
        {
            bool had = false;
            foreach (string key in keys) had |= BrandRoot.Resources.Remove(key);
            AutomationProperties.SetHelpText(ProductName, "Palette: system");
            if (had) RefreshThemeResources();
            return;
        }
        static SolidColorBrush Brush(BrandColor c) => new(ColorHelper.FromArgb(255, c.R, c.G, c.B));
        var accent = ImageLook.AccentFor(color.Value, BrandRoot.ActualTheme == ElementTheme.Dark);
        foreach (string key in AccentFillKeys) BrandRoot.Resources[key] = Brush(accent.Fill);
        foreach (string key in AccentPointerOverKeys) BrandRoot.Resources[key] = Brush(accent.PointerOver);
        foreach (string key in AccentPressedKeys) BrandRoot.Resources[key] = Brush(accent.Pressed);
        foreach (string key in AccentLabelKeys) BrandRoot.Resources[key] = Brush(accent.Label);
        AutomationProperties.SetHelpText(ProductName, "Palette: image");
        RefreshThemeResources();
    }

    // Controls read theme resources when they are drawn. Asking BrandRoot for
    // the other theme and back makes them read the new accent now.
    private void RefreshThemeResources()
    {
        refreshingTheme = true;
        try
        {
            var requested = BrandRoot.RequestedTheme;
            BrandRoot.RequestedTheme = BrandRoot.ActualTheme == ElementTheme.Dark ? ElementTheme.Light : ElementTheme.Dark;
            BrandRoot.RequestedTheme = requested;
        }
        finally { refreshingTheme = false; }
    }

    private readonly List<(XamlImage Logo, TextBlock Letter, ConfigurationImage Image)> listLogos = new();

    private void RefreshImageLook()
    {
        lookTheme = BrandRoot.ActualTheme;
        if (!BrandIdentity.IsVendorNeutral(brand)) return;
        ApplyImageAccent(identityShown);
        ShowMarkLogo(identityShown);
        foreach (var (logo, letter, image) in listLogos) ShowListLogo(logo, letter, image);
    }

    private void ShowListLogo(XamlImage logo, TextBlock letter, ConfigurationImage image)
    {
        logo.Source = null;
        // A download still running is for what was shown before.
        logo.Tag = null;
        logo.Visibility = Visibility.Collapsed;
        letter.Visibility = Visibility.Visible;
        if (highContrast) return;
        _ = ShowLogoAsync(logo, image, 64, () => { letter.Visibility = Visibility.Collapsed; return true; });
    }

    private void ApplyPalette(BrandTheme theme)
    {
        static SolidColorBrush Brush(BrandColor color) => new(ColorHelper.FromArgb(255, color.R, color.G, color.B));
        if (theme.Background is { } background)
        {
            BrandRoot.RequestedTheme = theme.Ground == BrandGround.Dark ? ElementTheme.Dark : ElementTheme.Light;
            BrandRoot.Background = Brush(background);
            BrandCard.Background = Brush(theme.Card!.Value);
            var text = Brush(theme.Text!.Value);
            foreach (var block in new[] { ProductName, DistributionName, PolicyTurnedOff, PreviewStatus, StatusTitle, StatusBody,
                SystemStep, SystemTitle, SystemIntro, SystemProblem, AppsStep, AppsTitle, AccountStep, AccountTitle, AccountIntro, SwitchModeDetail, LinuxReplaceWindowsDetail, InstallBlockedReason, ReviewStep, ReviewTitle, InstallGateStatus,
                ManageNote, InstallRecoveryText, ConnectionStatus, StartupRouteText, StartupObservations })
                block.Foreground = text;
        }
        if (theme.Accent is { } accent)
        {
            // Lightweight styling: these keys feed AccentButtonStyle's states
            // for every accent button (Next, Install, Restart now) in the card.
            var fill = Brush(accent);
            var label = Brush(theme.AccentText!.Value);
            foreach (string key in new[] { "AccentButtonBackground", "AccentButtonBackgroundPointerOver", "AccentButtonBackgroundPressed", "AccentButtonBorderBrush", "AccentButtonBorderBrushPointerOver", "AccentButtonBorderBrushPressed" })
                BrandRoot.Resources[key] = fill;
            foreach (string key in new[] { "AccentButtonForeground", "AccentButtonForegroundPointerOver", "AccentButtonForegroundPressed" })
                BrandRoot.Resources[key] = label;
        }
    }

    private async void Connect_Click(object sender, RoutedEventArgs args) => await ConnectAsync();

    // One elevation, the startup read, then for a new installation the list
    // of systems: the same calls, in the same order, as the clicks on Read
    // startup status and Read Linux configuration.
    private async Task ConnectAsync()
    {
        EnableAction(ConnectButton, false);
        ConnectionStatus.Text = "Requesting administrator permission";
        var requesting = controller.RequestPermissionAsync();
        RenderPage();
        await requesting;
        ShowFoundInstallation(controller.Connection == ConnectionState.Ready && controller.Route != StartupRoute.Assessment);
        UpdateConnection();
        if (controller.Connection == ConnectionState.Ready && controller.Route == StartupRoute.Assessment && configuration is null && configurationRead is null)
            await ReadConfigurationAsync();
    }

    private async void StatusRetry_Click(object sender, RoutedEventArgs args)
    {
        var retry = MigrateFlow.Status(controller.Connection, controller.Problem, configurationError is not null, account).Retry;
        if (retry == MigrateRetry.Connect) await ConnectAsync();
        else if (retry == MigrateRetry.ReadConfiguration) await ReadConfigurationAsync();
    }

    private async void Disconnect_Click(object sender, RoutedEventArgs args)
    {
        EnableAction(DisconnectButton, false);
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(DisconnectButton, $"ConfigurationReadPending:{configurationRead is not null}");
        InvalidateConfigurationRead();
        EnableAction(ConfigurationButton, false);
        ConnectionStatus.Text = "Disconnecting engine";
        ClearConfiguration();
        // An open maintenance session holds no grant the user has confirmed;
        // it closes with the engine connection.
        if (maintenanceGate is { } maintenance) { maintenanceGate = null; await maintenance.DisposeAsync(); }
        // The engine stops a Linux window this session started when it closes.
        if (vmGate is { } vm) { vmGate = null; await vm.DisposeAsync(); }
        try { await controller.DisposeAsync(); }
        catch (Exception error) { ConnectionStatus.Text = $"Disconnect pending: {error.Message}"; }
        UpdateConnection();
    }

    private async void Configuration_Click(object sender, RoutedEventArgs args) => await ReadConfigurationAsync();

    private async Task ReadConfigurationAsync()
    {
        EnableAction(ConfigurationButton, false);
        using var read = new CancellationTokenSource();
        configurationRead = read;
        long generation = ++configurationGeneration;
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(ConfigurationButton, $"ConfigurationGeneration:{generation}; State:pending");
        long flushedRequest = 0;
        configurationError = null;
        // Beside the engine's read: neither waits for the other.
        if (moves.Count == 0 && movesRead is not { IsCompleted: false }) movesRead = ReadMovesAsync();
        RenderPage();
        try
        {
            var snapshot = await controller.ReadConfigurationAsync(read.Token, id =>
            {
                Interlocked.Exchange(ref flushedRequest, id);
                DispatcherQueue.TryEnqueue(() =>
                {
                    if (generation == configurationGeneration && ReferenceEquals(configurationRead, read))
                        Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(ConfigurationButton, $"ConfigurationGeneration:{generation}; Request:{id}; State:pending");
                });
            });
            if (generation != configurationGeneration || controller.Connection != ConnectionState.Ready) return;
            var observed = new ConsumerConfiguration(snapshot.BrandId);
            configurationBrandId = snapshot.BrandId;
            configurationSteps = snapshot.Steps.ToArray();
            observed.ApplyCatalogue(ConfigurationProjection.ToCatalogue(snapshot));
            observed.ApplyOrganizationPolicy(policy);
            if (migrateLink is { } link) observed.SetMigrateLink(link);
            updatingConfiguration = true;
            configuration = observed;
            // The list waits behind the mode page until Next.
            if (requestedPage != MigratePage.Mode) requestedPage = MigratePage.System;
            // The engine's snapshot offers only the images policy allows; a
            // DefaultImage it offers starts selected. A migrate link it does
            // not offer is refused here, visibly, and selects nothing.
            ShowImages(observed);
            if (observed.LinkNotice.Length != 0)
            {
                PolicyLinkRefusal.Message = observed.LinkNotice;
                PolicyLinkRefusal.IsOpen = true;
            }
            ShowStorage(observed);
            LinuxDiskSize.Value = observed.DiskSizeGb;
            // A size the organization fixed replaces the size control.
            LinuxDiskSize.Visibility = observed.FixedDiskSizeGb is null ? Visibility.Visible : Visibility.Collapsed;
            FixedDiskSizeText.Text = observed.FixedDiskSizeGb is int fixedGb ? PolicyText.FixedDiskSize(fixedGb) : "";
            FixedDiskSizeText.Visibility = observed.FixedDiskSizeGb is null ? Visibility.Collapsed : Visibility.Visible;
            LinuxEncryption.SelectedItem = LinuxEncryption.Items.OfType<Microsoft.UI.Xaml.Controls.ComboBoxItem>().Single(item => (string)item.Tag == observed.Encryption);
            LinuxWindowsLook.IsChecked = observed.WindowsLook;
            LinuxReplaceWindows.IsChecked = false;
            SwitchModeChoice.SelectedIndex = 0;
            RenderApps(observed);
            ConfigurationObservation.Text = $"Catalogue: {snapshot.CatalogueSource}; channel: {snapshot.Policy.Channel}; storage: {snapshot.StorageStatus}; installation authorization: unavailable";
            ConfigurationObservation.Visibility = Visibility.Visible;
        }
        // The reason is shown, not swallowed: probe 44863395935 stopped on
        // this text with nothing to say which step of the read failed.
        catch (Exception error)
        {
            if (generation == configurationGeneration)
            {
                ClearConfiguration();
                configurationError = ConfigurationFailure(error);
                ConfigurationObservation.Text = configurationError;
                ConfigurationObservation.Visibility = Visibility.Visible;
            }
        }
        finally
        {
            if (ReferenceEquals(configurationRead, read)) configurationRead = null;
            if (generation == configurationGeneration) { updatingConfiguration = false; ConfigurationButton.IsEnabled = controller.Connection == ConnectionState.Ready; Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(ConfigurationButton, $"ConfigurationGeneration:{generation}; Request:{Interlocked.Read(ref flushedRequest)}; State:completed"); }
        }
        if (generation == configurationGeneration) RefreshConfiguration();
        RenderPage();
    }

    // The Bootables names, logos and Preview marks for the Move list. Without
    // them the list stays as the engine gave it; the next read asks again.
    private async Task ReadMovesAsync()
    {
        moves = await MoveListings.ReadAsync(mediaHelper!, movesCancel.Token);
        if (!closing) RenderPage();
    }

    // Takes the listings into the list, the header and the pages that follow.
    // The rows change in place, so the selection, the focus and the scroll
    // position stay, and nothing of the plan is read again.
    private void ShowMoves()
    {
        if (configuration is null) return;
        string blocked = configuration.InstallationBlockedReason;
        if (!configuration.ApplyMoves(moves)) return;
        listLogos.Clear();
        int index = 0;
        foreach (var item in ImageChoice.Items.OfType<ListViewItem>())
        {
            string id = ((ConfigurationImage)item.Tag).Id;
            ShowImage(configuration, item, configuration.Images.Single(image => image.Id == id), index++);
        }
        if (pickedForMove is not null) ShowIdentity(configuration.SelectedImage);
        // Text that names the system. A drive directive's own refusal stays.
        if (InstallBlockedReason.Text == blocked) InstallBlockedReason.Text = configuration.InstallationBlockedReason;
        RenderVM();
    }

    private void InvalidateConfigurationRead()
    {
        ++configurationGeneration;
        configurationRead?.Cancel();
    }

    private void ClearConfiguration()
    {
        configuration = null;
        ShowIdentity(null);
        ConfigurationObservation.Visibility = Visibility.Collapsed;
        ProfileAccountsPanel.Visibility = Visibility.Collapsed;
        ProfileAccountWarnings.Children.Clear();
        ProfileAccountEditors.Children.Clear();
        AppChoices.Children.Clear();
        AppsPanel.Visibility = Visibility.Collapsed;
        ImageChoice.SelectedItem = null; StorageChoice.SelectedItem = null;
        ImageChoice.Items.Clear(); StorageChoice.Items.Clear();
        StorageProblem.Text = ""; StorageProblem.Visibility = Visibility.Collapsed;
        LinuxUsername.Text = ""; LinuxHostname.Text = "";
        LinuxPassword.Password = ""; LinuxPasswordConfirmation.Password = ""; LinuxLuksPassphrase.Password = "";

        LinuxEncryption.SelectedItem = null; LinuxDiskSize.Value = double.NaN; LinuxWindowsLook.IsChecked = false; LinuxReplaceWindows.IsChecked = false;
        SwitchModeChoice.SelectedIndex = 0;
        ImageFacts.Text = ""; StorageFacts.Text = ""; InstallBlockedReason.Text = "";
        _ = DiscardInstallGrantAsync();
    }

    private void ConfigurationChanged(object sender, object args)
    {
        // Optional hosted fixture change-sequence receipt only. No password value
        // is exposed and no configuration/operation capability is granted.
        if (observeFixtureInput && ReferenceEquals(sender,LinuxPassword))
        { passwordChanges=Math.Min(passwordChanges+1,1000000); Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(LinuxPassword,$"InputChangeSequence:{passwordChanges}"); }
        if (observeFixtureInput && ReferenceEquals(sender,LinuxPasswordConfirmation))
        { confirmationChanges=Math.Min(confirmationChanges+1,1000000); Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(LinuxPasswordConfirmation,$"InputChangeSequence:{confirmationChanges}"); }
        RefreshConfiguration();
    }

    private void RefreshConfiguration()
    {
        if (updatingConfiguration || configuration is null) return;
        configuration.SelectImage(ChosenImage?.Id ?? "");
        ShowIdentity(configuration.SelectedImage);
        configuration.SelectStorage((StorageChoice.SelectedItem as ComboBoxItem)?.Tag as string ?? "");
        configuration.Username = LinuxUsername.Text;
        configuration.Password = LinuxPassword.Password;

        configuration.PasswordConfirmation = LinuxPasswordConfirmation.Password;
        configuration.Hostname = LinuxHostname.Text;
        configuration.DiskSizeGb = double.IsNaN(LinuxDiskSize.Value) ? 0 : (int)LinuxDiskSize.Value;
        configuration.Encryption = (LinuxEncryption.SelectedItem as Microsoft.UI.Xaml.Controls.ComboBoxItem)?.Tag as string ?? "";
        configuration.LuksPassphrase = LinuxLuksPassphrase.Password;
        configuration.WindowsLook = LinuxWindowsLook.IsChecked == true;
        configuration.ReplaceWindows = LinuxReplaceWindows.IsChecked == true;
        configuration.SwitchKeep = SwitchModeChoice.SelectedIndex == 1;
        ShowReplaceWindows(configuration);
        ShowSwitchMode(configuration);
        foreach (var box in AppChoices.Children.OfType<CheckBox>())
            configuration.SelectApp((string)box.Tag, box.IsChecked == true);
        ImageFacts.Text = configuration.SelectedImage is null ? "Choose an observed image" :
            $"{configuration.SelectedImage.ImageRef}; admission: {configuration.SelectedImage.Admitted}; content verified: {configuration.SelectedImage.ContentVerified}; MOK enrollment required: {configuration.SelectedImage.RequiresMokEnrollment}";
        StorageFacts.Text = configuration.SelectedStorage is null ? "No drive is selected" :
            configuration.SelectedStorage.NewVolume ? $"The install makes a new drive for Linux from free space on drive {configuration.SelectedStorage.DriveLetter}:. Drive {configuration.SelectedStorage.DriveLetter}: stays encrypted. The Linux disk can be up to {configuration.SelectedStorage.MaximumRootDiskSizeGb} GB." :
            $"{configuration.SelectedStorage.DriveLetter}: {configuration.SelectedStorage.FreeBytes} available bytes; partition: {configuration.SelectedStorage.PartitionGuid}; NTFS: {configuration.SelectedStorage.NtfsSerial}";
        InstallBlockedReason.Text = configuration.InstallationBlockedReason;
        LinuxLuksPassphrase.Visibility = configuration.Encryption == "luks-passphrase" ? Visibility.Visible : Visibility.Collapsed;
        _ = ReadInstallSpaceAsync();
        RenderPage();
        RenderVM();
        // Any change to the plan on screen discards an earlier grant and its
        // install session; the new plan needs its own engine check.
        _ = DiscardInstallGrantAsync();
    }

    // The drives the engine offers, and why none can be used.
    private void ShowStorage(ConsumerConfiguration model)
    {
        StorageChoice.Items.Clear();
        foreach (var volume in model.ObservedStorage ?? Array.Empty<ConfigurationStorage>())
            StorageChoice.Items.Add(new ComboBoxItem { Content = ConsumerConfiguration.StorageLabel(volume), Tag = volume.Id });
        SelectStorageItem(model.PreselectedStorage);
        StorageProblem.Text = model.StorageProblem;
        StorageProblem.Visibility = model.StorageProblem.Length != 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private void SelectStorageItem(ConfigurationStorage? volume) => StorageChoice.SelectedItem = volume is null ? null
        : StorageChoice.Items.OfType<ComboBoxItem>().Single(item => (string)item.Tag == volume.Id);

    // "Replace Windows" shows only where the engine accepts it for the chosen
    // system; where it is hidden, it is also off.
    private void ShowReplaceWindows(ConsumerConfiguration model)
    {
        var offered = model.OffersReplaceWindows ? Visibility.Visible : Visibility.Collapsed;
        LinuxReplaceWindows.Visibility = offered;
        LinuxReplaceWindowsDetail.Visibility = offered;
        // The checkbox reports its change, which would refresh the form again.
        updatingConfiguration = true;
        try { LinuxReplaceWindows.IsChecked = model.ReplaceWindows; }
        finally { updatingConfiguration = false; }
    }

    // The switch choice shows only where the engine offers "switch and keep".
    // "Replace Windows" excludes it.
    private void ShowSwitchMode(ConsumerConfiguration model)
    {
        SwitchModePanel.Visibility = model.OffersSwitchKeep ? Visibility.Visible : Visibility.Collapsed;
        SwitchModeKeep.IsEnabled = !model.ReplaceWindows;
        // The selection reports its change, which would refresh the form again.
        updatingConfiguration = true;
        try { SwitchModeChoice.SelectedIndex = model.SwitchKeep ? 1 : 0; }
        finally { updatingConfiguration = false; }
        SwitchModeDetail.Text = MigrateFlow.SwitchModeDetail(model.SwitchKeep);
    }

    // The Apps section (SPEC §4.3): one checkbox per app the engine detected,
    // all checked to start. No detected app hides the section.
    private void RenderApps(ConsumerConfiguration model)
    {
        AppChoices.Children.Clear();
        int index = 0;
        foreach (var app in model.DetectedApps)
        {
            var box = new CheckBox { Content = ConsumerConfiguration.AppLabel(app), IsChecked = model.IsAppSelected(app.Flatpak), Tag = app.Flatpak };
            AutomationProperties.SetAutomationId(box, $"AppChoice{index++}");
            AutomationProperties.SetHelpText(box, app.Flatpak);
            box.Checked += ConfigurationChanged;
            box.Unchecked += ConfigurationChanged;
            AppChoices.Children.Add(box);
        }
        AppsPanel.Visibility = model.DetectedApps.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
    }

    // The list of systems: stable systems first, each with its base and status.
    private void ShowImages(ConsumerConfiguration model)
    {
        ImageChoice.Items.Clear();
        listLogos.Clear();
        int index = 0;
        ShowExperimentalSwitch.Visibility = model.HasExperimental ? Visibility.Visible : Visibility.Collapsed;
        ShowExperimentalSwitch.IsOn = model.ShowExperimental;
        ExperimentalWarning.IsOpen = model.HasExperimental && model.ShowExperimental;
        foreach (var image in MigrateFlow.Ordered(model.OfferedImages))
        {
            var item = new ListViewItem();
            ShowImage(model, item, image, index);
            AutomationProperties.SetAutomationId(item, $"ImageChoice{index++}");
            ImageChoice.Items.Add(item);
        }
        SelectImageItem(model.SelectedImage);
    }

    // What one entry of the list of systems shows.
    private void ShowImage(ConsumerConfiguration model, ListViewItem item, ConfigurationImage image, int index)
    {
        var text = new StackPanel { Spacing = 4 };
        text.Children.Add(new TextBlock { Text = MigrateFlow.ImageTitle(image), Style = TextStyle("BodyStrongTextBlockStyle") });
        if (image.Preview)
        {
            // In the Mac app's caution colour, but not in high contrast, where
            // it would break the selected state.
            var words = new TextBlock { Text = MigrateFlow.Preview, Style = highContrast ? TextStyle("CaptionTextBlockStyle") : (Style)RootScroll.Resources["PreviewTagTextStyle"] };
            var tag = new Border { Style = (Style)RootScroll.Resources["PreviewTagStyle"], Child = words };
            AutomationProperties.SetAutomationId(tag, $"ImageChoicePreview{index}");
            text.Children.Add(tag);
        }
        // No Foreground inside a list item: it would break the selected
        // state in high contrast, where the line keeps full contrast.
        text.Children.Add(new TextBlock { Text = MigrateFlow.ImageDetail(image), Style = TextStyle("BodyTextBlockStyle"), Opacity = highContrast ? 1 : 0.8 });
        // The code name in small print (catalog/README.md "Display names").
        if (MigrateFlow.ImageCodeName(image) is { Length: > 0 } codeName)
            text.Children.Add(new TextBlock { Text = codeName, Style = TextStyle("CaptionTextBlockStyle"), Opacity = highContrast ? 1 : 0.7 });
        // The system a migrate link named.
        if (model.LinkedImage is { } linked && linked.Id == image.Id)
            text.Children.Add(new TextBlock { Text = "From a link", Style = TextStyle("CaptionTextBlockStyle"), Opacity = highContrast ? 1 : 0.7 });
        // An image with the one-time MOK step says so, so a person can
        // choose one without it.
        if (MokGuide.PickerNote(image) is { } mokNote)
        {
            var note = new TextBlock { Text = mokNote, Style = TextStyle("CaptionTextBlockStyle"), TextWrapping = TextWrapping.Wrap, Opacity = highContrast ? 1 : 0.7 };
            AutomationProperties.SetAutomationId(note, $"ImageChoiceMok{index}");
            text.Children.Add(note);
        }
        if (image.Experimental) text.Children.Add(new TextBlock { Text = MigrateFlow.ExperimentalNote, TextWrapping = TextWrapping.Wrap });
        else if (!image.Admitted) text.Children.Add(new TextBlock { Text = image.AdmissionBlockedReason, TextWrapping = TextWrapping.Wrap });
        // Each row: the system's mark in a tile, then its words.
        var row = new Grid { ColumnSpacing = 12, Padding = new Thickness(0, 10, 0, 10) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        var tile = new Border { Style = (Style)RootScroll.Resources["SystemTileStyle"] };
        AutomationProperties.SetAccessibilityView(tile, AccessibilityView.Raw);
        // The official logo from its listing replaces the letter once it loads.
        var letter = new TextBlock { Text = BrandIdentity.Monogram(image), Style = TextStyle("SubtitleTextBlockStyle"), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
        var logo = new XamlImage { Margin = new Thickness(6), Stretch = Stretch.Uniform, Visibility = Visibility.Collapsed };
        AutomationProperties.SetAccessibilityView(logo, AccessibilityView.Raw);
        var mark = new Grid();
        mark.Children.Add(letter);
        mark.Children.Add(logo);
        tile.Child = mark;
        listLogos.Add((logo, letter, image));
        ShowListLogo(logo, letter, image);
        row.Children.Add(tile);
        Grid.SetColumn(text, 1);
        row.Children.Add(text);
        item.Content = row;
        item.Tag = image;
        AutomationProperties.SetName(item, MokGuide.AccessibleName(image));
    }

    // The person turned "Show untested systems" on or off: list the systems
    // again, keeping the chosen one where it is still offered.
    private void ShowExperimental_Toggled(object sender, RoutedEventArgs e)
    {
        if (configuration is null || ShowExperimentalSwitch.IsOn == configuration.ShowExperimental) return;
        configuration.ShowExperimental = ShowExperimentalSwitch.IsOn;
        bool wasUpdating = updatingConfiguration;
        updatingConfiguration = true;
        try { ShowImages(configuration); }
        finally { updatingConfiguration = wasUpdating; }
        RefreshConfiguration();
    }

    private ConfigurationImage? ChosenImage => (ImageChoice.SelectedItem as ListViewItem)?.Tag as ConfigurationImage;

    private void SelectImageItem(ConfigurationImage? image)
    {
        ImageChoice.SelectedItem = ImageChoice.Items.OfType<ListViewItem>().FirstOrDefault(item => image is not null && (item.Tag as ConfigurationImage)?.Id == image.Id);
        // The list scrolls in its own box: keep the chosen system in view.
        if (ImageChoice.SelectedItem is { } selected) ImageChoice.ScrollIntoView(selected);
    }

    // What the selected image needs on the selected drive beside its Linux
    // disk, from the engine (GetNativeInstallSpace). Until it answers the form
    // says so and Install stays disabled; then the disk size is lowered to
    // fit, as the Wails launchpad does. No answer falls back to the smallest
    // image's reserve; the engine still refuses a plan that does not fit.
    private async Task ReadInstallSpaceAsync()
    {
        var model = configuration;
        if (model?.PendingInstallSpace is not (string imageRef, string drive) || installSpaceRequested == (imageRef, drive)) return;
        installSpaceRequested = (imageRef, drive);
        ConfigurationInstallSpace? space = null;
        try { space = await controller.ReadInstallSpaceAsync(imageRef, drive); }
        catch { /* Unavailable: the fallback below. */ }
        if (installSpaceRequested == (imageRef, drive)) installSpaceRequested = null;
        if (!ReferenceEquals(configuration, model))
        {
            // A newer configuration read replaced this form: ask for its own.
            if (configuration is not null) RefreshConfiguration();
            return;
        }
        try
        {
            if (space is null) model.InstallSpaceUnavailable(imageRef, drive);
            else model.ApplyInstallSpace(space);
        }
        catch (InvalidDataException) { model.InstallSpaceUnavailable(imageRef, drive); }
        updatingConfiguration = true;
        try { LinuxDiskSize.Value = model.DiskSizeGb; }
        finally { updatingConfiguration = false; }
        RefreshConfiguration();
    }

    private async Task DiscardInstallGrantAsync()
    {
        if (installGate is { State: not InstallGateState.Idle }) await installGate.InvalidateAsync();
        UpdateInstallGate();
    }

    private void UpdateInstallGate()
    {
        var state = installGate?.State ?? InstallGateState.Idle;
        bool busy = state is InstallGateState.Preparing or InstallGateState.Confirming or InstallGateState.Started;
        PrepareInstallButton.IsEnabled = !busy && configuration is { FormProblem.Length: 0 } && controller.Connection == ConnectionState.Ready;
        RenderGraphicsWarnings();
        InstallButton.IsEnabled = installGate?.CanInstall == true;
        // A refused check, or a plan changed after the check, can be checked again here.
        RecheckButton.Visibility = state is InstallGateState.Idle or InstallGateState.Refused or InstallGateState.Failed or InstallGateState.Cancelled
            ? Visibility.Visible : Visibility.Collapsed;
        RecheckButton.IsEnabled = PrepareInstallButton.IsEnabled;
        RenderInstallGateStatus();
        // The plan check can take minutes. The window stays responsive and
        // shows that the check is still running, with its elapsed time.
        bool checking = state is InstallGateState.Preparing or InstallGateState.Confirming;
        InstallGateBusy.Visibility = checking ? Visibility.Visible : Visibility.Collapsed;
        if (state == InstallGateState.Preparing)
        {
            if (checkTimer is null)
            {
                checkTimer = DispatcherQueue.CreateTimer();
                checkTimer.Interval = TimeSpan.FromSeconds(1);
                checkTimer.Tick += (_, _) => { if (closing || installGate?.State != InstallGateState.Preparing) checkTimer?.Stop(); else RenderInstallGateStatus(); };
            }
            if (!checkTimer.IsRunning) checkTimer.Start();
        }
        else checkTimer?.Stop();
        RenderInstallProgress(state);
        RenderPage();
    }

    private void RenderInstallGateStatus() =>
        InstallGateStatus.Text = InstallGateText.Status(installGate?.State ?? InstallGateState.Idle, installGate?.Reason ?? "", installGate?.CheckElapsed);

    // The legacy progress and done screens, word for word, from this
    // session's own install:progress events.
    private void RenderInstallProgress(InstallGateState state)
    {
        var progress = installGate?.Progress;
        bool finished = progress is not null && state is InstallGateState.Finished or InstallGateState.Restarting;
        bool installing = progress is not null && !finished && state is InstallGateState.Confirming or InstallGateState.Started or InstallGateState.Cancelling or InstallGateState.Failed;
        // RenderPage shows the progress or done page from the same facts (MigrateFlow.Page).
        if (progress is null) return;
        var grant = installGate!.Grant;
        var image = configuration?.Images.FirstOrDefault(candidate => candidate.ImageRef == grant?.ImageRef);
        if (installing)
        {
            bool failed = installGate.CanLeaveFailure;
            (ProgressTitle.Text, ProgressStep.Text, ProgressMessage.Text) = InstallProgressText.Head(installGate, brand, image);
            ProgressSubtitle.Text = InstallProgressText.Subtitle(image);
            InstallProgressBar.Value = progress.Percent;
            ProgressNotes.Children.Clear();
            var notes = InstallProgressText.Notes(progress, grant?.StorageDrive ?? "", brand, string.IsNullOrEmpty(grant?.WindowsDriveClosed), state == InstallGateState.Failed ? installGate.Reason : null);
            for (int index = 0; index < notes.Count; index++)
            {
                var note = new TextBlock { Text = notes[index], TextWrapping = TextWrapping.Wrap };
                AutomationProperties.SetAutomationId(note, $"ProgressNote{index}");
                ProgressNotes.Children.Add(note);
            }
            ProgressSteps.Children.Clear();
            foreach (var step in progress.Steps)
            {
                var item = new TextBlock { Text = InstallProgressText.StepLine(step), Style = TextStyle(step.State switch
                {
                    InstallStepState.Pending => "SecondaryBodyTextBlockStyle",
                    InstallStepState.Active or InstallStepState.Error => "BodyStrongTextBlockStyle",
                    _ => "BodyTextBlockStyle",
                }) };
                AutomationProperties.SetHelpText(item, step.State.ToString());
                ProgressSteps.Children.Add(item);
            }
            // Back takes the place of Cancel, and its keyboard focus, once the
            // install stopped. Until then Cancel stays (InstallGate.CanCancel).
            bool moveFocus = failed && ProgressBackButton.Visibility != Visibility.Visible && shownPage == MigratePage.Progress && !WorkingInDetails();
            Show(ProgressBackButton, failed);
            ProgressBackButton.IsEnabled = failed;
            if (moveFocus) ProgressBackButton.Focus(FocusState.Programmatic);
            Show(GetHelpButton, failed);
            Show(CancelInstallButton, !failed);
            // Cancel can be disabled when the page opens, and then cannot take
            // focus: it takes it once it can be used.
            bool focusCancel = !failed && installGate.CanCancel && !CancelInstallButton.IsEnabled && shownPage == MigratePage.Progress && !WorkingInDetails();
            CancelInstallButton.IsEnabled = installGate.CanCancel;
            if (focusCancel) CancelInstallButton.Focus(FocusState.Programmatic);
        }
        if (finished)
        {
            DoneTitle.Text = InstallProgressText.DoneTitle(brand, image);
            DoneBody.Text = InstallProgressText.DoneBody(image, brand);
            DoneWarnings.Children.Clear();
            for (int index = 0; index < progress.Warnings.Count; index++)
            {
                var warning = new InfoBar
                {
                    Title = "Hardware compatibility warning",
                    Message = progress.Warnings[index],
                    Severity = InfoBarSeverity.Warning, IsOpen = true, IsClosable = false,
                };
                AutomationProperties.SetAutomationId(warning, $"DoneWarning{index}");
                DoneWarnings.Children.Add(warning);
            }
            DoneSafety.Text = InstallProgressText.DoneSafety;
            RenderMokGuide(image);
            DoneHardwareWarnings.Children.Clear();
            foreach (string warning in progress.HardwareWarnings)
                DoneHardwareWarnings.Children.Add(new InfoBar { Message = warning, Severity = InfoBarSeverity.Warning, IsOpen = true, IsClosable = false });
            DoneWayBack.Text = MigrateFlow.WayBack(BrandIdentity.ForScreens(brand, null), installGate?.SwitchKeep == true);
            RenderRestartGuide();
            DoneSaveWork.Text = InstallProgressText.SaveWork;
            RebootNowButton.IsEnabled = state == InstallGateState.Finished && MokGuide.RestartAllowed(image, MokReady.IsChecked == true);
        }
    }

    // What to expect at the restart (RestartGuide), above Restart now.
    private void RenderRestartGuide()
    {
        var guide = RestartGuide.For(BrandIdentity.ForScreens(brand, null), installGate?.SwitchKeep == true);
        RestartGuideTitle.Text = guide.Title;
        RestartGuideSections.Children.Clear();
        foreach (var section in guide.Sections)
        {
            var words = new StackPanel { Spacing = 4 };
            words.Children.Add(new TextBlock { Text = section.Heading, Style = TextStyle("BodyStrongTextBlockStyle"), TextWrapping = TextWrapping.Wrap });
            var text = new TextBlock { Text = section.Text, TextWrapping = TextWrapping.Wrap };
            AutomationProperties.SetAutomationId(text, section.Id);
            words.Children.Add(text);
            RestartGuideSections.Children.Add(words);
        }
        SaveRecoverySheetButton.Content = RecoverySheet.Button;
        RecoverySheetHint.Text = RecoverySheet.Hint;
    }

    private async void SaveRecoverySheet_Click(object sender, RoutedEventArgs args)
    {
        // One dialog at a time. Restart now does not wait for this.
        SaveRecoverySheetButton.IsEnabled = false;
        Show(RecoverySheetStatus, false);
        var day = DateOnly.FromDateTime(DateTime.Now);
        var result = await RecoverySheet.SaveAsync(
            RecoverySheet.Text(brand, day, doneImage, installGate?.SwitchKeep == true), day,
            PickRecoverySheetPathAsync, (path, text) => File.WriteAllTextAsync(path, text));
        if (result is not null)
        {
            RecoverySheetStatus.Text = result.Message;
            Show(RecoverySheetStatus, true);
        }
        SaveRecoverySheetButton.IsEnabled = true;
    }

    private async void ReviewSaveRecoverySheet_Click(object sender, RoutedEventArgs args)
    {
        ReviewSaveRecoverySheetButton.IsEnabled = false;
        Show(ReviewRecoverySheetStatus, false);
        var day = DateOnly.FromDateTime(DateTime.Now);
        var result = await RecoverySheet.SaveAsync(
            RecoverySheet.Text(brand, day, configuration?.SelectedImage, configuration?.SwitchKeep == true), day,
            PickRecoverySheetPathAsync, (path, text) => File.WriteAllTextAsync(path, text));
        if (result is not null)
        {
            ReviewRecoverySheetStatus.Text = result.Message;
            Show(ReviewRecoverySheetStatus, true);
        }
        ReviewSaveRecoverySheetButton.IsEnabled = true;
    }

    // The save dialog. The Windows App SDK picker also works in an elevated
    // process ("Run as administrator"); the WinRT FileSavePicker does not.
    // The screen gallery and the E2E drive have nobody to answer a dialog:
    // for them it is a Cancel.
    private async Task<string?> PickRecoverySheetPathAsync(string fileName)
    {
#if NATIVE_GALLERY
        bool unattended = true;
#else
        bool unattended = driveMode;
#endif
        if (unattended) return null;
        var picker = new Microsoft.Windows.Storage.Pickers.FileSavePicker(AppWindow.Id) { SuggestedFileName = fileName };
        picker.FileTypeChoices.Add("Text file", new List<string> { ".txt" });
        return (await picker.PickSaveFileAsync())?.Path;
    }

    // The MOK guide on the done screen (MokGuide), built once per image. A
    // new image starts without "I'm ready".
    private void RenderMokGuide(ConfigurationImage? image)
    {
        doneImage = image;
        var guide = MokGuide.For(image, brand);
        Show(MokGuidePanel, guide is not null);
        Show(MokReady, guide is not null);
        if (guide is null) { mokGuideImageId = null; MokReady.IsChecked = false; return; }
        if (mokGuideImageId == image!.Id) return;
        mokGuideImageId = image.Id;
        MokReady.IsChecked = false;
        MokGuideTitle.Text = guide.Title;
        MokGuideIntro.Text = guide.Intro;
        MokGuideWhen.Text = guide.When;
        MokGuidePassword.Text = guide.Password;
        AutomationProperties.SetName(MokGuidePassword, $"Password: {guide.Password}");
        MokGuideNotes.Children.Clear();
        for (int index = 0; index < guide.Notes.Count; index++)
        {
            var note = new TextBlock { Text = guide.Notes[index], TextWrapping = TextWrapping.Wrap, Style = TextStyle("BodyStrongTextBlockStyle") };
            AutomationProperties.SetAutomationId(note, $"MokGuideNote{index}");
            MokGuideNotes.Children.Add(note);
        }
        MokGuideSteps.Children.Clear();
        for (int index = 0; index < guide.Steps.Count; index++)
        {
            var step = guide.Steps[index];
            var row = new Grid { ColumnSpacing = 16 };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            var picture = new Microsoft.UI.Xaml.Controls.Image { Width = 340, Height = 136, Stretch = Stretch.Uniform, VerticalAlignment = VerticalAlignment.Top };
            AutomationProperties.SetName(picture, $"The screen: {step.Screen}");
            picture.Source = MokPicture(step.Picture);
            row.Children.Add(picture);
            var words = new StackPanel { Spacing = 4 };
            words.Children.Add(new TextBlock { Text = $"Step {index + 1}: “{step.Screen}”", Style = TextStyle("BodyStrongTextBlockStyle"), TextWrapping = TextWrapping.Wrap });
            words.Children.Add(new TextBlock { Text = step.Keys, TextWrapping = TextWrapping.Wrap });
            Grid.SetColumn(words, 1);
            row.Children.Add(words);
            AutomationProperties.SetAutomationId(row, step.Id);
            MokGuideSteps.Children.Add(row);
        }
        MokGuideAfter.Text = guide.After;
        MokGuideMissed.Text = guide.Missed;
        MokGuideQr.Source = MokPicture(MokGuide.QrPicture);
        AutomationProperties.SetName(MokGuideQr, $"QR code for {MokGuide.ShortUrl}");
        MokGuidePhone.Text = guide.Phone;
        MokGuideLink.Content = MokGuide.ShortUrl;
        MokGuideLink.NavigateUri = new Uri(MokGuide.PageUrl);
        MokReady.Content = guide.Ready;
        AutomationProperties.SetName(MokReady, guide.Ready);
    }

    // A guide picture from Assets/MokGuide beside the executable; a missing
    // file leaves its place empty and the words still say what to press.
    private BitmapImage? MokPicture(string file)
    {
        if (mokPictures.TryGetValue(file, out var cached)) return cached;
        string path = Path.Combine(AppContext.BaseDirectory, "Assets", MokGuide.AssetFolder, file);
        if (!File.Exists(path)) return null;
        var bitmap = new BitmapImage();
        _ = LoadMokPictureAsync(bitmap, path);
        mokPictures[file] = bitmap;
        return bitmap;
    }

    private static async Task LoadMokPictureAsync(BitmapImage bitmap, string path)
    {
        try
        {
            using var stream = File.OpenRead(path);
            await bitmap.SetSourceAsync(stream.AsRandomAccessStream());
        }
        catch { /* The step's words remain. */ }
    }

    private void MokReady_Changed(object sender, RoutedEventArgs args) =>
        RebootNowButton.IsEnabled = installGate?.State == InstallGateState.Finished && MokGuide.RestartAllowed(doneImage, MokReady.IsChecked == true);

    private async void CancelInstall_Click(object sender, RoutedEventArgs args)
    {
        if (installGate is null) return;
        CancelInstallButton.IsEnabled = false;
        await installGate.CancelAsync();
        UpdateInstallGate();
    }

    // Back from a failed install to the review page, where the plan can be checked again.
    private async void ProgressBack_Click(object sender, RoutedEventArgs args)
    {
        if (installGate is null) return;
        // Back stays enabled, so it keeps its focus until the review page
        // shows. A second click does nothing (InstallGate.LeaveFailureAsync).
        requestedPage = MigratePage.Review;
        await installGate.LeaveFailureAsync();
        UpdateInstallGate();
    }

    // Get Help on the failed install page: the whole draft, then the person
    // chooses. Nothing is sent from here; Open on GitHub only opens the form.
    private async void GetHelp_Click(object sender, RoutedEventArgs args)
    {
        if (installGate is not { CanLeaveFailure: true, Progress: { } progress } gate) return;
        var grant = gate.Grant;
        var image = configuration?.Images.FirstOrDefault(candidate => candidate.ImageRef == grant?.ImageRef);
        await ShowHelpDialogAsync(HelpRequest.Build(progress, brand, image),
            () => DiagnosticReport.ForInstall(ReportEnvironment(), gate, brand, image));
    }

    // Get Help on the recovery, interrupted and failed manage pages.
    private async void MaintenanceGetHelp_Click(object sender, RoutedEventArgs args)
    {
        if (!HelpRequest.OfferedOnMaintenance(controller.Route, controller.Snapshot, maintenanceGate)) return;
        var screenBrand = BrandIdentity.ForScreens(brand, null);
        if (HelpRequest.BuildMaintenance(controller.Route, controller.Snapshot, maintenanceGate, screenBrand, StepLabels.Find) is { } draft)
            await ShowHelpDialogAsync(draft, () => DiagnosticReport.ForMaintenance(ReportEnvironment(), controller.Route, controller.Snapshot, maintenanceGate, screenBrand));
    }

    // Where the app runs, and the Linux account and computer name the person
    // typed: the report removes them wherever they appear.
    private DiagnosticEnvironment ReportEnvironment() => DiagnosticEnvironment.Current(configuration?.Username, configuration?.Hostname, LinuxUsername.Text, LinuxHostname.Text);

    // Make a Report on the USB writer's failure screens.
    private async void WriterReport_Requested()
    {
        if (helpDialogOpen) return;
        helpDialogOpen = true;
        try { await ShowReportDialogAsync(DiagnosticReport.ForWriter(ReportEnvironment(), writer)); }
        finally { helpDialogOpen = false; }
    }

    // One ContentDialog may be open at a time: a second click while it shows does nothing.
    private bool helpDialogOpen;

    private async Task ShowHelpDialogAsync(HelpDraft draft, Func<DiagnosticReport> makeReport)
    {
        if (helpDialogOpen) return;
        helpDialogOpen = true;
        try
        {
            bool reportWanted = await ShowHelpDialogCoreAsync(draft);
            // WinUI 3 opens one ContentDialog per XamlRoot: the report follows once the help dialog has closed.
            if (reportWanted) await ShowReportDialogAsync(makeReport());
        }
        finally { helpDialogOpen = false; }
    }

    // True when the person chose Make a Report.
    private async Task<bool> ShowHelpDialogCoreAsync(HelpDraft draft)
    {
        var body = new StackPanel { Spacing = 12 };
        var draftText = new TextBox { Text = draft.Text, IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MaxHeight = 240 };
        AutomationProperties.SetAutomationId(draftText, "HelpDraft");
        AutomationProperties.SetName(draftText, "The draft of your request for help");
        body.Children.Add(draftText);
        for (int index = 0; index < HelpRequest.Guidance.Count; index++)
        {
            var line = new TextBlock { Text = HelpRequest.Guidance[index], TextWrapping = TextWrapping.Wrap };
            AutomationProperties.SetAutomationId(line, $"HelpGuidance{index}");
            body.Children.Add(line);
        }
        var status = new TextBlock { TextWrapping = TextWrapping.Wrap, Visibility = Visibility.Collapsed };
        AutomationProperties.SetAutomationId(status, "HelpStatus");
        AutomationProperties.SetLiveSetting(status, AutomationLiveSetting.Polite);
        void Say(string text) { status.Text = text; status.Visibility = Visibility.Visible; }
        var open = new Button { Content = HelpRequest.OpenButton };
        AutomationProperties.SetAutomationId(open, "HelpOpen");
        open.Click += async (_, _) =>
        {
#if NATIVE_GALLERY
            bool unattended = true;
#else
            bool unattended = driveMode;
#endif
            if (unattended) return;
            try { if (!await Windows.System.Launcher.LaunchUriAsync(new Uri(draft.Url))) Say(HelpRequest.BrowserFailed); }
            catch (Exception) { Say(HelpRequest.BrowserFailed); }
        };
        var save = new Button { Content = HelpRequest.SaveButton };
        AutomationProperties.SetAutomationId(save, "HelpSave");
        save.Click += async (_, _) =>
        {
            save.IsEnabled = false;
            try
            {
                var day = DateOnly.FromDateTime(DateTime.Now);
                if (await PickRecoverySheetPathAsync(HelpRequest.FileName(day)) is { Length: > 0 } path)
                {
                    await File.WriteAllTextAsync(path, draft.FileText);
                    Say(HelpRequest.Saved(path));
                }
            }
            catch (Exception) { Say(HelpRequest.SaveFailed); }
            save.IsEnabled = true;
        };
        bool reportWanted = false;
        var report = new Button { Content = HelpRequest.MakeReportButton };
        AutomationProperties.SetAutomationId(report, "HelpReport");
        ContentDialog? helpDialog = null;
        report.Click += (_, _) => { reportWanted = true; helpDialog?.Hide(); };
        body.Children.Add(new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Children = { report, open, save } });
        body.Children.Add(status);
        var dialog = new ContentDialog
        {
            Title = HelpRequest.DialogTitle, Content = new ScrollViewer { Content = body, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, VerticalScrollBarVisibility = ScrollBarVisibility.Auto },
            CloseButtonText = HelpRequest.CloseButton, DefaultButton = ContentDialogButton.Close, XamlRoot = Content.XamlRoot, Style = DialogStyle,
        };
        AutomationProperties.SetAutomationId(dialog, "HelpDialog");
        helpDialog = dialog;
        await dialog.ShowAsync();
        return reportWanted;
    }

    // The scrubbed report, exactly as it is saved. The person reads it first;
    // nothing is sent from here, and the issue is public.
    private async Task ShowReportDialogAsync(DiagnosticReport report)
    {
        var body = new StackPanel { Spacing = 12 };
        var warning = new TextBlock { Text = HelpRequest.ReportWarning, TextWrapping = TextWrapping.Wrap };
        AutomationProperties.SetAutomationId(warning, "ReportWarning");
        body.Children.Add(warning);
        var text = new TextBox { Text = report.Text, IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MaxHeight = 280 };
        ScrollViewer.SetVerticalScrollBarVisibility(text, ScrollBarVisibility.Auto);
        AutomationProperties.SetAutomationId(text, "ReportText");
        AutomationProperties.SetName(text, HelpRequest.ReportTextName);
        body.Children.Add(text);
        var status = new TextBlock { TextWrapping = TextWrapping.Wrap, Visibility = Visibility.Collapsed };
        AutomationProperties.SetAutomationId(status, "ReportStatus");
        AutomationProperties.SetLiveSetting(status, AutomationLiveSetting.Polite);
        void Say(string message) { status.Text = message; status.Visibility = Visibility.Visible; }
        var save = new Button { Content = HelpRequest.ReportSaveButton };
        AutomationProperties.SetAutomationId(save, "ReportSave");
        AutomationProperties.SetName(save, HelpRequest.ReportSaveButton);
        save.Click += async (_, _) =>
        {
            save.IsEnabled = false;
            try
            {
                if (await PickRecoverySheetPathAsync(HelpRequest.ReportFileName) is { Length: > 0 } path)
                {
                    await File.WriteAllTextAsync(path, report.Text);
                    Say(HelpRequest.Saved(path));
                }
            }
            catch (Exception) { Say(HelpRequest.SaveFailed); }
            save.IsEnabled = true;
        };
        var open = new Button { Content = HelpRequest.OpenButton };
        AutomationProperties.SetAutomationId(open, "ReportOpenIssue");
        AutomationProperties.SetName(open, HelpRequest.OpenButton);
        open.Click += async (_, _) =>
        {
#if NATIVE_GALLERY
            bool unattended = true;
#else
            bool unattended = driveMode;
#endif
            if (unattended) return;
            try { if (!await Windows.System.Launcher.LaunchUriAsync(new Uri(HelpRequest.FormUrl))) Say(HelpRequest.BrowserFailed); }
            catch (Exception) { Say(HelpRequest.BrowserFailed); }
        };
        body.Children.Add(new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Children = { save, open } });
        body.Children.Add(status);
        var dialog = new ContentDialog
        {
            Title = HelpRequest.ReportTitle, Content = new ScrollViewer { Content = body, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, VerticalScrollBarVisibility = ScrollBarVisibility.Auto },
            CloseButtonText = HelpRequest.CloseButton, DefaultButton = ContentDialogButton.Close, XamlRoot = Content.XamlRoot, Style = DialogStyle,
        };
        AutomationProperties.SetAutomationId(dialog, "ReportDialog");
        await dialog.ShowAsync();
    }

    // Reboot Later leaves the prepared restart in place, as the legacy app does.
    private void RebootLater_Click(object sender, RoutedEventArgs args) => Close();

    private async void RebootNow_Click(object sender, RoutedEventArgs args) => await RebootNowAsync();

    // Returns the failure of the restart call, or null when the engine
    // accepted it. The button shows the failure; the E2E drive reports it.
    private async Task<string?> RebootNowAsync()
    {
        if (installGate is null) return "There is no install session to restart from.";
        if (!MokGuide.RestartAllowed(doneImage, MokReady.IsChecked == true)) return "Check \"I'm ready\" in the blue screen steps first.";
        RebootNowButton.IsEnabled = false;
        RebootFailure.IsOpen = false;
        string? failure = null;
        try { await installGate.RebootAsync(); }
        catch (Exception error)
        {
            failure = error.Message;
            RebootFailure.Message = InstallProgressText.RebootFailed(error.Message);
            RebootFailure.IsOpen = true;
        }
        UpdateInstallGate();
        return failure;
    }

    private async void PrepareInstall_Click(object sender, RoutedEventArgs args)
    {
        // Next on the account page: the review page shows the engine's check.
        requestedPage = MigratePage.Review;
        RenderPage();
        await PrepareInstallAsync();
    }

    private void SystemWriteUsb_Click(object sender, RoutedEventArgs args)
    {
        if (configuration is null || MigrateFlow.StickImageRef(configuration) is not { } imageRef) return;
        writer.Preselect(imageRef);
        ModeChoice.SelectedIndex = 1;
        // A migrate link never shows the mode page, and a RadioButtons that
        // was never shown raises no SelectionChanged.
        ShowMode();
    }

    private void OtherComputer_Click(object sender, RoutedEventArgs args)
    {
        ModeChoice.SelectedIndex = 1;
        // As above: a RadioButtons that was never shown raises no SelectionChanged.
        ShowMode();
    }

    private void ModeNext_Click(object sender, RoutedEventArgs args) => GoNext(MigratePage.Mode);
    private void SystemNext_Click(object sender, RoutedEventArgs args) => GoNext(MigratePage.System);
    private void AppsNext_Click(object sender, RoutedEventArgs args) => GoNext(MigratePage.Apps);
    private void ModeBack_Click(object sender, RoutedEventArgs args) { requestedPage = MigratePage.Mode; ShowMode(); }
    private void SystemBack_Click(object sender, RoutedEventArgs args) => GoBack(MigratePage.System);
    private void AppsBack_Click(object sender, RoutedEventArgs args) => GoBack(MigratePage.Apps);
    private void AccountBack_Click(object sender, RoutedEventArgs args) => GoBack(MigratePage.Account);
    private void ReviewBack_Click(object sender, RoutedEventArgs args) => GoBack(MigratePage.Review);

    // ShowMode, not RenderPage alone: the mode page is a page of both modes.
    private void GoNext(MigratePage from)
    {
        // Leaving the start page without choosing Share is a no.
        if (from == MigratePage.Mode && funnel.ShouldAsk) AnswerFunnel(() => FunnelAnswers.Dismiss(funnel));
        requestedPage = MigrateFlow.After(from, controller.Route);
        if (from == MigratePage.System && requestedPage == MigratePage.Apps) funnel.Send("app_image_chosen");
        ShowMode();
    }
    private void GoBack(MigratePage from) { requestedPage = MigrateFlow.Before(from, controller.Route); ShowMode(); }

    // A changed plan (replace) waits for a check still running on the old plan;
    // a repeated click on the same plan (default) does not start a second check.
    private async Task PrepareInstallAsync(bool replaceRunningCheck = false)
    {
        if (configuration is null || configuration.FormProblem.Length != 0 || configurationBrandId.Length == 0) return;
        var draftConfiguration = configuration;
        var draft = configuration.CreateDraft();
        if (installGate is null)
        {
            installGate = new InstallGate(connector, configurationBrandId);
            FunnelWatch.Gate(funnel, installGate);
            installGate.Changed += () => DispatcherQueue.TryEnqueue(() => { if (!closing) UpdateInstallGate(); });
        }
        var preparing = replaceRunningCheck ? installGate.ReplaceAsync(draft) : installGate.PrepareAsync(draft);
        UpdateInstallGate();
        // Whatever the check's outcome, the form shows it: a check that
        // threw must not leave the buttons as they were while it ran.
        try { await preparing; }
        finally
        {
            if (ReferenceEquals(configuration, draftConfiguration) && installGate.Grant is { } grant)
            {
                configuration.ApplyProfileAccounts(grant);
                RenderProfileAccounts();
            }
            UpdateInstallGate();
        }
    }

    // The granted plan's graphics warnings, on the review page above Install.
    // Unchanged lines stay, so a screen reader does not hear them again.
    private void RenderGraphicsWarnings()
    {
        var warnings = installGate?.GraphicsWarnings ?? Array.Empty<string>();
        if (ReviewGraphicsWarnings.Children.OfType<TextBlock>().Select(line => line.Text).SequenceEqual(warnings)) return;
        ReviewGraphicsWarnings.Children.Clear();
        for (int index = 0; index < warnings.Count; index++)
        {
            var text = new TextBlock { Text = warnings[index], TextWrapping = TextWrapping.Wrap };
            AutomationProperties.SetAutomationId(text, $"ReviewGraphicsWarning{index}");
            AutomationProperties.SetLiveSetting(text, AutomationLiveSetting.Polite);
            ReviewGraphicsWarnings.Children.Add(text);
        }
    }

    private void RenderProfileAccounts()
    {
        ProfileAccountWarnings.Children.Clear();
        ProfileAccountEditors.Children.Clear();
        if (configuration is null) { ProfileAccountsPanel.Visibility = Visibility.Collapsed; return; }
        ProfileAccountsPanel.Visibility = configuration.ProfileAccounts.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        foreach (string warning in configuration.ProfileWarnings)
        {
            var text = new TextBlock { Text = warning, TextWrapping = TextWrapping.Wrap };
            AutomationProperties.SetLiveSetting(text, AutomationLiveSetting.Polite);
            ProfileAccountWarnings.Children.Add(text);
        }
        int index = 0;
        foreach (var account in configuration.ProfileAccounts)
        {
            var editor = new TextBox { Header = $"Windows profile: {account.WindowsDir}", Text = account.LinuxUser, MaxLength = 32 };
            AutomationProperties.SetAutomationId(editor, $"ProfileAccount{index++}");
            AutomationProperties.SetName(editor, $"Linux username for Windows profile {account.WindowsDir}");
            string windowsDir = account.WindowsDir;
            editor.TextChanged += (_, _) =>
            {
                configuration?.EditProfileAccount(windowsDir, editor.Text);
                RefreshConfiguration();
            };
            ProfileAccountEditors.Children.Add(editor);
        }
    }

    // The confirmation repeats the legacy launchpad's own disclosures. Cancel
    // is the default button, so Enter never starts an install.
    private async void Install_Click(object sender, RoutedEventArgs args) => await ConfirmInstallAsync();

    private static string PreflightFolder() =>
#if NATIVE_GALLERY
        Path.Combine(Path.GetTempPath(), "Escape Hatch screen gallery");
#else
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Escape Hatch");
#endif

    private async Task ConfirmInstallAsync()
    {
        var gate = installGate;
        var grant = gate?.Grant;
        if (gate is null || !gate.CanInstall || grant is null) return;
        var picked = configuration?.Images.FirstOrDefault(candidate => candidate.ImageRef == grant.ImageRef);
        // Any edit of the form discards the grant, so the chosen drive is the
        // one the grant covers.
        bool newVolume = configuration?.SelectedStorage is { NewVolume: true } chosen && chosen.DriveLetter == grant.StorageDrive;
        var disclosure = InstallDisclosure.For(BrandIdentity.ForScreens(brand, picked), grant, newVolume);
        var lines = new StackPanel { Spacing = 8 };
        for (int index = 0; index < disclosure.Lines.Count; index++)
        {
            var line = new TextBlock { Text = disclosure.Lines[index], TextWrapping = TextWrapping.Wrap };
            AutomationProperties.SetAutomationId(line, $"InstallDisclosure{index}");
            lines.Children.Add(line);
        }
        var summary = PreflightSummary.For(BrandIdentity.ForScreens(brand, picked), grant, newVolume);
        foreach (var (text, id) in new[] { (summary.Kept, "InstallSummaryKept"), (summary.GoBack, "InstallSummaryGoBack"), (summary.PowerLoss, "InstallSummaryPowerLoss") })
        {
            var line = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap };
            AutomationProperties.SetAutomationId(line, id);
            lines.Children.Add(line);
        }
        var dialog = new ContentDialog
        {
            Title = "Ready to install", Content = new ScrollViewer { Content = lines, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, VerticalScrollBarVisibility = ScrollBarVisibility.Auto }, PrimaryButtonText = disclosure.Action, CloseButtonText = disclosure.Cancel,
            DefaultButton = ContentDialogButton.Close, XamlRoot = Content.XamlRoot, Style = DialogStyle,
        };
        AutomationProperties.SetAutomationId(dialog, "InstallConfirmation");
        CheckBox? saved = null;
        if (disclosure.RecoveryKeyConfirmation is { } confirmation)
        {
            saved = new CheckBox { Content = confirmation };
            AutomationProperties.SetAutomationId(saved, "RecoveryKeySaved");
            lines.Children.Add(saved);
        }
        // Each new dialog starts with no backup answer.
        T Add<T>(T element, string id, string name) where T : FrameworkElement
        {
            AutomationProperties.SetAutomationId(element, id);
            AutomationProperties.SetName(element, name);
            lines.Children.Add(element);
            return element;
        }
        TextBlock Say(string text, string id) => Add(new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap }, id, text);
        Say(BackupAnswer.Warning, "BackupWarning");
        for (int index = 0; index < BackupAnswer.Checklist.Count; index++) Say(BackupAnswer.Checklist[index], $"BackupStep{index}");
        var have = Add(new RadioButton { Content = BackupAnswer.HaveChoice, GroupName = "Backup" }, "BackupHave", BackupAnswer.HaveChoice);
        var copyPlace = Add(new TextBox { Header = BackupAnswer.WhereQuestion, Visibility = Visibility.Collapsed }, "BackupWhere", BackupAnswer.WhereQuestion);
        var opened = Add(new CheckBox { Content = BackupAnswer.OpenedStatement, Visibility = Visibility.Collapsed }, "BackupOpened", BackupAnswer.OpenedStatement);
        var waive = Add(new RadioButton { Content = BackupAnswer.WaiveChoice, GroupName = "Backup" }, "BackupWaive", BackupAnswer.WaiveChoice);
        AutomationProperties.SetHelpText(waive, BackupAnswer.Consequence);
        Say(BackupAnswer.Consequence, "BackupConsequence");
        void Refresh()
        {
            copyPlace.Visibility = opened.Visibility = have.IsChecked == true ? Visibility.Visible : Visibility.Collapsed;
            var state = have.IsChecked == true ? BackupState.Confirmed : waive.IsChecked == true ? BackupState.Waived : BackupState.NotAnswered;
            dialog.IsPrimaryButtonEnabled = disclosure.CanConfirm(saved?.IsChecked == true, new BackupAnswer(state, copyPlace.Text, opened.IsChecked == true));
        }
        foreach (var toggle in new Control?[] { saved, have, opened, waive }.OfType<Microsoft.UI.Xaml.Controls.Primitives.ToggleButton>())
        {
            toggle.Checked += (_, _) => Refresh();
            toggle.Unchecked += (_, _) => Refresh();
        }
        copyPlace.TextChanged += (_, _) => Refresh();
        Refresh();
        InstallButton.IsEnabled = false;
        var answer = await dialog.ShowAsync();
        if (answer == ContentDialogResult.Primary)
        {
            // Report only: the verdict does not gate the install.
            var backupAnswer = new BackupAnswer(have.IsChecked == true ? BackupState.Confirmed : waive.IsChecked == true ? BackupState.Waived : BackupState.NotAnswered, copyPlace.Text, opened.IsChecked == true);
            PreflightResult.TryWrite(PreflightFolder(), PreflightResult.Build(BrandIdentity.ForScreens(brand, picked), grant, newVolume, backupAnswer),
                exception => System.Diagnostics.Trace.WriteLine($"The preflight result could not be written: {exception}"));
            var confirming = gate.ConfirmAsync(configurationSteps);
            UpdateInstallGate();
            await confirming;
        }
        UpdateInstallGate();
    }

    // The legacy Linux window screens, word for word, from this session's
    // VM status and vm:progress events.
    private void RenderVM()
    {
        VMPanel.Visibility = VMShown ? Visibility.Visible : Visibility.Collapsed;
        if (VMPanel.Visibility != Visibility.Visible) return;
        var image = ChosenImage;
        string blocked = VMText.PrepareBlockedReason(image?.ImageRef, LinuxUsername.Text, LinuxPassword.Password, LinuxPasswordConfirmation.Password);
        var view = VMScreen.For(vmGate, BrandIdentity.ForScreens(brand, null), image is null ? null : MigrateFlow.ImageTitle(image), blocked, noSystemYet: VMScreen.NoSystemYet(shownPage, controller.Route),
            offersSwitchKeep: configuration?.OffersSwitchKeep == true, offersReplaceWindows: configuration?.OffersReplaceWindows == true);
        VMLines.Children.Clear();
        bool headed = view.Lines.Any(line => line.Id == "VMHeading");
        foreach (var line in view.Lines)
        {
            var block = new TextBlock { Text = line.Text, TextWrapping = TextWrapping.Wrap };
            if (line.Id == "VMHeading") { block.Style = TextStyle("SubtitleTextBlockStyle"); AutomationProperties.SetHeadingLevel(block, AutomationHeadingLevel.Level2); }
            if (line.Id == "VMTitle") { block.Style = TextStyle(headed ? "BodyStrongTextBlockStyle" : "SubtitleTextBlockStyle"); AutomationProperties.SetHeadingLevel(block, headed ? AutomationHeadingLevel.Level3 : AutomationHeadingLevel.Level2); }
            AutomationProperties.SetAutomationId(block, line.Id);
            VMLines.Children.Add(block);
        }
        VMProgressBar.Visibility = view.ShowProgress ? Visibility.Visible : Visibility.Collapsed;
        VMProgressBar.Value = view.ProgressValue;
        VMButtons.Children.Clear();
        foreach (var action in view.Buttons)
        {
            var button = new Button { Content = action.Label, IsEnabled = action.Enabled };
            AutomationProperties.SetAutomationId(button, action.Id);
            string id = action.Id;
            button.Click += (_, _) => VM_Click(id);
            VMButtons.Children.Add(button);
        }
    }

    private async void VM_Click(string id)
    {
        if (id is VMScreen.FallbackRestartTrial or VMScreen.FallbackSwitchKeep or VMScreen.FallbackReplaceWindows)
        {
            if (configuration is null || updatingConfiguration) return;
            updatingConfiguration = true;
            try
            {
                LinuxReplaceWindows.IsChecked = id == VMScreen.FallbackReplaceWindows;
                SwitchModeChoice.SelectedIndex = id == VMScreen.FallbackSwitchKeep ? 1 : 0;
            }
            finally { updatingConfiguration = false; }
            RefreshConfiguration();
            // RefreshConfiguration discards the old grant without waiting. The
            // chosen path needs its own check, also when an earlier one still runs.
            await PrepareInstallAsync(replaceRunningCheck: true);
            return;
        }
        if (id == "ReadVMStatus")
        {
            string? brandId = connector.AuthenticatedBrandId;
            if (brandId is null) return;
            if (vmGate is null)
            {
                vmGate = new VMGate(connector, brandId);
                var gate = vmGate;
                gate.Changed += () => DispatcherQueue.TryEnqueue(async () =>
                {
                    if (closing) return;
                    // The legacy screen read the VM again after these events.
                    if (gate.Progress?.Stage is "started" or "stopped" or "needs_recovery" or "runtime-ready" && gate.State == VMGateState.Open) await gate.RefreshAsync();
                    RenderVM();
                });
            }
            var opening = vmGate.OpenAsync();
            RenderVM();
            await opening;
            RenderVM();
            return;
        }
        var vm = vmGate;
        if (vm is null) return;
        var image = ChosenImage;
        var plan = id switch
        {
            "StartInWindow" => new NativeVMPlan { Action = VMActions.Prepare, ImageRef = image?.ImageRef, Username = LinuxUsername.Text, Password = LinuxPassword.Password },
            "SetUpRuntime" => new NativeVMPlan { Action = VMActions.InstallRuntime },
            "ShutDownLinux" => new NativeVMPlan { Action = VMActions.Stop },
            "ForceStopLinux" or "CancelSetup" => new NativeVMPlan { Action = VMActions.ForceStop },
            "StartLinuxAgain" or "BootInVM" => new NativeVMPlan { Action = VMActions.Boot },
            _ => throw new InvalidDataException("Unsupported VM action"),
        };
        if (plan.Action == VMActions.Prepare && VMText.PrepareBlockedReason(plan.ImageRef, plan.Username ?? "", plan.Password ?? "", LinuxPasswordConfirmation.Password).Length != 0) return;
        // Force stop asks the legacy question; every other action ran on the click.
        bool ask = id == "ForceStopLinux";
        var running = vm.RunAsync(plan, async _ =>
        {
            if (!ask) return true;
            var dialog = new ContentDialog
            {
                Content = new TextBlock { Text = VMText.ForceStopConfirm, TextWrapping = TextWrapping.Wrap },
                PrimaryButtonText = ActionVerb(VMText.ForceStop), CloseButtonText = "Cancel", DefaultButton = ContentDialogButton.Close, XamlRoot = Content.XamlRoot, Style = DialogStyle,
            };
            AutomationProperties.SetAutomationId(dialog, "VMForceStopConfirmation");
            return await dialog.ShowAsync() == ContentDialogResult.Primary;
        });
        RenderVM();
        bool ran = await running;
        // As the legacy screen did, the password leaves the form once preparation starts.
        if (ran && plan.Action == VMActions.Prepare) { LinuxPassword.Password = ""; LinuxPasswordConfirmation.Password = ""; }
        RenderVM();
    }

    private string StepLabel(string id) => configurationSteps.FirstOrDefault(step => step.Id == id)?.Label ?? id;

    // The legacy Manage and Recovery screens, word for word. Every action
    // runs through its own install-purpose session: the engine reads the
    // installation, grants one action, and runs it on one confirmation.
    private void RenderMaintenance()
    {
        var view = controller.Connection == ConnectionState.Ready ? MaintenanceScreen.For(controller.Route, controller.Snapshot, maintenanceGate, BrandIdentity.ForScreens(brand, null), StepLabel, account)
            : logonRoute is not null && controller.Connection == ConnectionState.Offline ? MaintenanceScreen.For(StartupRoute.Manage, logonRoute, maintenanceGate, BrandIdentity.ForScreens(brand, null), StepLabel, account)
            : null;
        MaintenancePanel.Visibility = view is null ? Visibility.Collapsed : Visibility.Visible;
        if (view is null) return;
        MaintenanceLines.Children.Clear();
        MaintenanceTechnicalLines.Children.Clear();
        foreach (var line in view.Lines)
        {
            if (line.ReadOnlyValue)
            {
                var value = new TextBox { Text = line.Text, IsReadOnly = true, TextWrapping = TextWrapping.Wrap };
                AutomationProperties.SetAutomationId(value, line.Id);
                AutomationProperties.SetName(value, line.Id switch
                {
                    "InstalledBootSource" => "Installed Linux source image",
                    "InstalledBootKernel" => "Installed Linux kernel",
                    "InstalledBootId" => "Verified Linux boot ID",
                    _ => "Windows folder bridge",
                });
                MaintenanceLines.Children.Add(value);
                continue;
            }
            var block = new TextBlock { Text = line.Text, TextWrapping = TextWrapping.Wrap };
            if (line.Id is "ManageTitle" or "RecoveryTitle" or "ResumeTitle") { block.Style = TextStyle("SubtitleTextBlockStyle"); AutomationProperties.SetHeadingLevel(block, AutomationHeadingLevel.Level2); }
            else if (line.Id is "ManageCardTitle" or "ManageInstalledTitle" or "RecoverySafe" or "RecoveryBootState") block.Style = TextStyle("BodyStrongTextBlockStyle");
            AutomationProperties.SetAutomationId(block, line.Id);
            (line.Technical ? MaintenanceTechnicalLines : MaintenanceLines).Children.Add(block);
        }
        Show(MaintenanceTechnical, MaintenanceTechnicalLines.Children.Count != 0);
        var info = maintenanceGate?.Info;
        DeleteLinuxData.Visibility = view.OfferDeleteData ? Visibility.Visible : Visibility.Collapsed;
        DeleteLinuxData.Content = $"{MaintenanceText.DeleteData}\n{MaintenanceText.DeleteDataDetail}";
        if (!view.OfferDeleteData) DeleteLinuxData.IsChecked = false;
        GiveSpaceBack.Visibility = view.OfferPartition && info is not null ? Visibility.Visible : Visibility.Collapsed;
        GiveSpaceBack.Content = info is null ? "" : $"{MaintenanceText.GiveBack(info)}\n{MaintenanceText.GiveBackDetail(info)}";
        if (!view.OfferPartition) GiveSpaceBack.IsChecked = false;
        var shownBrand = BrandIdentity.ForScreens(brand, null);
        RemoveMovedLinux.Visibility = view.OfferRemoveLinux && info is not null ? Visibility.Visible : Visibility.Collapsed;
        RemoveMovedLinux.Content = info is null || !view.OfferRemoveLinux ? "" : $"{MaintenanceText.RemoveLinux(shownBrand, info)}\n{MaintenanceText.RemoveLinuxDetail(shownBrand, info)}";
        if (!view.OfferRemoveLinux) RemoveMovedLinux.IsChecked = false;
        MaintenanceStatus.Text = view.Status;
        Show(MaintenanceGetHelp, controller.Connection == ConnectionState.Ready && HelpRequest.OfferedOnMaintenance(controller.Route, controller.Snapshot, maintenanceGate));
        MaintenanceButtons.Children.Clear();
        foreach (var action in view.Buttons)
        {
            var button = new Button { Content = action.Label, IsEnabled = action.Enabled };
            if (action.Id == "ContinueSetup") button.Style = (Style)Application.Current.Resources["AccentButtonStyle"];
            AutomationProperties.SetAutomationId(button, action.Id);
            string id = action.Id, label = action.Label;
            button.Click += (_, _) => Maintenance_Click(id, label);
            MaintenanceButtons.Children.Add(button);
        }
    }

    private async void Maintenance_Click(string id, string label) => await Maintenance_ClickAsync(id, label);

    // driven: E2E drive mode answers the confirmation itself, as the install
    // path does, since nothing outside the app presses the dialog. True when
    // the engine accepted the action.
    private async Task<bool> Maintenance_ClickAsync(string id, string label, bool driven = false)
    {
        bool recovery = controller.Route == StartupRoute.Recovery;
        switch (id)
        {
            case "CloseWindow": Close(); return false;
            case "Reinstall" or "ResumeInstall":
                if (logonRoute is not null)
                {
                    // No engine is connected on the logon route: take today's flow.
                    await LeaveLogonRouteAsync();
                    requestedPage = MigratePage.System;
                    await ConnectAsync();
                    if (controller.Connection == ConnectionState.Ready && configuration is null && configurationRead is null) await ReadConfigurationAsync();
                    return false;
                }
                requestedPage = MigratePage.System; Configuration_Click(ConfigurationButton, new RoutedEventArgs()); return false;
            case "ReadInstallation":
                await OpenMaintenanceAsync();
                return false;
            case "ContinueSetup" or "RemoveLinux":
                // One click reads the installation, then restarts into it
                // when Windows started before the first boot (#270), or asks
                // for the removal confirmation below (#602).
                if (maintenanceGate?.State != MaintenanceGateState.Observed && !await OpenMaintenanceAsync()) return false;
                break;
        }
        var gate = maintenanceGate;
        if (gate is null || gate.State != MaintenanceGateState.Observed) return false;
        // A choice that the screen does not offer is hidden and unchecked, so
        // the Recovery screen's Remove keeps the Linux data, as the legacy one did.
        var plan = id is "UninstallLinux" or "RemoveLinux" && gate.Info is { } installed
            ? MaintenanceText.UninstallPlan(installed, DeleteLinuxData.IsChecked == true,
                giveBack: GiveSpaceBack.IsChecked == true && GiveSpaceBack.Visibility == Visibility.Visible,
                removeLinux: RemoveMovedLinux.IsChecked == true && RemoveMovedLinux.Visibility == Visibility.Visible)
            : new NativeMaintenancePlan
        {
            Action = id switch
            {
                "KeepWindowsOnly" => MaintenanceActions.RestoreWindowsBoot,
                "RepairBoot" => MaintenanceActions.RepairBoot,
                "TryAgain" => MaintenanceActions.TryAgain,
                "RestartIntoLinux" or "ContinueSetup" => MaintenanceActions.BootLinux,
                "MoveLinux" => MaintenanceActions.MoveLinux,
                _ => throw new InvalidDataException("Unsupported maintenance action"),
            },
        };
        var preparing = gate.PrepareAsync(plan);
        RenderMaintenance();
        await preparing;
        RenderMaintenance();
        if (logonRoute is not null && !LogonStatusRoute.StaysAfter(gate.State)) await LeaveLogonRouteAsync(LogonStatusRoute.FailureOf(gate));
        if (!gate.CanConfirm || gate.Grant is not { } grant)
        {
            if (driven && gate.State is MaintenanceGateState.Refused or MaintenanceGateState.Failed)
                throw new InvalidOperationException(gate.Reason);
            return false;
        }
        string? question = MaintenanceText.Confirmation(grant, recovery, BrandIdentity.ForScreens(brand, null));
        if (question is not null && !driven)
        {
            // The primary button names the action, as the button that opened it does.
            var dialog = new ContentDialog
            {
                Content = new TextBlock { Text = question, TextWrapping = TextWrapping.Wrap },
                PrimaryButtonText = ActionVerb(label), CloseButtonText = "Cancel", DefaultButton = ContentDialogButton.Close, XamlRoot = Content.XamlRoot, Style = DialogStyle,
            };
            AutomationProperties.SetAutomationId(dialog, "MaintenanceConfirmation");
            if (await dialog.ShowAsync() != ContentDialogResult.Primary)
            {
                await gate.DeclineAsync();
                RenderMaintenance();
                return false;
            }
        }
        var confirming = gate.ConfirmAsync();
        RenderMaintenance();
        await confirming;
        RenderMaintenance();
        if (driven && gate.State == MaintenanceGateState.Failed)
            throw new InvalidOperationException(gate.Reason);
        return gate.State == MaintenanceGateState.Completed;
    }

    // Opens the install session and reads the installation; true when the
    // session is open for an action.
    private async Task<bool> OpenMaintenanceAsync()
    {
        // Before any connection (the logon route) the brand comes from the
        // protected package, which the engine session then authenticates.
        string? brandId = connector.AuthenticatedBrandId;
        if (brandId is null && connector is NativeEngineConnector native) brandId = await native.ReadPackageBrandIdAsync();
        if (brandId is null) { await LeaveLogonRouteAsync(MaintenanceText.PackageUnreadable); return false; }
        maintenanceGate ??= new MaintenanceGate(connector, brandId);
        var opening = maintenanceGate.OpenAsync();
        RenderMaintenance();
        await opening;
        RenderMaintenance();
        if (logonRoute is not null && !LogonStatusRoute.StaysAfter(maintenanceGate.State)) await LeaveLogonRouteAsync(LogonStatusRoute.FailureOf(maintenanceGate));
        return maintenanceGate?.State == MaintenanceGateState.Observed;
    }

    // The engine refused, failed, or the person chose Reinstall: the stale
    // Continue screen from the status file goes, and the normal flow
    // (Check this PC) takes over. The page there shows the failure.
    private async Task LeaveLogonRouteAsync(string failure = "")
    {
        if (logonRoute is not null) continueFailure = failure;
        logonRoute = null;
        if (maintenanceGate is { } gate) { maintenanceGate = null; await gate.DisposeAsync(); }
        MaintenancePanel.Visibility = Visibility.Collapsed;
        RenderPage();
    }

    private void UpdateConnection()
    {
        continueFailure = LogonStatusRoute.ShownFailure(continueFailure, controller.Connection);
        ConnectionStatus.Text = controller.Problem is null ? controller.Connection.ToString()
            : $"{controller.Connection}: {controller.Problem}";
        EnableAction(ConnectButton, controller.CanRequestPermission);
        EnableAction(ConfigurationButton, controller.Connection == ConnectionState.Ready);
        if (controller.Connection != ConnectionState.Ready) ClearConfiguration();
        ConnectButton.Content = controller.Connection == ConnectionState.PermissionDeclined ? "Retry administrator permission" : "Read startup status";
        EnableAction(DisconnectButton, controller.Connection is ConnectionState.Ready or ConnectionState.DisconnectPending);
        DisconnectButton.Content = controller.Connection == ConnectionState.DisconnectPending ? "Retry disconnect" : "Disconnect engine";
        StartupRouteText.Text = controller.Connection == ConnectionState.Ready ? controller.Route switch
        {
            StartupRoute.Assessment => "Review your computer before installation",
            StartupRoute.Progress => "An installation is running",
            StartupRoute.Manage => "Manage the existing installation",
            StartupRoute.Recovery => "Review the previous installation attempt",
            StartupRoute.Interrupted => "Finish or remove the interrupted installation",
            _ => throw new InvalidDataException("Unsupported startup route")
        } : "Startup status has not been read";
        var observed = controller.Snapshot;
        StartupObservations.Text = observed is null ? "No authenticated startup observations" :
            $"Running: {observed.Status.Running}; Existing: {observed.Status.Existing}; Lifecycle: {observed.LastRun?.State ?? ""}; Recovery: {observed.Recovery?.Verdict ?? ""}; Install: {observed.InstallRecovery?.Class ?? ""}";
        // The engine's own text for the interrupted attempt. The maintenance
        // panel below it offers the engine's safe actions (#610).
        var interrupted = controller.Connection == ConnectionState.Ready && controller.Route == StartupRoute.Interrupted ? observed?.InstallRecovery : null;
        InstallRecoveryText.Text = interrupted is null ? "" : $"{interrupted.Title} {interrupted.Message}";
        InstallRecoveryText.Visibility = interrupted is null ? Visibility.Collapsed : Visibility.Visible;
        RenderMaintenance();
        RenderPage();
        RenderVM();
    }

    // A style of the Windows type ramp, or of this window, for text made in code.
    private Style TextStyle(string key) =>
        (Style)(RootScroll.Resources.TryGetValue(key, out object? local) ? local : Application.Current.Resources[key]);

    // A ContentDialog made in code needs the WinUI default style, or it
    // shows the older dialog template.
    private static Style DialogStyle => (Style)Application.Current.Resources["DefaultContentDialogStyle"];

    // A dialog button repeats the label of the button that opened it,
    // without the ellipsis that says a dialog follows.
    private static string ActionVerb(string label) => label.TrimEnd('…', '.', ' ');

    private readonly bool highContrast = new Windows.UI.ViewManagement.AccessibilitySettings().HighContrast;

    private static void Show(UIElement element, bool shown) => element.Visibility = shown ? Visibility.Visible : Visibility.Collapsed;

    private readonly bool vmOptedIn = VMScreen.OptedIn(Environment.GetEnvironmentVariable(VMScreen.OptInVariable));
    private bool VMShown => VMScreen.Shown(vmOptedIn, controller.Connection, shownPage, controller.Route);

    private void ShowModeBack(MigratePage page) => Show(ModeBackButton, modes.Initial != ShellMode.TurnedOff && page != MigratePage.Mode
        && (MigrateShown ? page is MigratePage.Status or MigratePage.Manage : writer.OffersLeave));

    // One page at a time (MigrateFlow.Page).
    private void RenderPage()
    {
        var page = MigrateFlow.Page(new(controller.Connection, controller.Route, configuration is not null,
            installGate?.State ?? InstallGateState.Idle, installGate?.Progress is not null, requestedPage, logonRoute is not null));
        if (MoveListings.MayRename(page)) ShowMoves();
        bool turnedOff = modes.Initial == ShellMode.TurnedOff;
        Show(ModePage, !turnedOff && page == MigratePage.Mode);
        if (!turnedOff && page == MigratePage.Mode) ShowFunnel();
        // Every other page without a Back of its own; an install has none.
        ShowModeBack(page);
        Show(StatusPage, page == MigratePage.Status);
        Show(SystemPage, page == MigratePage.System);
        Show(AppsPage, page == MigratePage.Apps);
        Show(AccountPage, page == MigratePage.Account);
        Show(ReviewPage, page == MigratePage.Review);
        // A saved-file message belongs to the plan that was on screen.
        if (page != MigratePage.Review) Show(ReviewRecoverySheetStatus, false);
        Show(ManagePage, page == MigratePage.Manage);
        Show(ProgressPanel, page == MigratePage.Progress);
        Show(DonePanel, page == MigratePage.Done);
        Show(PreviewStatus, page is MigratePage.Mode or MigratePage.Status or MigratePage.System);
        RenderStatus();
        SystemProblem.Text = configuration is null ? "" : MigrateFlow.SystemProblem(configuration);
        SystemNextButton.IsEnabled = configuration is not null && SystemProblem.Text.Length == 0;
        // No offer where policy turns the writer off.
        Show(SystemWriteUsbButton, modes.WriteAvailable && configuration is not null && MigrateFlow.StickImageRef(configuration) is not null);
        // One way to the writer at a time: a blocked system has its own button.
        Show(OtherComputerPanel, modes.WriteAvailable && SystemWriteUsbButton.Visibility != Visibility.Visible);
        ManageNote.Text = MigrateFlow.ManageNote(controller.Route);
        Show(ManageNote, ManageNote.Text.Length != 0);
        if (page == MigratePage.Review && configuration is not null)
        {
            ReviewSummary.Children.Clear();
            var lines = MigrateFlow.Review(configuration, account);
            for (int index = 0; index < lines.Count; index++)
            {
                var line = new TextBlock { Text = lines[index], TextWrapping = TextWrapping.Wrap };
                AutomationProperties.SetAutomationId(line, $"ReviewLine{index}");
                ReviewSummary.Children.Add(line);
            }
        }
        if (shownPage == page) return;
        bool vmWasShown = VMPanel.Visibility == Visibility.Visible;
        bool install = page == MigratePage.Progress || shownPage == MigratePage.Progress;
        shownPage = page;
        // The panel differs between the review and manage pages.
        if (VMShown || vmWasShown) RenderVM();
        // A new page starts at its top, with keyboard focus on its first or
        // safe control, unless the person works in the Details area: moving
        // focus or scrolling there would leave the focused action out of view.
        if (!loaded || !MigrateShown || (install ? WorkingInDetails() : FocusInDetails())) return;
        RootScroll.ChangeView(null, 0, null, true);
        Control? focus = page switch
        {
            MigratePage.Mode => MigrateModeChoice,
            MigratePage.System => ImageChoice,
            MigratePage.Apps => LinuxWindowsLook,
            MigratePage.Account => LinuxUsername,
            MigratePage.Review => ReviewBackButton,
            MigratePage.Progress => ProgressBackButton.Visibility == Visibility.Visible ? ProgressBackButton : CancelInstallButton,
            MigratePage.Done => RebootLaterButton,
            _ => null,
        };
        focus?.Focus(FocusState.Programmatic);
    }

    // An engine action in the Details area that becomes disabled while it
    // has focus first hands focus to the next enabled action, or to the
    // Details header. Otherwise WinUI moves focus on its own, to a control
    // that can be at the top of the page, and the area scrolls out of view.
    private void EnableAction(Button action, bool enabled)
    {
        if (!enabled && action.IsEnabled && action.FocusState != FocusState.Unfocused)
        {
            Control? next = new[] { DisconnectButton, ConfigurationButton, ConnectButton }.FirstOrDefault(other => other != action && other.IsEnabled);
            (next ?? DetailsExpander).Focus(FocusState.Programmatic);
        }
        action.IsEnabled = enabled;
    }

    private bool FocusInDetails() =>
        Content?.XamlRoot is { } root && InDetails(Microsoft.UI.Xaml.Input.FocusManager.GetFocusedElement(root));

    // The buttons of an install are disabled and hidden while they have focus,
    // and WinUI then moves focus on its own, also to the Details header. Only
    // focus that a key or a pointer left there is the person's.
    private bool WorkingInDetails() => detailsInput && FocusInDetails();

    private bool InDetails(object? source)
    {
        for (DependencyObject? element = source as UIElement; element is not null; element = VisualTreeHelper.GetParent(element))
            if (ReferenceEquals(element, DetailsExpander)) return true;
        return false;
    }

    private void RenderStatus()
    {
        var status = MigrateFlow.Status(controller.Connection, controller.Problem, configurationError is not null, account);
        StatusTitle.Text = status.Title;
        StatusBody.Text = status.Body;
        ContinueFailure.Text = LogonStatusRoute.ShownFailure(continueFailure, controller.Connection);
        Show(ContinueFailure, ContinueFailure.Text.Length != 0);
        Show(StatusBusy, status.Busy);
        Show(StatusRetryButton, status.Retry != MigrateRetry.None);
        StatusRetryButton.Content = status.RetryLabel;
        StatusRetryButton.IsEnabled = status.Retry == MigrateRetry.Connect ? controller.CanRequestPermission : configurationRead is null;
    }

    // ── E2E drive mode ───────────────────────────────────────────────────────
    // The drive performs the clicks a person makes, in the same order: the
    // automatic startup read (one elevation, then the Linux configuration),
    // then E2EDriveLoop fills the form, checks the plan and installs.
    private void StartDrive()
    {
        drive = new E2EDriveLoop(controller, this);
        driveTimer = DispatcherQueue.CreateTimer();
        driveTimer.Interval = TimeSpan.FromMilliseconds(E2EDriveLoop.PollMilliseconds);
        driveTimer.Tick += async (_, _) => await DriveTickAsync();
        driveTimer.Start();
    }

    private async Task DriveTickAsync()
    {
        if (driveTicking || closing || drive is null) return;
        driveTicking = true;
        try
        {
            // One permission request per window: a refused elevation is not
            // retried. The automatic startup read is the drive's read too.
            if (!driveConnectRequested)
            {
                driveConnectRequested = true;
                await EnsureStartupReadAsync();
                return;
            }
            if (controller.Connection != ConnectionState.Ready) return;
            await drive.TickAsync();
        }
        catch
        {
            // Drive mode is diagnostic and must never break the window.
        }
        finally { driveTicking = false; }
    }

    DriveObservation IE2EDriveView.Observe()
    {
        var state = installGate?.State ?? InstallGateState.Idle;
        var progress = installGate?.Progress;
        string? error = state is InstallGateState.Refused or InstallGateState.Failed ? installGate!.Reason : progress?.Error;
        // A failed configuration read leaves the form unread: the drive
        // report says why instead of an endless loading screen.
        if (error is null && configuration is null) error = configurationError;
        DriveScreen screen;
        if (controller.Connection != ConnectionState.Ready) screen = DriveScreen.Loading;
        else if (DonePanel.Visibility == Visibility.Visible) screen = DriveScreen.Done;
        else if (ProgressPanel.Visibility == Visibility.Visible) screen = DriveScreen.Progress;
        else screen = controller.Route switch
        {
            StartupRoute.Manage => DriveScreen.Control,
            StartupRoute.Recovery or StartupRoute.Interrupted => DriveScreen.Recovery,
            StartupRoute.Progress => DriveScreen.Progress,
            _ => configuration is null ? DriveScreen.Loading : DriveScreen.Launchpad,
        };
        // The Install action is two controls here: check the plan, then Install.
        bool? disabled = screen == DriveScreen.Launchpad ? !(PrepareInstallButton.IsEnabled || InstallButton.IsEnabled) : null;
        // While the engine checks or confirms the clicked plan, the hint is
        // what the window says about that check, elapsed time included.
        bool checking = state is InstallGateState.Preparing or InstallGateState.Confirming;
        string hint = checking ? InstallGateStatus.Text
            : disabled == true ? (string.IsNullOrEmpty(error) ? InstallBlockedReason.Text : error) : "";
        // The done screen says whether its MOK guide shows and is acknowledged.
        bool mokShown = screen == DriveScreen.Done && MokGuidePanel.Visibility == Visibility.Visible;
        bool mokAcknowledged = mokShown && MokReady.IsChecked == true;
        if (screen == DriveScreen.Done) hint = MokGuide.DriveHint(mokShown, mokAcknowledged);
        return new(screen, disabled, hint, progress?.Step ?? "", screen == DriveScreen.Done ? null : error,
            configuration?.SelectedImage?.ImageRef ?? "", configuration?.ObservedStorage, mokShown, mokAcknowledged);
    }

    // The window's text for a failed configuration read: the exception type
    // and message, bounded, without the quotes the drive report escapes.
    private static string ConfigurationFailure(Exception error)
    {
        string detail = $"{error.GetType().Name}: {error.Message}".Replace("\"", "").Replace("'", "");
        if (detail.Length > 300) detail = detail[..300];
        return $"Linux configuration observation is unavailable ({detail})";
    }

    DriveMappingObservation IE2EDriveView.MapInstall(E2EDriveDirective directive)
    {
        var model = configuration ?? throw new InvalidOperationException("The Linux configuration has not been read");
        var mapping = directive.ToInstallMapping();
        var outcome = model.ApplyDriveMapping(mapping, directive.RunId);
        if (!outcome.Mapped)
        {
            InstallBlockedReason.Text = outcome.BlockedReason;
            return outcome;
        }
        // Put the mapped plan on the form a person sees, then read it back
        // from those controls, as a person's edits are.
        updatingConfiguration = true;
        try
        {
            SelectImageItem(model.SelectedImage);
            SelectStorageItem(model.SelectedStorage);
            LinuxUsername.Text = model.Username;
            LinuxHostname.Text = model.Hostname;
            LinuxPassword.Password = mapping.Password;
            LinuxPasswordConfirmation.Password = mapping.Password;
            LinuxLuksPassphrase.Password = mapping.LuksPassphrase;
            LinuxDiskSize.Value = model.DiskSizeGb;
            LinuxEncryption.SelectedItem = LinuxEncryption.Items.OfType<ComboBoxItem>().Single(item => (string)item.Tag == model.Encryption);
            LinuxWindowsLook.IsChecked = model.WindowsLook;
            LinuxReplaceWindows.IsChecked = model.ReplaceWindows;
            SwitchModeChoice.SelectedIndex = model.SwitchKeep ? 1 : 0;
            foreach (var box in AppChoices.Children.OfType<CheckBox>())
                box.IsChecked = model.IsAppSelected((string)box.Tag);
        }
        finally { updatingConfiguration = false; }
        RefreshConfiguration();
        return outcome;
    }

    // Proof mode waits at the same real dialog as a person. The independent
    // UI Automation observer captures it before invoking its primary button.
    async Task<bool> IE2EDriveView.ClickInstallAsync()
    {
        requestedPage = MigratePage.Review;
        RenderPage();
        await PrepareInstallAsync();
        var gate = installGate;
        if (gate is null || !gate.CanInstall) return false;
        if (Environment.GetEnvironmentVariable("WOOTC_E2E_NATIVE_PROOF") == "1")
        {
            await ConfirmInstallAsync();
            return gate.State is InstallGateState.Confirming or InstallGateState.Started or InstallGateState.Finished;
        }
        InstallButton.IsEnabled = false;
        var confirming = gate.ConfirmAsync(configurationSteps);
        UpdateInstallGate();
        await confirming;
        UpdateInstallGate();
        return gate.State is InstallGateState.Confirming or InstallGateState.Started or InstallGateState.Finished;
    }

    // A person reads the steps, then checks "I'm ready" above Restart now.
    void IE2EDriveView.AcknowledgeMok()
    {
        if (MokReady.Visibility != Visibility.Visible) return;
        MokReady.StartBringIntoView(new BringIntoViewOptions { AnimationDesired = false });
        MokReady.IsChecked = true;
    }

    // The same handler a click on the Manage screen's Move button runs. A
    // person's Read installation click comes first, so drive mode opens the
    // gate too; it then answers the confirmation itself. False when the
    // screen does not offer Move (yet).
    async Task<bool> IE2EDriveView.ClickManageMoveAsync()
    {
        if (maintenanceGate?.State != MaintenanceGateState.Observed && !await OpenMaintenanceAsync()) return false;
        var button = MaintenanceButtons.Children.OfType<Button>()
            .FirstOrDefault(b => AutomationProperties.GetAutomationId(b) == "MoveLinux" && b.IsEnabled);
        if (button is null) return false;
        return await Maintenance_ClickAsync("MoveLinux", button.Content as string ?? "", driven: true);
    }

    async Task IE2EDriveView.RebootAsync()
    {
        if (await RebootNowAsync() is string failure) throw new InvalidOperationException(failure);
    }
}
