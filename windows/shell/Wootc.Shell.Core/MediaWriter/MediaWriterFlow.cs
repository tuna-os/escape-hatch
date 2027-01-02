using System.Globalization;
using System.Runtime.InteropServices;

namespace Wootc.Shell.Core.MediaWriter;

public enum WriterScreen { Loading, CatalogFailed, Choose, Confirm, Working, Done, Failed, Cancelled }
public enum WriterStage { None, Staging, Writing, Cancelling }

public sealed record WriterImage(string TargetId, string Label, CatalogTarget Target, WriterBootables? Bootables = null, HelperSystem? System = null)
{
    // An image that is not in the catalog has an installer only when the
    // helper says it adds one (`installer`, helper/PROTOCOL.md).
    public bool MayLackInstaller => Bootables is { Installer: false };
}
// A Bootables listing that check-image --bootables accepted: the image the
// signed Bootables catalog names, and the repository that signed it.
// Platform is the --platform of its check, "" for the helper's default. An
// image that the person typed has the same facts, with Listing "" and the
// Signer they named, OWNER/NAME or OWNER/NAME@BRANCH.
public sealed record WriterBootables(string Listing, string Image, string Digest, string SignedBy, bool Installer = false, string Platform = "", string Signer = "")
{
    public bool Typed => Signer.Length != 0;
}
public sealed record WriterDrive(string Id, string Label, HelperDrive Drive);

// The "Write a USB Installer" mode: pick an image and a USB stick, confirm
// the erase, then the helper stages the image (medium for a linked cell,
// system for another project's own installer, build otherwise) and writes it elevated with a read-back check. All state
// the window shows comes from here; the window only renders it.
public sealed class MediaWriterFlow
{
    private readonly IMediaHelper helper;
    private readonly string cacheDirectory;
    private readonly string hostPlatform;
    private HelperCatalog? catalog;
    private LaunchRequest? pendingLink;
    private LaunchRequest? linkedSource;
    private string? pendingImage;
    private CancellationTokenSource? job;
    private CancellationTokenSource? bootablesCheck;
    private int bootablesGeneration;
    // The running check was chosen in the list, not opened from a link.
    private bool checkingPicked;
    // The running check is of an image that the person typed.
    private bool checkingOwn;
    // The open page is a link's, so a newer choice closes it.
    private bool pageFromLink;
    // A link passed before the list arrived; its page opens with the list.
    private string? waitingPage;
    // The running link check is to open its page when it passes.
    private bool pageWanted;
    // The kind of computer picked on the open page; "" when not picked.
    private string pickedPlatform = "";
    private readonly string bootablesRefusal;
    private readonly string systemsRefusal;
    private bool loadingCatalog;
    private readonly List<string> details = [];

    // bootablesRefusal, when not "", refuses every link to a Bootables listing
    // with that message and leaves the list out. systemsRefusal does the same
    // for the other systems; null takes bootablesRefusal (ChoiceRefusals).
    public MediaWriterFlow(IMediaHelper helper, string cacheDirectory, string hostPlatform, string bootablesRefusal = "", string? systemsRefusal = null)
    {
        this.helper = helper;
        this.cacheDirectory = cacheDirectory;
        this.hostPlatform = hostPlatform;
        this.bootablesRefusal = bootablesRefusal;
        this.systemsRefusal = systemsRefusal ?? bootablesRefusal;
    }

    public event Action? Changed;
    public WriterScreen Screen { get; private set; } = WriterScreen.Loading;
    public WriterStage Stage { get; private set; }
    // The erase question, the write and a system's page have their own way
    // back (Back, Cancel). The window's Back button, which leaves the writer,
    // is not shown then.
    public bool OffersLeave => Screen is not (WriterScreen.Confirm or WriterScreen.Working) && !PageShown;
    public IReadOnlyList<WriterImage> Images { get; private set; } = [];
    public WriterImage? SelectedImage { get; private set; }
    // The selected image is one that no test has installed.
    public bool SelectedUntested => SelectedImage?.Target.Untested == true;
    // When the test results were read, "" when the catalog does not say.
    public string TestedOn => DateTimeOffset.TryParse(catalog?.GeneratedAt, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var read)
        ? read.UtcDateTime.ToString("D", CultureInfo.CurrentCulture) : "";
    public IReadOnlyList<WriterDrive> Drives { get; private set; } = [];
    public WriterDrive? SelectedDrive { get; private set; }
    public bool ReadingDrives { get; private set; }
    // Why the catalog or the drive list could not be read; "" otherwise.
    public string Problem { get; private set; } = "";
    // What happened to the last link: its refusal, or what it opened.
    public string LinkMessage { get; private set; } = "";
    public bool LinkRefused { get; private set; }
    // True while the helper checks a Bootables listing from a link.
    public bool CheckingLink { get; private set; }
    // The check of the last Bootables link; complete when there is none.
    public Task LinkCheck { get; private set; } = Task.CompletedTask;
    // The Bootables list; empty when it was not or could not be read.
    public IReadOnlyList<Listing> Listings { get; private set; } = [];
    // The system whose page is open, or null for the list.
    public Listing? PickedListing { get; private set; }
    public bool CheckingListing => CheckingLink && checkingPicked;
    public bool CheckingOwnImage => CheckingLink && checkingOwn;
    // Why the typed image could not be used; "" otherwise.
    public string OwnImageProblem { get; private set; } = "";
    // An organization that limits the systems, and a brand with its own
    // catalog, have no such choice (ChoiceRefusals.Bootables). hideCustomImage
    // in a brand without a catalog is about a move of this computer, not about
    // a stick: the released app offers it (decided by the maintainer, #950).
    public bool OffersOwnImage => bootablesRefusal.Length == 0;
    // The system page is on screen, in place of the rest of the writer.
    public bool PageShown => Screen == WriterScreen.Choose && PickedListing is not null;
    // Why the open system could not be used; "" otherwise.
    public string ListingProblem { get; private set; } = "";
    // The helper's phase of the last progress event of this write.
    public string Phase { get; private set; } = "";
    public string ProgressTitle { get; private set; } = "";
    public string ProgressMessage { get; private set; } = "";
    public double? ProgressFraction { get; private set; }
    public HelperOutcome? Outcome { get; private set; }
    public HelperDone? Written { get; private set; }
    public IReadOnlyList<string> Details => details;
    // The cell the selected image is fetched from ("" = an ISO build).
    public string SourceCell => linkedSource is { } source && source.TargetId == SelectedImage?.TargetId ? source.Cell : "";
    public string SourceDigest => SourceCell.Length != 0 ? linkedSource!.Digest : "";
    public bool CanContinue => Screen == WriterScreen.Choose && SelectedImage is not null && SelectedDrive is not null && !ReadingDrives && !DriveTooSmall;
    // The stick cannot hold the selected system's installer.
    public bool DriveTooSmall => SelectedImage?.System is { } system && SelectedDrive is { } drive && drive.Drive.SizeBytes < system.Bytes;
    public string StagedPath => Path.Combine(cacheDirectory, SourceCell.Length != 0 ? "staged.img" : "staged.iso");

