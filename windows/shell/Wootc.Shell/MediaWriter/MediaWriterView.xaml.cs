using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Wootc.Shell.Core.MediaWriter;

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

    public MediaWriterView()
    {
        InitializeComponent();
        WriterHeading.Text = MediaWriterText.WriteMode;
        WriterOtherComputerHeading.Text = MediaWriterText.ForOtherComputer;
        WriterRunsOn.Text = MediaWriterText.StickRunsOn(MediaWriterFlow.HostPlatform());
        WriterThisComputerHeading.Text = MediaWriterText.ForThisComputer;
        WriterMoveButton.Content = MediaWriterText.MoveInstead;
    }

    // The person wants the systems for this computer.
    public event Action? MoveRequested;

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

            if (!ReferenceEquals(shownImages, model.Images)) { shownImages = model.Images; WriterImageChoice.ItemsSource = model.Images; }
            WriterImageChoice.SelectedItem = model.SelectedImage;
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

            // Keyboard focus follows the step, starting on its safe control.
            if (shownScreen != screen)
            {
                shownScreen = screen;
                Control? focus = screen switch
                {
                    WriterScreen.Choose => WriterImageChoice,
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

    private void ImageChoice_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!rendering) flow?.SelectImage((WriterImageChoice.SelectedItem as WriterImage)?.TargetId);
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
