using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using XamlImage = Microsoft.UI.Xaml.Controls.Image;

namespace Wootc.Shell.MediaWriter;

// The "Write a USB Installer" screens. Every state comes from
// MediaWriterFlow; this view renders it and forwards clicks.
public sealed partial class MediaWriterView : UserControl
{
    private MediaWriterFlow? flow;
    private bool rendering;
    private IReadOnlyList<WriterImage>? shownImages;
    private IReadOnlyList<WriterDrive>? shownDrives;
    private WriterScreen? shownScreen;
    private (IReadOnlyList<Listing>? Listings, string Desktop, string Search) shownList;
    private IReadOnlyList<Listing>? shownDesktops;
    private Listing? shownListing;
    private bool pageOpen;
    // What the app itself put in the signer field.
    private string filledSigner = "";
    private readonly bool highContrast = new Windows.UI.ViewManagement.AccessibilitySettings().HighContrast;

    public MediaWriterView()
    {
        InitializeComponent();
        WriterHeading.Text = MediaWriterText.WriteMode;
        WriterOtherComputerHeading.Text = MediaWriterText.ForOtherComputer;
        WriterThisComputerHeading.Text = MediaWriterText.ForThisComputer;
        WriterMoveButton.Content = MediaWriterText.MoveInstead;
        WriterCatalogReportButton.Content = HelpRequest.MakeReportButton;
        WriterResultReportButton.Content = HelpRequest.MakeReportButton;
        WriterPickTitle.Text = MediaWriterText.PickTitle;
        WriterPickSubtitle.Text = MediaWriterText.PickSubtitle;
        WriterSystemSearch.PlaceholderText = MediaWriterText.PickSearch;
        AutomationProperties.SetName(WriterSystemSearch, MediaWriterText.PickSearch);
        WriterDesktopChoice.Header = MediaWriterText.PickDesktop;
        AutomationProperties.SetName(WriterDesktopChoice, MediaWriterText.PickDesktop);
        WriterNoMatch.Text = MediaWriterText.PickNoMatch;
        WriterPickSource.Content = MediaWriterText.PickSource;
        WriterVersionLabel.Text = MediaWriterText.VersionLabel;
        WriterOwnImageButton.Content = MediaWriterText.OwnImage;
        WriterOwnImageIntro.Text = MediaWriterText.OwnImageIntro;
        WriterOwnImageField.Header = MediaWriterText.OwnImageField;
        AutomationProperties.SetName(WriterOwnImageField, MediaWriterText.OwnImageField);
        WriterOwnImageSigner.Header = MediaWriterText.OwnImageSigner;
        AutomationProperties.SetName(WriterOwnImageSigner, MediaWriterText.OwnImageSigner);
        WriterOwnImageWarning.Text = MediaWriterText.OwnImageWarning;
        WriterOwnImageCheck.Content = MediaWriterText.OwnImageCheck;
        WriterComputerLabel.Text = MediaWriterText.ComputerTypeLabel;
        AutomationProperties.SetName(WriterComputerChoice, MediaWriterText.ComputerTypeLabel);
        WriterSystemComputer.Text = MediaWriterText.ForOtherComputer;
        FollowLetter(WriterSystemTile, WriterSystemLetter);
        AutomationProperties.SetName(WriterVersionChoice, MediaWriterText.VersionLabel);
        WriterSystemScreenshots.Content = MediaWriterText.SeeScreenshots;
        // The logos are chosen per theme.
        ActualThemeChanged += (_, _) => { shownList = default; shownListing = null; Render(); };
    }

    // Draws a listing's logo over its letter, with the window's ImageLook
    // checks; the letter stays when there is none to show.
    public Action<XamlImage, TextBlock, Listing>? ShowLogo { get; set; }

    // The person wants the systems for this computer.
    public event Action? MoveRequested;

    // The person wants the report of a failure on one of the writer's screens.
    public event Action? ReportRequested;

    private void Report_Click(object sender, RoutedEventArgs args) => ReportRequested?.Invoke();