    public static string HostPlatform() => RuntimeInformation.OSArchitecture == Architecture.Arm64 ? "linux/arm64" : "linux/amd64";

    public async Task LoadAsync()
    {
        if (catalog is not null || loadingCatalog) return;
        loadingCatalog = true;
        Screen = WriterScreen.Loading;
        Problem = "";
        Raise();
        var outcome = await helper.RunAsync(["catalog"], false, _ => { }, CancellationToken.None);
        loadingCatalog = false;
        if (outcome.Result is not HelperCatalog received || !outcome.Succeeded)
        {
            Problem = $"The list of installer images could not be read: {outcome.Message}";
            Screen = WriterScreen.CatalogFailed;
            Raise();
            return;
        }
        catalog = received;
        Images = CatalogImages();
        SelectedImage = DefaultImage();
        Screen = WriterScreen.Choose;
        if (pendingLink is { } link) { pendingLink = null; Apply(link); }
        if (pendingImage is { } wanted) { pendingImage = null; Preselect(wanted); }
        Raise();
        await RefreshDrivesAsync();
        await LoadSystemsAsync();
        await LoadListingsAsync();
    }

    // The images for this PC, the tested ones first.
    private WriterImage[] CatalogImages() => catalog!.Targets
        .Where(IsDefaultChoice).OrderBy(target => target.Untested)
        .Select(target => new WriterImage(target.Id, Label(target, false), target)).ToArray();

    // The catalog default, unless it is untested and a tested image is listed.
    private WriterImage? DefaultImage() =>
        Images.FirstOrDefault(image => image.TargetId == catalog!.DefaultTarget && !image.Target.Untested) ?? Images.FirstOrDefault();

    // The systems that are not bootc images follow the TunaOS images in the
    // list. Without them the rest of the app still works, so a failure here
    // is not reported; a link to one of them reports its own.
    private async Task LoadSystemsAsync()
    {
        if (systemsRefusal.Length != 0) return;
        var outcome = await helper.RunAsync(["systems"], false, _ => { }, CancellationToken.None);
        if (!outcome.Succeeded || outcome.Result is not HelperSystems received) return;
        var known = Images.Select(image => image.TargetId).ToHashSet(StringComparer.Ordinal);
        Images = [.. Images, .. received.Systems.Select(SystemImage).Where(image => !known.Contains(image.TargetId)).OrderBy(image => image.Label, StringComparer.OrdinalIgnoreCase)];
        Raise();
    }

    // The other projects' images, for the list. As with the systems, a
    // failure leaves the TunaOS images to choose from.
    private async Task LoadListingsAsync()
    {
        if (bootablesRefusal.Length != 0) return;
        var outcome = await helper.RunAsync(["listings", "--all-platforms"], false, _ => { }, CancellationToken.None);
        if (!outcome.Succeeded || outcome.Result is not HelperListings received) return;
        Listings = received.Listings;
        // Only while the link's system is still the selected one.
        if (waitingPage is { } wanted && SelectedImage?.Bootables?.Listing == wanted) OpenLinkPage(wanted);
        waitingPage = null;
        Raise();
    }

    // The page of a link's system, as the Mac app opens it.
    private void OpenLinkPage(string listing)
    {
        ListingProblem = "";
        pickedPlatform = "";
        PickedListing = Listings.FirstOrDefault(candidate => candidate.Id == listing);
        pageFromLink = PickedListing is not null;
    }

    private void CloseLinkPage()
    {
        waitingPage = null;
        if (pageFromLink) ClosePage();
    }

    private void ClosePage()
    {
        pageFromLink = false;
        PickedListing = null;
        pickedPlatform = "";
        ListingProblem = "";
    }

    // The kind of computer that a stick of this system is for: the one picked
    // on its page, else Intel or AMD when the system has it. This PC's own
    // processor says nothing about the other computer.
    public string PlatformOf(Listing listing) => listing.Platforms.Contains(pickedPlatform) ? pickedPlatform : listing.Platforms[0];

    // Picks it on the open page. Like another version, it is a newer choice
    // than a check still running.
    public void SelectPlatform(string platform)
    {
        if (Screen != WriterScreen.Choose || PickedListing is not { } listing || !listing.Platforms.Contains(platform) || platform == PlatformOf(listing)) return;
        pickedPlatform = platform;
        SelectListing(listing.Id);
    }

    // The kind of computer that the selected image starts.
    public string StickPlatform => SelectedImage?.Target.Platform ?? hostPlatform;

    // Opens a system's page, changes its version, or goes back to the list
    // (null). This is a newer choice than any check still running.
    public void SelectListing(string? id)
    {
        if (Screen != WriterScreen.Choose) return;
        if (CheckingLink) LinkMessage = "";
        StopBootablesCheck();
        // The warning of the system being left goes with it; a newer one stays.
        if (ListingProblem.Length != 0 && LinkMessage == ListingProblem)
        {
            LinkRefused = false;
            LinkMessage = "";
        }
        ListingProblem = "";
        PickedListing = Listings.FirstOrDefault(listing => listing.Id == id);
        // Another version keeps the kind of computer only if it has that build.
        if (PickedListing?.Platforms.Contains(pickedPlatform) != true) pickedPlatform = "";
        pageFromLink = false;
        Raise();
    }

    // Checks the open system as a link to it is checked. It is selected, never
    // written.
    public Task OpenListingAsync()
    {
        if (Screen != WriterScreen.Choose || PickedListing is not { } listing || CheckingListing) return Task.CompletedTask;
        StopBootablesCheck();
        return LinkCheck = CheckBootablesAsync(listing.Id, PlatformOf(listing), picked: true);
    }

    // An image that the person typed, with the GitHub repository that must
    // have signed it. The helper checks the signature; only then is the image
    // selected, never written. A field with the wrong form never reaches the
    // helper, and no link fills in either field.
    public Task CheckOwnImageAsync(string typedImage, string typedSigner)
    {
        if (!OffersOwnImage || Screen != WriterScreen.Choose || CheckingOwnImage) return Task.CompletedTask;
        string image = typedImage.Trim(), signer = typedSigner.Trim();
        string problem = !CustomImage.IsValidImage(image) ? MediaWriterText.OwnImageForm
            : !CustomImage.IsValidSigner(signer) ? MediaWriterText.OwnImageSignerForm : "";
        if (problem.Length != 0)
        {
            OwnImageProblem = problem;
            Raise();
            return Task.CompletedTask;
        }
        StopBootablesCheck();
        return LinkCheck = CheckOwnImageSignatureAsync(image, signer);
    }

    private async Task CheckOwnImageSignatureAsync(string typed, string signer)
    {
        int generation = ++bootablesGeneration;
        using var cancel = new CancellationTokenSource();
        bootablesCheck = cancel;
        CheckingLink = true;
        checkingOwn = true;
        OwnImageProblem = "";
        LinkRefused = false;
        LinkMessage = "";
        Raise();
        HelperOutcome outcome;
        try { outcome = await helper.RunAsync(["check-image", "--image", typed, "--signed-by", signer], false, _ => { }, cancel.Token); }
        finally
        {
            if (generation == bootablesGeneration) { bootablesCheck = null; CheckingLink = false; checkingOwn = false; }
        }
        if (generation != bootablesGeneration) return;
        if (!outcome.Succeeded || outcome.Result is not HelperSignature signature || !CustomImage.Accepts(signature, typed, signer))
        {
            OwnImageProblem = outcome.Succeeded || outcome.Message.Length == 0 ? MediaWriterText.OwnImageNotChecked(CustomImage.SignerRepository(signer)) : outcome.Message;
            Raise();
            return;
        }
        string id = "image:" + signature.Image;
        var target = new CatalogTarget(id, "", "", "linux/amd64", "custom", "generic", signature.Image, 0);
        string name = signature.Image[(signature.Image.LastIndexOf('/') + 1)..];
        var image = new WriterImage(id, name, target, new WriterBootables("", signature.Image, signature.PlatformDigest, signature.SignedBy, signature.Installer, Signer: signer));
        Images = [.. Images.Where(candidate => candidate.TargetId != id), image];
        SelectedImage = image;
        LinkMessage = $"Selected {name}. {MediaWriterText.BootablesSigner(image.Bootables!)}";
        CloseLinkPage();
        ReturnToChoose();
        Raise();
    }

    // The person closed the fields: nothing may be selected after that.
    public void CloseOwnImage()
    {
        if (CheckingOwnImage) StopBootablesCheck();
        OwnImageProblem = "";
        Raise();
    }

    private void DropListingCheck()
    {
        if (CheckingOwnImage) { StopBootablesCheck(); return; }
        if (!CheckingListing) return;
        StopBootablesCheck();
        LinkMessage = "";
    }

    private static WriterImage SystemImage(HelperSystem system)
    {
        string id = "system:" + system.Id;
        return new WriterImage(id, system.Name, new CatalogTarget(id, "", "", "linux/amd64", "system", "generic", system.From, system.Bytes), System: system);
    }

    // A link or --target. Opened once the catalog is loaded; refused with a
    // visible message while a write runs, or when the catalog does not offer
    // the target. A refused link selects nothing.
    public void OpenLink(LaunchParse link)
    {
        // A migrate link is not the writer's: the window routes it to
        // "Move This Computer" instead.
        if (link.Migrate is not null) return;
        // The newest choice wins: an earlier stick offer still waiting is dropped.
        pendingImage = null;
        if (Screen == WriterScreen.Working) { Refuse("A write is running, so the link was not opened."); return; }
        if (link.Request is not { } request) { Refuse(link.Refusal ?? LaunchLink.NotABuildLink); return; }
        if (request.Bootables.Length != 0 && bootablesRefusal.Length != 0) { Refuse(bootablesRefusal); return; }
        if (request.System.Length != 0 && systemsRefusal.Length != 0) { Refuse(systemsRefusal); return; }
        if (catalog is null)
        {
            pendingLink = request;
            LinkRefused = false;
            LinkMessage = "The link opens once the list of installer images has loaded.";
            Raise();
            return;
        }
        Apply(request);
        Raise();
    }