    public void OfferMove(bool available) => WriterThisComputerPanel.Visibility = available ? Visibility.Visible : Visibility.Collapsed;

    private void Move_Click(object sender, RoutedEventArgs args) => MoveRequested?.Invoke();

    // Starts reading the catalog the first time the mode is shown. Links
    // that arrived before are opened once it has loaded.
    public void Start(MediaWriterFlow writer)
    {
        if (flow is not null) return;
        flow = writer;
        flow.Changed += () => DispatcherQueue.TryEnqueue(Render);
        Render();
        _ = flow.LoadAsync();
    }

    private void Render()
    {
        if (flow is not { } model) return;
        rendering = true;
        try
        {
            var screen = model.Screen;
            WriterLinkMessage.Message = model.LinkMessage;
            WriterLinkMessage.Severity = model.LinkRefused ? InfoBarSeverity.Warning : InfoBarSeverity.Informational;
            WriterLinkMessage.IsOpen = model.LinkMessage.Length != 0;
            WriterLoadingPanel.Visibility = screen is WriterScreen.Loading or WriterScreen.CatalogFailed ? Visibility.Visible : Visibility.Collapsed;
            WriterChoosePanel.Visibility = screen == WriterScreen.Choose ? Visibility.Visible : Visibility.Collapsed;
            WriterConfirmPanel.Visibility = screen == WriterScreen.Confirm ? Visibility.Visible : Visibility.Collapsed;
            WriterProgressPanel.Visibility = screen == WriterScreen.Working ? Visibility.Visible : Visibility.Collapsed;
            WriterResultPanel.Visibility = screen is WriterScreen.Done or WriterScreen.Failed or WriterScreen.Cancelled ? Visibility.Visible : Visibility.Collapsed;

            WriterLoadingBar.Visibility = screen == WriterScreen.Loading ? Visibility.Visible : Visibility.Collapsed;
            WriterLoadingText.Text = screen == WriterScreen.CatalogFailed ? model.Problem : "Reading the list of installer images…";
            WriterRetryCatalogButton.Visibility = screen == WriterScreen.CatalogFailed ? Visibility.Visible : Visibility.Collapsed;
            WriterCatalogReportButton.Visibility = screen == WriterScreen.CatalogFailed ? Visibility.Visible : Visibility.Collapsed;
            WriterResultReportButton.Visibility = screen == WriterScreen.Failed ? Visibility.Visible : Visibility.Collapsed;

            if (!ReferenceEquals(shownImages, model.Images)) { shownImages = model.Images; WriterImageChoice.ItemsSource = model.Images; }
            WriterImageChoice.SelectedItem = model.SelectedImage;
            WriterRunsOn.Text = MediaWriterText.StickRunsOn(model.StickPlatform, MediaWriterFlow.HostPlatform());
            // Plain words on screen. The image names and the checksum stay
            // in the tooltip and the help text for those who look for them.
            WriterSourceText.Text = model.SelectedImage is null ? "Choose an installer image." : model.SourceCell.Length != 0
                ? "The app downloads a ready-made installer, checks it, then writes it to the USB stick."
                : model.SelectedImage.System is { } system
                ? MediaWriterText.SystemAbout(system)
                : model.SelectedImage.Bootables is { } listed
                ? MediaWriterText.SourceAbout(listed)
                : "The app makes the installer on this PC, then writes it to the USB stick.";
            WriterImageChoice.Header = MediaWriterText.ImageListName(model.SelectedImage);
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(WriterImageChoice, MediaWriterText.ImageListName(model.SelectedImage));
            WriterDriveHelp.Text = MediaWriterText.DriveHelp(model.SelectedImage);
            string source = model.SelectedImage is null ? "" : model.SourceCell.Length != 0
                ? $"{model.SourceCell}{(model.SourceDigest.Length != 0 ? $" ({model.SourceDigest})" : "")}"
                : model.SelectedImage.Bootables is { } pinned ? $"{pinned.Image} ({pinned.Digest})"
                : model.SelectedImage.System is { } other ? $"{other.File} ({other.From})"
                : model.SelectedImage.Target.Image;
            ToolTipService.SetToolTip(WriterSourceText, source.Length == 0 ? null : source);
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(WriterSourceText, source);
            // What was tested, or why the image counts as not tested.
            string note = model.SelectedImage?.Target.TestNote ?? "";
            WriterUntestedWarning.Title = MediaWriterText.UntestedWarning;
            WriterUntestedWarning.Message = note;
            WriterUntestedWarning.IsOpen = model.SelectedUntested;
            WriterUntestedWarning.Visibility = model.SelectedUntested ? Visibility.Visible : Visibility.Collapsed;
            WriterTestNote.Text = string.Join(" ", new[] { model.SelectedUntested ? "" : note, model.TestedOn.Length != 0 ? $"Test results from {model.TestedOn}." : "" }.Where(part => part.Length != 0));
            WriterTestNote.Visibility = WriterTestNote.Text.Length != 0 ? Visibility.Visible : Visibility.Collapsed;
            if (!ReferenceEquals(shownDrives, model.Drives)) { shownDrives = model.Drives; WriterDriveChoice.ItemsSource = model.Drives; }
            WriterDriveChoice.SelectedItem = model.SelectedDrive;
            WriterDriveStatus.Text = model.ReadingDrives ? "Looking for USB sticks…"
                : model.Problem.Length != 0 ? model.Problem
                : model.Drives.Count == 0 ? "No USB stick found. Plug one in, then choose Refresh drives."
                : model.SelectedDrive is null ? "Choose a USB stick."
                : model.DriveTooSmall ? MediaWriterText.DriveTooSmall(model.SelectedImage!.System!) : "";
            WriterRefreshDrivesButton.IsEnabled = !model.ReadingDrives;
            WriterContinueButton.IsEnabled = model.CanContinue;

            if (screen == WriterScreen.Confirm && model.SelectedImage is { } image && model.SelectedDrive is { } drive)
                WriterEraseWarning.Text = MediaWriterText.EraseWarning(image, drive, model.SelectedUntested);

            WriterProgressTitle.Text = model.ProgressTitle;
            WriterProgressMessage.Text = model.ProgressMessage;
            WriterProgressBar.IsIndeterminate = model.ProgressFraction is null;
            WriterProgressBar.Value = (model.ProgressFraction ?? 0) * 100;
            WriterCancelButton.IsEnabled = screen == WriterScreen.Working && model.Stage != WriterStage.Cancelling;

            if (model.Outcome is { } outcome)
            {
                (WriterResultTitle.Text, WriterResultBody.Text) = screen switch
                {
                    WriterScreen.Done => (MediaWriterText.DoneTitle(model.SelectedImage), MediaWriterText.DoneBody(model.SelectedImage, model.Written!)),
                    WriterScreen.Cancelled => ("Writing cancelled", "You cancelled the write. If the app had started to write the USB stick, write it again before you use it."),
                    _ => (MediaWriterText.FailureTitle(outcome, model.SelectedImage), outcome.Message),
                };
            }
            WriterDetails.Text = string.Join(Environment.NewLine, model.Details);
            WriterDetails.Visibility = model.Details.Count == 0 ? Visibility.Collapsed : Visibility.Visible;

            WriterOwnImageArea.Visibility = model.OffersOwnImage ? Visibility.Visible : Visibility.Collapsed;
            WriterOwnImageField.IsEnabled = WriterOwnImageSigner.IsEnabled = WriterOwnImageCheck.IsEnabled = !model.CheckingOwnImage;
            WriterOwnImageStatus.Text = model.CheckingOwnImage ? MediaWriterText.OwnImageChecking : model.OwnImageProblem;

            RenderSystems(model);

            // Keyboard focus follows the step, starting on its safe control.
            if (shownScreen != screen)
            {
                shownScreen = screen;
                Control? focus = screen switch
                {
                    // A link may open a page as the step comes back.
                    WriterScreen.Choose => model.PickedListing is null ? WriterImageChoice : WriterSystemBackButton,
                    WriterScreen.Confirm => WriterBackButton,
                    WriterScreen.Working => WriterCancelButton,
                    WriterScreen.Done or WriterScreen.Failed or WriterScreen.Cancelled => WriterStartOverButton,
                    WriterScreen.CatalogFailed => WriterRetryCatalogButton,
                    _ => null,
                };
                focus?.Focus(FocusState.Programmatic);
            }
        }
        finally { rendering = false; }
    }