    // "Move this PC" sends a system it cannot install here (#945). It is
    // selected when the list offers it. Otherwise nothing is selected and the
    // person is told, so no other system is written in its place.
    public void Preselect(string imageRef)
    {
        if (Screen == WriterScreen.Working) { Refuse(SelectedImage?.MayLackInstaller == true ? MediaWriterText.NoStickWhileWritingToTry : MediaWriterText.NoStickWhileWriting); return; }
        // The person asked for the stick step, so no page may cover it.
        waitingPage = null;
        ClosePage();
        if (catalog is null)
        {
            // This choice is newer than a link still waiting for the catalog.
            pendingLink = null;
            pendingImage = imageRef;
            LinkRefused = false;
            LinkMessage = "";
            Raise();
            return;
        }
        // This choice is newer than a link, checked or still being checked.
        StopBootablesCheck();
        linkedSource = null;
        SelectedImage = Images.FirstOrDefault(image => image.Target.Image == imageRef);
        LinkRefused = SelectedImage is null;
        LinkMessage = LinkRefused ? MediaWriterText.NoStickForSystem : "";
        ReturnToChoose();
        Raise();
    }

    private void Apply(LaunchRequest request)
    {
        // The newest link wins: a listing still being checked is dropped.
        StopBootablesCheck();
        CloseLinkPage();
        if (request.Bootables.Length != 0)
        {
            // A link names no kind of computer, so its page's default holds.
            // Before the list is here that is the helper's own, Intel or AMD.
            var listing = Listings.FirstOrDefault(candidate => candidate.Id == request.Bootables);
            LinkCheck = CheckBootablesAsync(request.Bootables, listing?.Platforms[0] ?? "");
            return;
        }
        if (request.System.Length != 0) { LinkCheck = CheckSystemAsync(request.System); return; }
        if (catalog!.Withheld.FirstOrDefault(candidate => candidate.Id == request.TargetId) is { } withheld)
        {
            Refuse($"This link cannot be opened. The app does not offer {request.TargetId}. {withheld.Note}".TrimEnd());
            return;
        }
        var target = catalog.Targets.FirstOrDefault(candidate => candidate.Id == request.TargetId);
        if (target is null) { Refuse($"This link cannot be opened. The catalog does not offer {request.TargetId}."); return; }
        if (request.Cell.Length != 0 && !LaunchLink.CellInNamespace(request.Cell, target.Image)) { Refuse(LaunchLink.ForeignCell); return; }
        var image = Images.FirstOrDefault(candidate => candidate.TargetId == target.Id);
        if (image is null)
        {
            // Any catalog target is accepted, including editions and
            // platforms the list does not show by default.
            image = new WriterImage(target.Id, Label(target, true), target);
            Images = [.. Images, image];
        }
        SelectedImage = image;
        linkedSource = request;
        LinkRefused = false;
        LinkMessage = request.Cell.Length == 0 ? $"Opened from a link: {image.Label}."
            : $"Opened from a link: {image.Label}, from the prepared installer image {request.Cell}.";
        ReturnToChoose();
    }

    // The helper reads the signed Bootables catalog, finds the listing and
    // checks the image's signature against the signer the catalog names.
    // Only then is the listing offered; it is selected, never written.
    private async Task CheckBootablesAsync(string listing, string platform, bool picked = false)
    {
        int generation = ++bootablesGeneration;
        using var cancel = new CancellationTokenSource();
        bootablesCheck = cancel;
        CheckingLink = true;
        checkingPicked = picked;
        pageWanted = !picked;
        ListingProblem = "";
        LinkRefused = false;
        LinkMessage = picked ? MediaWriterText.CheckingSignature : $"Checking the Bootables listing {listing}…";
        Raise();
        HelperBootables? listed = null;
        HelperOutcome outcome;
        try
        {
            outcome = await helper.RunAsync(["check-image", "--bootables", listing, .. PlatformArguments(platform)], false,
                update => { if (update is HelperBootables received) listed = received; }, cancel.Token);
        }
        finally
        {
            if (generation == bootablesGeneration) { bootablesCheck = null; CheckingLink = false; }
        }
        if (generation != bootablesGeneration) return;
        if (Screen == WriterScreen.Working) { Refuse("A write is running, so the link was not opened."); return; }
        if (!outcome.Succeeded || outcome.Result is not HelperSignature signature || listed is null
            || listed.Listing != listing || listed.Image != signature.Image || signature.SignedBy.Length == 0 || listed.Digest.Length == 0)
        {
            string problem = outcome.Succeeded || outcome.Message.Length == 0
                ? picked ? MediaWriterText.ListingNotChecked : MediaWriterText.BootablesNotChecked
                : outcome.Message;
            if (picked) ListingProblem = problem;
            Refuse(problem);
            return;
        }
        string id = "bootables:" + listing;
        string name = listed.DisplayName.Length != 0 ? listed.DisplayName : listing;
        var target = new CatalogTarget(id, "", "", platform.Length != 0 ? platform : "linux/amd64", "bootables", "generic", listed.Image, 0);
        // Every screen from here on names the image, and so the computer
        // where it is not the usual one.
        if (target.Platform != "linux/amd64" || hostPlatform != "linux/amd64") name = $"{name} · {MediaWriterText.PlatformLabel(target.Platform)}";
        var image = new WriterImage(id, name, target, new WriterBootables(listing, listed.Image, listed.Digest, signature.SignedBy, listed.Installer, platform));
        Images = [.. Images.Where(candidate => candidate.TargetId != id), image];
        SelectedImage = image;
        // The system page stands alone: a pass from it goes back to the stick
        // step, with the system selected.
        if (picked) ClosePage();
        else if (pageWanted)
        {
            if (Listings.Count == 0) waitingPage = listing;
            else OpenLinkPage(listing);
        }
        LinkRefused = false;
        LinkMessage = $"{(picked ? "Selected" : "Opened from a link:")} {name}, from Bootables. {MediaWriterText.BootablesSigner(image.Bootables!)}";
        ReturnToChoose();
        Raise();
    }

    // The helper reads the system from the signed Bootables catalog. It is
    // selected, never written.
    private async Task CheckSystemAsync(string id)
    {
        int generation = ++bootablesGeneration;
        using var cancel = new CancellationTokenSource();
        bootablesCheck = cancel;
        CheckingLink = true;
        LinkRefused = false;
        LinkMessage = $"Looking for {id} in the Bootables catalog…";
        Raise();
        HelperOutcome outcome;
        try { outcome = await helper.RunAsync(["system", "--id", id], false, _ => { }, cancel.Token); }
        finally
        {
            if (generation == bootablesGeneration) { bootablesCheck = null; CheckingLink = false; }
        }
        if (generation != bootablesGeneration) return;
        if (Screen == WriterScreen.Working) { Refuse("A write is running, so the link was not opened."); return; }
        if (!outcome.Succeeded || outcome.Result is not HelperSystem system || system.Id != id || system.From.Length == 0)
        {
            Refuse(outcome.Succeeded || outcome.Message.Length == 0 ? MediaWriterText.SystemNotChecked : outcome.Message);
            return;
        }
        var image = SystemImage(system);
        Images = [.. Images.Where(candidate => candidate.TargetId != image.TargetId), image];
        SelectedImage = image;
        LinkRefused = false;
        LinkMessage = $"Opened from a link: {image.Label}.";
        ReturnToChoose();
        Raise();
    }

    private static string[] PlatformArguments(string platform) => platform.Length == 0 ? [] : ["--platform", platform];

    private void StopBootablesCheck()
    {
        bootablesGeneration++;
        bootablesCheck?.Cancel();
        bootablesCheck = null;
        CheckingLink = false;
        checkingPicked = false;
        checkingOwn = false;
    }

    private void Refuse(string message)
    {
        LinkRefused = true;
        LinkMessage = message;
        Raise();
    }

    public void SelectImage(string? targetId)
    {
        if (Screen != WriterScreen.Choose) return;
        var chosen = Images.FirstOrDefault(image => image.TargetId == targetId);
        DropListingCheck();
        // What was said about the last choice does not hold for another one.
        // A running check still says what it is doing.
        if (chosen != SelectedImage && !CheckingLink)
        {
            LinkRefused = false;
            LinkMessage = "";
        }
        if (chosen != SelectedImage) CloseLinkPage();
        SelectedImage = chosen;
        Raise();
    }

    public void SelectDrive(string? id)
    {
        if (Screen != WriterScreen.Choose) return;
        SelectedDrive = Drives.FirstOrDefault(drive => drive.Id == id);
        Raise();
    }