    private void RenderSystems(MediaWriterFlow model)
    {
        WriterSystemsPanel.Visibility = model.Listings.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        var picked = model.PickedListing;
        // The page stands alone: the rest of the step goes while it is open.
        bool closed = pageOpen && picked is null;
        // Focus inside a part that goes away must move to one that stays.
        bool hidesFocus = picked is null ? HoldsFocus(WriterSystemPage)
            : HoldsFocus(WriterStickStep) || HoldsFocus(WriterSystemList) || HoldsFocus(WriterThisComputerArea);
        pageOpen = picked is not null;
        var others = picked is null ? Visibility.Visible : Visibility.Collapsed;
        // The title is shared by every screen of the writer.
        WriterHeading.Visibility = model.PageShown ? Visibility.Collapsed : Visibility.Visible;
        WriterStickStep.Visibility = others;
        WriterSystemList.Visibility = others;
        WriterThisComputerArea.Visibility = others;
        WriterSystemPage.Visibility = picked is null ? Visibility.Collapsed : Visibility.Visible;
        // A pass, or a newer choice, closes the page: the image names what is
        // selected. Back moves focus to the row after this.
        if ((closed || hidesFocus) && model.Screen == WriterScreen.Choose)
        {
            WriterChoosePanel.UpdateLayout();
            (picked is null ? (Control)WriterImageChoice : WriterSystemBackButton).Focus(FocusState.Programmatic);
        }
        if (!ReferenceEquals(shownDesktops, model.Listings))
        {
            shownDesktops = model.Listings;
            WriterDesktopChoice.ItemsSource = SystemList.Desktops(model.Listings).Prepend(new CatalogLabel("", MediaWriterText.PickAnyDesktop)).ToArray();
            WriterDesktopChoice.SelectedIndex = 0;
        }
        RenderList(model.Listings);
        if (picked is not null && picked != shownListing) RenderPage(model.Listings, picked);
        shownListing = picked;
        if (picked is not null)
            WriterComputerChoice.SelectedItem = (WriterComputerChoice.ItemsSource as CatalogLabel[])?.FirstOrDefault(kind => kind.Id == model.PlatformOf(picked));
        WriterSystemContinueButton.IsEnabled = !model.CheckingListing;
        WriterSystemStatus.Text = model.CheckingListing ? MediaWriterText.CheckingSignature : model.ListingProblem;
    }