    public async Task RefreshDrivesAsync()
    {
        if (Screen != WriterScreen.Choose || ReadingDrives) return;
        ReadingDrives = true;
        Problem = "";
        Raise();
        try { Directory.CreateDirectory(cacheDirectory); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { /* The helper reports the missing path. */ }
        // The disk that holds the staged image is never offered.
        var outcome = await helper.RunAsync(["drives", "--exclude", cacheDirectory], false, _ => { }, CancellationToken.None);
        ReadingDrives = false;
        if (outcome.Result is not HelperDrives received || !outcome.Succeeded)
        {
            Problem = $"The USB drives could not be listed: {outcome.Message}";
            Drives = [];
        }
        else Drives = ListDrives(received.Drives);
        // A drive that is no longer listed is no longer selected.
        SelectedDrive = Drives.FirstOrDefault(drive => drive.Id == SelectedDrive?.Id);
        Raise();
    }

    // Two sticks can share a name and a size and have no drive letter. They
    // are numbered, so the erase question says which one it means.
    private static WriterDrive[] ListDrives(IReadOnlyList<HelperDrive> found)
    {
        var drives = found.Where(drive => !drive.SystemDisk).Select(drive => new WriterDrive(drive.Id, MediaWriterText.DriveLabel(drive), drive)).ToArray();
        var shared = drives.GroupBy(drive => drive.Label).Where(group => group.Count() > 1)
            .SelectMany(group => group.Select((drive, index) => (drive.Id, Label: $"{drive.Label}, number {index + 1}")))
            .ToDictionary(entry => entry.Id, entry => entry.Label);
        return drives.Select(drive => shared.TryGetValue(drive.Id, out var label) ? drive with { Label = label } : drive).ToArray();
    }

    public void Continue()
    {
        if (!CanContinue) return;
        DropListingCheck();
        // Continue is a newer choice than a link's page still to come. The
        // link's system is selected all the same.
        pageWanted = false;
        waitingPage = null;
        Screen = WriterScreen.Confirm;
        Raise();
    }

    // From the confirmation, or after a finished, failed or cancelled write.
    public void Back()
    {
        if (Screen is not (WriterScreen.Confirm or WriterScreen.Done or WriterScreen.Failed or WriterScreen.Cancelled)) return;
        ReturnToChoose();
        Raise();
    }

    // The choice screen again, from the confirmation or from a write that
    // ended. After a write the sticks are read again: the list is old.
    private void ReturnToChoose()
    {
        if (Screen is not (WriterScreen.Confirm or WriterScreen.Done or WriterScreen.Failed or WriterScreen.Cancelled)) return;
        bool refresh = Screen != WriterScreen.Confirm;
        Screen = WriterScreen.Choose;
        Stage = WriterStage.None;
        if (refresh) _ = RefreshDrivesAsync();
    }

    // The confirmed erase: stage the image, then write it elevated.
    public async Task WriteAsync()
    {
        if (Screen != WriterScreen.Confirm || SelectedImage is not { } image || SelectedDrive is not { } drive) return;
        using var cancel = new CancellationTokenSource();
        job = cancel;
        string cell = SourceCell, digest = SourceDigest, staged = StagedPath;
        // A newer link must not change the selection under a running write.
        StopBootablesCheck();
        HelperSignature? signed = null;
        Screen = WriterScreen.Working;
        Phase = "";
        Outcome = null;
        Written = null;
        details.Clear();
        try
        {
            Directory.CreateDirectory(cacheDirectory);
            Stage = WriterStage.Staging;
            Show(cell.Length != 0 || image.System is not null ? MediaWriterText.Downloading : MediaWriterText.BuildingTitle(image), "", null);
            // A Bootables image: the helper reads the signed catalog again,
            // builds the digest the catalog names, and checks its signature.
            string[] staging = cell.Length != 0 ? ["medium", "--cell", cell, "--out", staged]
                : image.System is { } system ? ["system", "--id", system.Id, "--out", staged]
                : image.Bootables is { Typed: true } own ? ["build", "--image", own.Image, "--signed-by", own.Signer, "--out", staged]
                : image.Bootables is { } listed ? ["build", "--bootables", listed.Listing, "--out", staged, .. PlatformArguments(listed.Platform)]
                : ["build", "--target", image.TargetId, "--out", staged];
            var stagedOutcome = await helper.RunAsync(staging, false, update =>
            {
                if (update is HelperSignature signature) signed = signature;
                Receive(update);
            }, cancel.Token);
            if (!stagedOutcome.Succeeded) { Finish(stagedOutcome); return; }
            if (image.Bootables is { } shown && (signed is null || signed.SignedBy != shown.SignedBy || signed.Image != shown.Image
                || (shown.Typed && signed.PlatformDigest != shown.Digest)))
            {
                // The catalog changed since the link was checked, or the tag of
                // a typed image moved: the person saw one signer and one
                // image, so nothing else is written.
                Finish(Failure("verify-mismatch", $"The image is no longer the one that the app showed ({shown.SignedBy} signed {shown.Image}). Nothing was written. {(shown.Typed ? "Check the image again." : "Open the link or choose the system again.")}"));
                return;
            }
            var done = stagedOutcome.Done!;
            if ((cell.Length != 0 || image.System is not null) && done.Verified != true)
            {
                Finish(Failure("verify-mismatch", "The installer image did not pass its check after the download. Nothing was written."));
                return;
            }
            if (digest.Length != 0 && !string.Equals(done.Manifest, digest, StringComparison.OrdinalIgnoreCase))
            {
                Finish(Failure("verify-mismatch", $"The installer image is not the one the link names (link: {digest}, downloaded: {done.Manifest ?? "none"}). Nothing was written."));
                return;
            }
            if (cancel.IsCancellationRequested) { Finish(new(HelperOutcomeKind.Cancelled, null, null, "cancelled", "Cancelled.")); return; }
            Stage = WriterStage.Writing;
            Show(MediaWriterText.Writing, "Windows asks for administrator permission to write the USB stick.", null);
            var written = await helper.RunAsync(["write", "--iso", staged, "--device", drive.Id], true, Receive, cancel.Token);
            if (written.Succeeded && written.Done!.Verified != true)
                written = Failure("verify-mismatch", "The USB stick was written, but the helper did not confirm the read-back check. Do not use it.");
            if (written.Succeeded)
            {
                Written = written.Done;
                TryDelete(staged);
            }
            Finish(written);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            Finish(Failure("storage", $"The {(image.MayLackInstaller ? "system" : "installer")} image could not be stored in {cacheDirectory}: {error.Message}"));
        }
        finally { job = null; }
    }

    public void Cancel()
    {
        if (Screen != WriterScreen.Working || job is null || Stage == WriterStage.Cancelling) return;
        Stage = WriterStage.Cancelling;
        ProgressMessage = "Cancelling…";
        job.Cancel();
        Raise();
    }

    private void Receive(HelperEvent update)
    {
        switch (update)
        {
            case HelperProgress progress:
                if (Stage == WriterStage.Cancelling) return;
                Phase = progress.Phase;
                ProgressTitle = MediaWriterText.Phase(progress.Phase, ProgressTitle, SelectedImage);
                ProgressMessage = progress.Message;
                ProgressFraction = progress.Fraction;
                break;
            case HelperLog log when log.Message.Length != 0:
                if (details.Count == 50) details.RemoveAt(0);
                details.Add(log.Level == "warn" ? $"Warning: {log.Message}" : log.Message);
                break;
            default: return;
        }
        Raise();
    }

    private void Show(string title, string message, double? fraction)
    {
        ProgressTitle = title;
        ProgressMessage = message;
        ProgressFraction = fraction;
        Raise();
    }

    private void Finish(HelperOutcome outcome)
    {
        Outcome = outcome;
        Stage = WriterStage.None;
        Screen = outcome.Kind switch
        {
            HelperOutcomeKind.Succeeded => WriterScreen.Done,
            HelperOutcomeKind.Cancelled => WriterScreen.Cancelled,
            _ => WriterScreen.Failed,
        };
        Raise();
    }

    private static HelperOutcome Failure(string kind, string message) => new(HelperOutcomeKind.Failed, null, null, kind, message);

    private bool IsDefaultChoice(CatalogTarget target) =>
        target.Platform == hostPlatform && target.Edition == "standard" && target.Hardware == "generic";

    private string Label(CatalogTarget target, bool qualified)
    {
        string Name(IReadOnlyList<CatalogLabel> labels, string id) => labels.FirstOrDefault(label => label.Id == id)?.Label is { Length: > 0 } label ? label : id;
        // Desktop first (catalog/README.md "Display names"): "TunaOS GNOME · based on Fedora 44".
        string label = $"TunaOS {Name(catalog!.Desktops, target.Desktop)} · based on {Name(catalog.Bases, target.Base)}";
        if (qualified) label = $"{label} ({target.Edition}, {target.Hardware}, {target.Platform})";
        else if (target.Untested && target.Variant.Length != 0) label = $"{label} · {target.Variant}";
        return target.Untested ? $"{label} ({MediaWriterText.NotTested})" : label;
    }

    private void Raise() => Changed?.Invoke();

    private static void TryDelete(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}

public static class MediaWriterText
{
    // The two choices of the start page. Their names come from
    // brand/strings.json, which the Mac and Linux apps read too, so a person
    // sees one app on every computer.
    // No general screen names a system: the app offers systems of several
    // projects, and the name shows once a person picks one.
    //
    // The move installs beside Windows into root.disk, a file on the Windows
    // drive, and changes no partition. Its second line says so, because
    // "move" alone can read as replacing Windows.
    public const string MigrateMode = SwitchStrings.MigrateMode;
    public const string MigrateModeDetail = "It goes beside Windows. Your files stay.";
    public const string WriteMode = SwitchStrings.WriteMode;

    // This computer and a different one: each list of systems says which
    // computer it is for, and leads to the other list.
    public const string ForThisComputer = "For This Computer";
    public const string ForOtherComputer = "For a Different Computer";
    public const string OtherComputerDetail = "Put a system on a USB stick for a different computer.";
    public const string MoveInstead = "Move This Computer";
    public static string StickRunsOn(string platform, string thisComputer) => platform != thisComputer
        ? $"The stick starts an {PlatformLabel(platform)}, not this one."
        : platform == "linux/arm64"
        ? "The stick starts an ARM computer of the same kind as this one, this one included."
        : "The stick starts an Intel or AMD PC, this one included.";
    public const string WriteModeDetail = "Make a USB stick that installs a new system on a PC";

    public const string Downloading = "Downloading the installer image";
    public const string Building = "Building the installer image";
    public const string Writing = "Writing to the USB stick";
    public const string Verifying = "Checking the USB stick";

    // The stick from an image that may have no installer is only said to start
    // the system (#1000).
    public const string TryOnly = "The stick starts the system so that you can try it. It may have no installer.";

    public static string BuildingTitle(WriterImage? image) => image?.MayLackInstaller == true ? "Making the system to try" : Building;

    public static string ImageListName(WriterImage? image) => image?.MayLackInstaller == true ? "System image" : "Installer image";

    public static string DriveHelp(WriterImage? image) =>
        $"Choose the USB stick to erase. Disks that hold Windows or the {ImageListName(image).ToLowerInvariant()} are never listed.";

    public static string SourceAbout(WriterBootables listed) =>
        $"{BootablesSigner(listed)} The app makes the {(listed.Installer ? "installer" : "system image")} on this PC, then writes it to the USB stick."
        + (listed.Installer ? "" : " " + TryOnly);

    public static string Phase(string phase, string current, WriterImage? image = null) => phase switch
    {
        "download" => Downloading,
        "unpack" or "overlay" or "erofs" or "esp" or "iso" => BuildingTitle(image),
        "write" => Writing,
        "verify" => Verifying,
        _ => current,
    };

    public static string Size(long bytes) => bytes >= 1_000_000_000 ? $"{bytes / 1e9:0.#} GB" : $"{bytes / 1e6:0} MB";

    public static string DriveLabel(HelperDrive drive)
    {
        string name = drive.Name.Length != 0 ? drive.Name : "Unnamed drive";
        // Drive letters as Windows shows them: "E:", not "E:\".
        string letters = drive.Mounted.Count == 0 ? "" : $" ({string.Join(", ", drive.Mounted.Select(path => path.TrimEnd('\\')))})";
        return $"{name} — {Size(drive.SizeBytes)}{letters}";
    }

    // The shared label, in lower case: it shows inside "(not tested)".
    public static readonly string NotTested = SwitchStrings.NotTested.ToLowerInvariant();
    public const string UntestedWarning = SwitchStrings.UntestedWarning;

    public const string BootablesNotChecked = "This link cannot be opened. The app could not check the Bootables listing.";

    public static string BootablesSigner(WriterBootables listed) => $"{listed.SignedBy} built and signed this system. The signature shows who built it, not that it is safe or that it starts.";

    // The fields for an image of the person's own, in the Linux app's words
    // (linux/tunaos_media_writer/strings.py).
    public const string OwnImage = "Use Your Own Image";
    public const string OwnImageIntro = "Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag. Then write the GitHub repository that must have signed it, as owner/name or owner/name@branch.";
    public const string OwnImageWarning = "The signature shows only who built the image, not that it is safe or that it starts.";
    public const string OwnImageField = "Image";
    public const string OwnImageSigner = "Signed by GitHub repository";
    public const string OwnImageCheck = "Check the Image";
    public const string OwnImageChecking = "Checking who signed the image…";
    public const string OwnImageForm = "Write the image as ghcr.io/owner/name:tag or quay.io/owner/name:tag, in lowercase and without a digest.";
    public const string OwnImageSignerForm = "Write the GitHub repository that must have signed the image as owner/name or owner/name@branch.";
    public static string OwnImageNotChecked(string signer) => $"The app could not confirm that {signer} signed this image.";

    public const string NoStickForSystem = "The system you chose is not available as a USB installer here.";

    public const string NoStickWhileWriting = "The system you chose was not selected, because a USB installer was already being written.";

    public const string NoStickWhileWritingToTry = "The system you chose was not selected, because a USB stick was already being written.";

    public const string ListingNotChecked = "The app could not check this system.";

    // The words of the list, as in the Mac app (Strings.swift).
    public const string PickTitle = "Try a new desktop";
    public const string PickSubtitle = "These are complete Linux desktops. Pick one you like. Each one is signed by the people who build it.";
    public const string NewHere = "New Here?";
    public const string NewHereBody = "A good first desktop. Start with the standard version.";
    public const string PickSearch = "Search desktops and bases";
    public const string PickDesktop = "Desktop";
    public const string PickAnyDesktop = "Any Desktop";
    public const string PickNoMatch = "No desktop matches.";
    public const string PickSource = "From the Bootables catalog";
    public const string GoodFirstDesktop = "Good First Desktop";
    public const string Experimental = SwitchStrings.Preview;
    public const string VersionLabel = "Version";
    public const string StandardVersion = "Standard";
    public const string DesktopLabel = "Desktop";
    public const string BaseLabel = "Based on";
    public const string SeeScreenshots = "See Screenshots on Bootables";
    public const string CheckingSignature = "Checking who signed it…";
    public const string ComputerTypeLabel = "Computer type";
    public const string IntelOrAmdComputer = "Intel or AMD PC";
    public const string ArmComputer = "ARM PC";

    public static string PlatformLabel(string platform) => platform switch
    {
        "linux/amd64" => IntelOrAmdComputer,
        "linux/arm64" => ArmComputer,
        _ => platform,
    };

    // The labelled facts of a system's page, in the Mac app's order. A system
    // with both builds has a choice in place of the first one.
    public static IReadOnlyList<(string Label, string Value)> PageFacts(Listing listing) =>
        [.. listing.Platforms.Count > 1 ? Array.Empty<(string, string)>() : [(ComputerTypeLabel, PlatformLabel(listing.Platforms[0]))],
            (DesktopLabel, listing.DesktopName), (BaseLabel, listing.Base)];

    // "" for a system that is neither suggested nor a preview.
    public static string ListingTag(Listing listing) => listing.Recommended ? GoodFirstDesktop : listing.Experimental ? Experimental : "";

    // A row of the list shows both, as the Mac app's does.
    public static IReadOnlyList<string> ListingRowTags(Listing listing) =>
        new[] { listing.Recommended ? GoodFirstDesktop : "", listing.Experimental ? Experimental : "" }.Where(tag => tag.Length != 0).ToArray();

    public const string SystemNotChecked = "This link cannot be opened. The app could not find that system in the Bootables catalog.";

    public static string SystemSource(HelperSystem system) => $"The {system.Name} installer comes from {system.From}.";

    public static string SystemAbout(HelperSystem system) =>
        $"{SystemSource(system)} The app downloads it{(system.Bytes > 0 ? $" ({Size(system.Bytes)})" : "")}, compares it with the checksum that the project publishes, then writes it to the USB stick."
        + (system.Note.Length != 0 ? " " + system.Note : "");

    public static string DriveTooSmall(HelperSystem system) => $"This USB stick is too small. {system.Name} needs {Size(system.Bytes)}.";

    public static string EraseWarning(WriterImage image, WriterDrive drive, bool untested = false) =>
        (untested ? UntestedWarning + " " : "") + $"Everything on {drive.Label} will be erased and replaced with {(image.MayLackInstaller ? image.Label : $"the {image.Label} installer")}. This cannot be undone."
        + (image.Bootables is { } listed ? $"{(image.MayLackInstaller ? " " + TryOnly : "")} {BootablesSigner(listed)}" : image.System is { } system ? " " + SystemSource(system) : "");

    public static string DoneTitle(WriterImage? image) => image?.MayLackInstaller == true ? "The USB stick is ready" : "The USB installer is ready";

    public static string DoneBody(WriterImage? image, HelperDone written) =>
        $"{(image?.MayLackInstaller == true ? image.Label : $"The {image?.Label ?? "system"} installer")} is on the USB stick, and reading it back matched what was written ({Size(written.Bytes)}). You can remove the stick."
        + (image?.MayLackInstaller == true ? " " + TryOnly : image?.System is { Note.Length: > 0 } system ? " " + system.Note : "");

    public static string FailureTitle(HelperOutcome outcome, WriterImage? image = null) => outcome.Kind == HelperOutcomeKind.ElevationDeclined ? "Permission was not given" : outcome.ErrorKind switch
    {
        "device-changed" => "The USB stick changed",
        "verify-mismatch" => "The check failed",
        "network" => "The download failed",
        "storage" => "Not enough space",
        "permission" => "Permission was refused",
        _ => image?.MayLackInstaller == true ? "The USB stick was not written" : "The USB installer was not written",
    };
}