    private bool HoldsFocus(UIElement part)
    {
        if (part.Visibility != Visibility.Visible || XamlRoot is null) return false;
        var element = Microsoft.UI.Xaml.Input.FocusManager.GetFocusedElement(XamlRoot) as DependencyObject;
        while (element is not null && element != part) element = Microsoft.UI.Xaml.Media.VisualTreeHelper.GetParent(element);
        return element is not null;
    }

    // Built again only when what it shows changes: a render per progress
    // step would lose the person's place.
    private void RenderList(IReadOnlyList<Listing> listings)
    {
        string desktop = (WriterDesktopChoice.SelectedItem as CatalogLabel)?.Id ?? "";
        string search = WriterSystemSearch.Text;
        if (shownList == (listings, desktop, search)) return;
        shownList = (listings, desktop, search);
        var shown = SystemList.Shown(listings, desktop, search);
        WriterSystemGroups.Children.Clear();
        AddGroup(MediaWriterText.NewHere, MediaWriterText.NewHereBody, shown.NewHere);
        foreach (var family in shown.Families) AddGroup(family.Name, family.Summary, family.Systems);
        WriterNoMatch.Visibility = shown.NewHere.Count == 0 && shown.Families.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private void AddGroup(string name, string summary, IReadOnlyList<SystemGroup> systems)
    {
        if (systems.Count == 0) return;
        var heading = new TextBlock { Text = name, TextWrapping = TextWrapping.Wrap, Style = (Style)Application.Current.Resources["BodyStrongTextBlockStyle"] };
        AutomationProperties.SetHeadingLevel(heading, Microsoft.UI.Xaml.Automation.Peers.AutomationHeadingLevel.Level4);
        WriterSystemGroups.Children.Add(heading);
        if (summary.Length != 0) WriterSystemGroups.Children.Add(new TextBlock { Text = summary, TextWrapping = TextWrapping.Wrap });
        foreach (var system in systems) WriterSystemGroups.Children.Add(Row(system.First));
    }

    private Button Row(Listing listing)
    {
        var letter = new TextBlock { Text = Letter(listing), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
        var logo = new XamlImage { Visibility = Visibility.Collapsed };
        var tile = new Microsoft.UI.Xaml.Shapes.Ellipse();
        AutomationProperties.SetAccessibilityView(tile, Microsoft.UI.Xaml.Automation.Peers.AccessibilityView.Raw);
        FollowLetter(tile, letter);
        ShowTile(tile, letter, listing);
        var mark = new Grid { Width = 32, Height = 32 };
        mark.Children.Add(tile);
        mark.Children.Add(letter);
        mark.Children.Add(logo);
        ShowLogo?.Invoke(logo, letter, listing);

        string[] lines = new[] { listing.Summary, listing.Facts }.Concat(MediaWriterText.ListingRowTags(listing)).Where(line => line.Length != 0).ToArray();
        var words = new StackPanel();
        words.Children.Add(new TextBlock { Text = listing.Name, TextWrapping = TextWrapping.Wrap, Style = (Style)Application.Current.Resources["BodyStrongTextBlockStyle"] });
        var tags = MediaWriterText.ListingRowTags(listing);
        foreach (string line in lines)
        {
            var text = new TextBlock { Text = line, TextWrapping = TextWrapping.Wrap };
            if (tags.Contains(line)) text.Style = TagStyle(line);
            words.Children.Add(text);
        }

        var content = new Grid { ColumnSpacing = 12 };
        content.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        content.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        Grid.SetColumn(words, 1);
        content.Children.Add(mark);
        content.Children.Add(words);

        var row = new Button { Content = content, HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch };
        AutomationProperties.SetAutomationId(row, "WriterSystem:" + listing.Id);
        AutomationProperties.SetName(row, listing.Name);
        AutomationProperties.SetHelpText(row, string.Join(". ", lines));
        row.Click += (_, _) =>
        {
            flow?.SelectListing(listing.Id);
            DispatcherQueue.TryEnqueue(() => WriterSystemContinueButton.Focus(FocusState.Programmatic));
        };
        return row;
    }

    private void RenderPage(IReadOnlyList<Listing> listings, Listing listing)
    {
        WriterSystemFamily.Text = listing.FamilyName;
        WriterSystemName.Text = listing.Name;
        WriterSystemSummary.Text = listing.Summary;
        WriterSystemTag.Text = MediaWriterText.ListingTag(listing);
        WriterSystemTag.Style = TagStyle(WriterSystemTag.Text);
        WriterSystemTag.Visibility = WriterSystemTag.Text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        var versions = SystemList.Versions(listing.Id, listings)
            .Select(version => new CatalogLabel(version.Id, version.Variant.Length == 0 ? MediaWriterText.StandardVersion : version.Variant)).ToArray();
        WriterVersionChoice.ItemsSource = versions;
        WriterVersionChoice.SelectedItem = versions.FirstOrDefault(version => version.Id == listing.Id);
        WriterVersionRow.Visibility = versions.Length > 1 ? Visibility.Visible : Visibility.Collapsed;
        WriterComputerChoice.ItemsSource = listing.Platforms.Select(platform => new CatalogLabel(platform, MediaWriterText.PlatformLabel(platform))).ToArray();
        WriterComputerRow.Visibility = listing.Platforms.Count > 1 ? Visibility.Visible : Visibility.Collapsed;
        WriterSystemFacts.Children.Clear();
        foreach (var (label, value) in MediaWriterText.PageFacts(listing)) WriterSystemFacts.Children.Add(Fact(label, value));
        WriterSystemNote.Text = listing.VariantNote;
        WriterSystemNote.Visibility = listing.VariantNote.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        WriterSystemScreenshots.NavigateUri = listing.Page;
        WriterSystemLetter.Text = Letter(listing);
        WriterSystemLetter.Visibility = Visibility.Visible;
        WriterSystemLogo.Source = null;
        WriterSystemLogo.Visibility = Visibility.Collapsed;
        ApplyPageLook(listing);
        ShowTile(WriterSystemTile, WriterSystemLetter, listing);
        ShowLogo?.Invoke(WriterSystemLogo, WriterSystemLetter, listing);
    }

    private Grid Fact(string label, string value)
    {
        var row = new Grid { ColumnSpacing = 12, Padding = new Thickness(0, 8, 0, 8) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        var words = new TextBlock { Text = value, TextWrapping = TextWrapping.Wrap, TextAlignment = TextAlignment.Right, Opacity = highContrast ? 1 : 0.8 };
        Grid.SetColumn(words, 1);
        row.Children.Add(new TextBlock { Text = label });
        row.Children.Add(words);
        return row;
    }

    // The system's own colour on the Continue button and the screenshots link.
    // With none, the window's accent stays.
    private void ApplyPageLook(Listing listing)
    {
        var look = ImageLook.PageLook(listing.Color, ActualTheme == ElementTheme.Dark, highContrast);
        static SolidColorBrush Brush(BrandColor c) => new(Microsoft.UI.ColorHelper.FromArgb(255, c.R, c.G, c.B));
        static void Set(Control control, string key, BrandColor? color)
        {
            if (color is { } chosen) control.Resources[key] = Brush(chosen);
            else control.Resources.Remove(key);
        }
        foreach (string part in new[] { "Background", "BorderBrush" })
        {
            Set(WriterSystemContinueButton, "AccentButton" + part, look?.Button.Fill);
            Set(WriterSystemContinueButton, $"AccentButton{part}PointerOver", look?.Button.PointerOver);
            Set(WriterSystemContinueButton, $"AccentButton{part}Pressed", look?.Button.Pressed);
        }
        foreach (string state in new[] { "", "PointerOver", "Pressed" })
        {
            Set(WriterSystemContinueButton, "AccentButtonForeground" + state, look?.Button.Label);
            Set(WriterSystemScreenshots, "HyperlinkButtonForeground" + state, look?.Link);
        }
        // Controls read theme resources when the theme changes.
        foreach (var control in new Control[] { WriterSystemContinueButton, WriterSystemScreenshots })
        {
            control.RequestedTheme = ActualTheme == ElementTheme.Dark ? ElementTheme.Light : ElementTheme.Dark;
            control.RequestedTheme = ElementTheme.Default;
        }
    }

    private void ShowTile(Microsoft.UI.Xaml.Shapes.Ellipse tile, TextBlock letter, Listing listing)
    {
        var color = ImageLook.LetterTile(listing.Color, highContrast);
        tile.Fill = color is { } c ? new SolidColorBrush(Microsoft.UI.ColorHelper.FromArgb(255, c.R, c.G, c.B)) : null;
        if (color is null) letter.ClearValue(TextBlock.ForegroundProperty);
        else letter.Foreground = new SolidColorBrush(Microsoft.UI.Colors.White);
    }

    // A logo takes the letter's place, and the disc behind it.
    private static void FollowLetter(UIElement tile, TextBlock letter) =>
        letter.RegisterPropertyChangedCallback(UIElement.VisibilityProperty, (_, _) => tile.Visibility = letter.Visibility);

    private Style TagStyle(string tag) => (Style)Resources[tag == MediaWriterText.GoodFirstDesktop ? "GoodFirstTagStyle" : "PreviewTagStyle"];

    private static string Letter(Listing listing) => listing.Name.Length == 0 ? "" : listing.Name[..1].ToUpperInvariant();

    private void SystemSearch_TextChanged(object sender, TextChangedEventArgs args)
    {
        if (!rendering) Render();
    }

    private void DesktopChoice_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!rendering) Render();
    }

    private void VersionChoice_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!rendering && WriterVersionChoice.SelectedItem is CatalogLabel version) flow?.SelectListing(version.Id);
    }

    private void ComputerChoice_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!rendering && WriterComputerChoice.SelectedItem is CatalogLabel kind) flow?.SelectPlatform(kind.Id);
    }

    private void SystemBack_Click(object sender, RoutedEventArgs args)
    {
        if (flow?.PickedListing is not { } left) return;
        flow.SelectListing(null);
        // After the render that shows the list again.
        DispatcherQueue.TryEnqueue(() => FocusRow(left.Id));
    }

    // Back to the person's place in the list, or to the search box when the
    // filter hides that system.
    private void FocusRow(string id)
    {
        if (flow is not { } model) return;
        var (listings, desktop, search) = shownList;
        string? row = listings is null ? null : SystemList.RowOf(id, model.Listings, SystemList.Shown(listings, desktop, search));
        Control focus = WriterSystemGroups.Children.OfType<Button>()
            .FirstOrDefault(button => AutomationProperties.GetAutomationId(button) == "WriterSystem:" + row) is { } found ? found : WriterSystemSearch;
        WriterSystemList.UpdateLayout();
        focus.Focus(FocusState.Programmatic);
    }

    private async void SystemContinue_Click(object sender, RoutedEventArgs args)
    {
        if (flow is not null) await flow.OpenListingAsync();
    }

    private void ImageChoice_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!rendering) flow?.SelectImage((WriterImageChoice.SelectedItem as WriterImage)?.TargetId);
    }

    private void OwnImage_Click(object sender, RoutedEventArgs args)
    {
        bool open = WriterOwnImagePanel.Visibility == Visibility.Collapsed;
        WriterOwnImagePanel.Visibility = open ? Visibility.Visible : Visibility.Collapsed;
        if (!open) { flow?.CloseOwnImage(); return; }
        WriterOwnImagePanel.UpdateLayout();
        WriterOwnImageField.Focus(FocusState.Programmatic);
    }

    // ghcr.io/OWNER/NAME names its repository, until the person says otherwise.
    private void OwnImageField_TextChanged(object sender, TextChangedEventArgs args)
    {
        if (WriterOwnImageSigner.Text != filledSigner) return;
        filledSigner = CustomImage.DefaultSigner(WriterOwnImageField.Text.Trim());
        WriterOwnImageSigner.Text = filledSigner;
    }

    private async void OwnImageCheck_Click(object sender, RoutedEventArgs args)
    {
        if (flow is not null) await flow.CheckOwnImageAsync(WriterOwnImageField.Text, WriterOwnImageSigner.Text);
    }

    private void DriveChoice_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!rendering) flow?.SelectDrive((WriterDriveChoice.SelectedItem as WriterDrive)?.Id);
    }

    private async void RetryCatalog_Click(object sender, RoutedEventArgs args)
    {
        if (flow is not null) await flow.LoadAsync();
    }

    private async void RefreshDrives_Click(object sender, RoutedEventArgs args)
    {
        if (flow is not null) await flow.RefreshDrivesAsync();
    }

    private void Continue_Click(object sender, RoutedEventArgs args) => flow?.Continue();

    private void Back_Click(object sender, RoutedEventArgs args) => flow?.Back();

    private async void Erase_Click(object sender, RoutedEventArgs args)
    {
        if (flow is not null) await flow.WriteAsync();
    }

    private void Cancel_Click(object sender, RoutedEventArgs args) => flow?.Cancel();
}
