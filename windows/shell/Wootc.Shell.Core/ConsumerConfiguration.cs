using System.Text.RegularExpressions;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// View data comes from an authenticated configuration observation. It is not
// an independent image catalogue or authorization to change this computer.
public sealed record ConfigurationImage(string Id, string Name, string ImageRef, string Status,
    bool Admitted, string AdmissionBlockedReason, bool RequiresMokEnrollment, string MokEnrollment, bool ContentVerified,
    string DesktopName = "", string Base = "", string Distinguisher = "", int MinDiskSizeGb = 0,
    // The official logo links and brand colour from its Bootables listing (ImageLook).
    string Logo = "", string LogoDark = "", string Color = "",
    // Not tested yet: offered only after the person turns on "Show
    // untested systems" (#313). Never Admitted; the plan then opts in.
    bool Experimental = false,
    // The boot stack: "Replace Windows" depends on it (OffersReplaceWindows).
    bool ComposeFs = false, string Bootloader = "",
    // The Bootables OWNER/ID: links and policy take it where they take Id.
    string Listing = "",
    // From the helper's `moves` (MoveListings): the Bootables name of a system
    // that is not TunaOS, and whether its project calls it a preview. Display only.
    string ListedName = "", bool Preview = false)
{
    // An image without a listing is never named by an empty value.
    public bool IsNamedBy(string name) => name.Length != 0 && (name == Id || name == Listing);
}
public sealed record ConfigurationDefaults(int DiskSizeGb, string Encryption, string Bootloader, bool ComposeFs, bool WindowsLook);
// NewVolume: the install makes a new, unencrypted drive for Linux from free
// space on the BitLocker drive C: (the engine's new-volume offer).
public sealed record ConfigurationStorage(string Id, string DriveLetter, string DiskGuid, string PartitionGuid,
    string NtfsSerial, long FreeBytes, int MaximumRootDiskSizeGb, bool NewVolume = false);
// One Windows program the engine detected with a Flathub counterpart: Name is
// the Linux app installed, DisplayName the Windows program it was found as.
public sealed record ConfigurationApp(string Flatpak, string Name, string DisplayName);
public sealed record ConfigurationCatalogue(int SchemaVersion, string BrandId, string Source, string MetadataSha256,
    IReadOnlyList<ConfigurationImage> Images, string Channel, bool ExperimentalImages,
    ConfigurationDefaults Defaults, IReadOnlyList<ConfigurationStorage> Storage, IReadOnlyList<ConfigurationApp>? Apps = null,
    // The engine's policy: is "Replace Windows" offered, and also for a composefs image?
    bool ReplaceWindowsOffered = true, bool ReplaceWindowsComposefs = false,
    // The engine's plain-language reason why no drive can be used.
    string StorageBlockedReason = "",
    // The engine's policy: is "switch and keep" offered (#948)?
    bool SwitchKeepOffered = false);

public sealed class InstallDriveMapping
{
    public int SchemaVersion { get; init; }
    public string RunId { get; init; } = "";
    public string DirectiveId { get; init; } = "";
    public string Action { get; init; } = "";
    public string ImageRef { get; init; } = "";
    public string Username { get; init; } = "";
    public string Password { get; init; } = "";
    public string Hostname { get; init; } = "";
    public int DiskSizeGb { get; init; }
    public string Encryption { get; init; } = "";
    public string StorageId { get; init; } = "";
    public string LuksPassphrase { get; init; } = "";
    // Null: the directive did not name it, and the form keeps its default.
    public bool? WindowsLook { get; init; }
    public IReadOnlyList<string>? Flatpaks { get; init; }
    // Null: the directive did not name it, and "Replace Windows" stays off.
    public bool? ReplaceWindows { get; init; }
    // Null: the directive did not name it, and the form keeps "Try first".
    public bool? SwitchKeep { get; init; }
    public override string ToString() => "Native install directive (private configuration omitted)";
}

public sealed record DriveMappingObservation(string RunId, string DirectiveId, bool Mapped, bool ImageMismatch,
    bool InstallDriven, string BlockedReason);

// What one image needs on one drive beside its Linux disk until the deploy
// ends (the engine's InstallSpace, GetNativeInstallSpace). SizeSource
// "unavailable" means the engine did not answer and the form assumes the
// smallest image's reserve, as the Wails launchpad does.
public sealed record ConfigurationInstallSpace(string ImageRef, string StorageDrive, int ReserveGb, string SizeSource);

public sealed class ConsumerConfiguration
{
    // Windows keeps this much free on its drive after the Linux disk lands
    // (the Wails launchpad's DISK_HEADROOM_GB).
    public const int WindowsHeadroomGb = 15;
    // The smallest image's reserve: the engine's minimumInstallReserveGiB and
    // the launchpad's MIN_INSTALL_RESERVE_GB.
    public const int MinimumInstallReserveGb = 22;
    // The engine's flatpakIDPattern (app/app_flatpaks.go).
    public static readonly Regex FlatpakId = new(@"^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}$", RegexOptions.CultureInvariant);
    // The Apps section's one-line disclosure (SPEC §4.3).
    public const string AppsDisclosure = "We'll install the Linux versions of these apps from Flathub; uncheck any you don't want.";
    private readonly HashSet<string> selectedApps = new(StringComparer.Ordinal);
    private readonly string brandId;
    private readonly Dictionary<(string ImageRef, string StorageDrive), ConfigurationInstallSpace> installSpaces = new();
    private ConfigurationCatalogue? catalogue;
    private ConfigurationImage? selected;
    private ConfigurationStorage? storage;
    private readonly HashSet<string> mappedDirectives = new(StringComparer.Ordinal);
    private List<ProfileAccount>? profileAccounts;
    public IReadOnlyList<ProfileAccount> ProfileAccounts => profileAccounts ?? (IReadOnlyList<ProfileAccount>)Array.Empty<ProfileAccount>();
    public IReadOnlyList<string> ProfileWarnings { get; private set; } = Array.Empty<string>();
    public string Username { get; set; } = "";
    public string Password { private get; set; } = "";
    public string PasswordConfirmation { private get; set; } = "";
    public string Hostname { get; set; } = "";
    // A disk size the organization fixed (DiskSizeGB policy) wins over any
    // value the form or a directive sets; the engine refuses another size.
    public int? FixedDiskSizeGb { get; private set; }
    public int DiskSizeGb { get => FixedDiskSizeGb ?? diskSizeGb; set => diskSizeGb = value; }
    private int diskSizeGb;
    public string Encryption { get; set; } = "";
    public string LuksPassphrase { private get; set; } = "";
    public bool WindowsLook { get; set; }
    // "Replace Windows" (media-writer#35, stage 1): also set aside space on
    // C: for Linux now. Windows stays until the person is sure. Never chosen
    // for the person; the engine checks the space.
    // It stays off where the form does not offer it.
    public bool ReplaceWindows
    {
        get => replaceWindows;
        set { replaceWindows = value && OffersReplaceWindows; if (replaceWindows) switchKeep = false; }
    }
    private bool replaceWindows;
    // "Switch now, keep the old system" (#948): Linux becomes the default
    // start after its first good start. Off means "Try first". It stays off
    // where the engine does not offer it, and beside "Replace Windows".
    public bool SwitchKeep { get => switchKeep; set => switchKeep = value && OffersSwitchKeep && !ReplaceWindows; }
    private bool switchKeep;
    public bool OffersSwitchKeep => catalogue is { SwitchKeepOffered: true };
    // The engine offers "Replace Windows" by its policy, and for a composefs
    // or systemd-boot image only when the session allows that too (the
    // engine's replaceWindowsRefusal).
    public bool OffersReplaceWindows => catalogue is { ReplaceWindowsOffered: true } &&
        (catalogue.ReplaceWindowsComposefs || selected is not ({ ComposeFs: true } or { Bootloader: "systemd-boot" }));
    public bool ImageMismatch { get; private set; }
    public ConfigurationImage? SelectedImage => selected;
    public ConfigurationStorage? SelectedStorage => storage;
    // The image a migrate link named, once the catalogue is known. The
    // system page marks it "From a link".
    public ConfigurationImage? LinkedImage { get; private set; }
    // The exact ref the install pulls for the linked image ("" with no link).
    public string LinkedImageRef { get; private set; } = "";
    // The link's switch mode, recorded; this flow shows no switch mode, so
    // it is accepted and kept, not applied. (ReplaceWindows is not the
    // wholesale move; it is never set from a link.)
    public string LinkedSwitch { get; private set; } = "keep";
    // A migrate link the catalogue does not offer.
    public string LinkNotice { get; private set; } = "";
    private MigrateRequest? pendingMigrate;
    public IReadOnlyList<ConfigurationImage> Images => catalogue?.Images ?? Array.Empty<ConfigurationImage>();
    // "Show untested systems" (#313): the engine lists systems that have not
    // passed an install test, and the person chooses whether to see and
    // pick them. Off until the person turns it on.
    public bool HasExperimental => Images.Any(image => image.Experimental);
    private bool showExperimental;
    public bool ShowExperimental
    {
        get => showExperimental;
        set
        {
            showExperimental = value;
            // Hiding them again also lets go of one that was chosen.
            if (!value && selected is { Experimental: true } && LinkedImage?.Id != selected.Id) selected = null;
        }
    }
    // The systems the list shows: the tested ones, the untested ones once
    // the person asked to see them, and the one a link named.
    public IReadOnlyList<ConfigurationImage> OfferedImages =>
        Images.Where(image => !image.Experimental || showExperimental || image.Id == LinkedImage?.Id).ToArray();
    // Whether the plan may name this system: admitted, or untested and
    // the person turned on Show untested systems.
    public bool CanChoose(ConfigurationImage image) => image.Admitted || (image.Experimental && showExperimental);
    // Null until the authenticated configuration has been read.
    public IReadOnlyList<ConfigurationStorage>? ObservedStorage => catalogue?.Storage;
    // The engine's detected apps, in its order. Every one starts checked.
    public IReadOnlyList<ConfigurationApp> DetectedApps => catalogue?.Apps ?? Array.Empty<ConfigurationApp>();
    // The checked apps' Flatpak IDs, in detection order: what the plan sends.
    public IReadOnlyList<string> SelectedFlatpaks => DetectedApps.Where(app => selectedApps.Contains(app.Flatpak)).Select(app => app.Flatpak).ToArray();
    // The configuration view cannot grant engine capabilities. A future
    // operation route must obtain and bind authorization separately.
    public bool CanInstall => false;
    public string InstallationBlockedReason => FormProblem.Length != 0 ? FormProblem :
        "Check this plan with the engine before you install.";

    public ConsumerConfiguration(string brandId)
    {
        if (string.IsNullOrWhiteSpace(brandId)) throw new ArgumentException("Brand identity is required");
        this.brandId = brandId;
    }

    public void ApplyCatalogue(ConfigurationCatalogue observation)
    {
        if (observation is null || observation.SchemaVersion != 1 || observation.BrandId != brandId ||
            observation.Source is not ("embedded" or "trusted-root") ||
            !Regex.IsMatch(observation.MetadataSha256 ?? "", "^[0-9a-f]{64}$") ||
            observation.Channel is not ("alpha" or "beta" or "stable") || observation.Images is null || observation.Images.Count is < 1 or > 256)
            throw new InvalidDataException("Configuration catalogue observation is unsupported");
        var images = observation.Images.ToArray();
        if (images.Any(image => image is null || string.IsNullOrWhiteSpace(image.Id) || string.IsNullOrWhiteSpace(image.Name) ||
            string.IsNullOrWhiteSpace(image.ImageRef) || image.Status is not ("green" or "experimental") ||
            (image.Admitted && image.AdmissionBlockedReason.Length != 0) ||
            (!image.Admitted && string.IsNullOrWhiteSpace(image.AdmissionBlockedReason)) ||
            (image.Experimental && (image.Admitted || image.Status == "green")) ||
            (image.RequiresMokEnrollment != (image.MokEnrollment.Length != 0)) || image.MokEnrollment.Length > 32) ||
            images.Select(image => image.Id).Distinct(StringComparer.Ordinal).Count() != images.Length ||
            images.Select(image => image.ImageRef).Distinct(StringComparer.Ordinal).Count() != images.Length)
            throw new InvalidDataException("Configuration image identity is invalid or ambiguous");
        if (observation.Defaults is null || observation.Defaults.DiskSizeGb < 20 ||
            observation.Defaults.Encryption is not ("none" or "tpm2-luks" or "luks-passphrase") ||
            observation.Defaults.Bootloader is not ("auto" or "grub2" or "systemd-boot") || observation.Storage is null)
            throw new InvalidDataException("Configuration defaults or storage observations are missing");
        var volumes = observation.Storage.ToArray();
        if (volumes.Any(volume => volume is null || string.IsNullOrWhiteSpace(volume.Id) ||
            !Regex.IsMatch(volume.DriveLetter, "^[A-Z]$") || !Guid.TryParse(volume.DiskGuid, out _) ||
            !Guid.TryParse(volume.PartitionGuid, out _) || !Regex.IsMatch(volume.NtfsSerial, "^[0-9a-f]{16}$") ||
            volume.FreeBytes < 0 || volume.MaximumRootDiskSizeGb < 20) ||
            volumes.Select(volume => volume.Id).Distinct(StringComparer.Ordinal).Count() != volumes.Length ||
            volumes.Select(volume => volume.DriveLetter).Distinct(StringComparer.Ordinal).Count() != volumes.Length)
            throw new InvalidDataException("Storage identity or capacity observation is invalid");
        var apps = (observation.Apps ?? Array.Empty<ConfigurationApp>()).ToArray();
        if (apps.Length > 256 || apps.Any(app => app is null || !FlatpakId.IsMatch(app.Flatpak ?? "") ||
            string.IsNullOrWhiteSpace(app.Name) || string.IsNullOrWhiteSpace(app.DisplayName)) ||
            apps.Select(app => app.Flatpak).Distinct(StringComparer.Ordinal).Count() != apps.Length)
            throw new InvalidDataException("Detected app observation is invalid or ambiguous");
        catalogue = observation with { Images = Array.AsReadOnly(images), Storage = Array.AsReadOnly(volumes), Apps = Array.AsReadOnly(apps) };
        selectedApps.Clear();
        selectedApps.UnionWith(apps.Select(app => app.Flatpak));
        DiskSizeGb = observation.Defaults.DiskSizeGb;
        Encryption = observation.Defaults.Encryption;
        WindowsLook = observation.Defaults.WindowsLook;
        ReplaceWindows = false;
        SwitchKeep = false;
        storage = null;
        selected = null;
        ImageMismatch = false;
        installSpaces.Clear();
        profileAccounts = null;
        ProfileWarnings = Array.Empty<string>();
        ResolveLink();
    }

    // The Bootables listings arrived, possibly after the list was shown. Only
    // how systems look changes: the selected and linked ones stay. False when
    // nothing changed.
    public bool ApplyMoves(IReadOnlyList<HelperMove> moves)
    {
        if (catalogue is null) return false;
        var images = MoveListings.Overlay(catalogue.Images, moves);
        if (images.SequenceEqual(catalogue.Images)) return false;
        catalogue = catalogue with { Images = images };
        selected = images.FirstOrDefault(image => image.Id == selected?.Id);
        LinkedImage = images.FirstOrDefault(image => image.Id == LinkedImage?.Id);
        return true;
    }

    // A migrate link: remember the image, and resolve it to an offered image
    // once the catalogue is known. Never starts anything: the user still
    // picks, checks and confirms, and can pick another system instead.
    public void SetMigrateLink(MigrateRequest link)
    {
        pendingMigrate = link;
        LinkedImage = null;
        LinkedImageRef = "";
        LinkedSwitch = "keep";
        LinkNotice = "";
        ResolveLink();
    }

    private void ResolveLink()
    {
        if (pendingMigrate is not { } link || catalogue is null) return;
        var resolved = MigrateLinkResolution.Resolve(link, Images);
        if (resolved is null)
        {
            LinkNotice = $"This link cannot be opened. The catalogue does not offer {link.Image}.";
            return;
        }
        LinkNotice = "";
        LinkedImage = resolved.Value.Image;
        LinkedImageRef = resolved.Value.EffectiveRef;
        LinkedSwitch = link.Switch;
        SelectImage(resolved.Value.Image.Id);
    }

    // The ref the install pulls for this image: the catalogue's own ref. A
    // link only marks an image (MigrateLinkResolution never changes the ref).
    public string EffectiveImageRef(ConfigurationImage image) =>
        LinkedImage is not null && image.Id == LinkedImage.Id ? LinkedImageRef : image.ImageRef;

    // The user picked another system: the link no longer marks one.
    private void ClearLink()
    {
        pendingMigrate = null;
        LinkedImage = null;
        LinkedImageRef = "";
        LinkedSwitch = "keep";
    }

    // Machine policy on the observed catalogue. The engine already drops
    // images that AllowedImages does not match, so the shell only preselects
    // DefaultImage when the observation offers it, and fixes the disk size.
    public void ApplyOrganizationPolicy(OrganizationPolicy policy)
    {
        FixedDiskSizeGb = policy.DiskSizeGb;
        if (Images.FirstOrDefault(image => image.IsNamedBy(policy.DefaultImage)) is { } preferred)
            SelectImage(preferred.Id);
    }

    public bool SelectImage(string id)
    {
        selected = catalogue?.Images.SingleOrDefault(image => image.Id == id);
        ImageMismatch = false;
        RaiseToImageMinimum();
        // Another image may not allow the choice made for the last one.
        if (!OffersReplaceWindows) ReplaceWindows = false;
        if (LinkedImage is not null && selected?.Id != LinkedImage.Id) ClearLink();
        return selected is not null;
    }

    public bool SelectStorage(string id)
    {
        storage = catalogue?.Storage.SingleOrDefault(volume => volume.Id == id);
        return storage is not null;
    }

    // The drive the form selects at the start: the only one, if usable. The
    // person picks between several. The model itself selects none, so a drive
    // directive without a target stays refused (E2EDriveTarget).
    public ConfigurationStorage? PreselectedStorage => catalogue is { Storage.Count: 1 } && StorageProblem.Length == 0 ? catalogue.Storage[0] : null;

    // What the drive list shows for one drive. The free space is rounded down.
    public static string StorageLabel(ConfigurationStorage volume)
    {
        string free = $"{volume.FreeBytes / (1L << 30)} GB free";
        return volume.NewVolume ? $"{volume.DriveLetter}: \u2014 create new Linux drive ({free})" : $"{volume.DriveLetter}: \u2014 {free}";
    }

    // Why the install cannot use any drive, or "" while one can be chosen. The
    // engine can give a reason for a list that is not empty: it then refuses
    // each drive in it.
    public string StorageProblem => catalogue is null ? "" :
        !string.IsNullOrWhiteSpace(catalogue.StorageBlockedReason) ? catalogue.StorageBlockedReason :
        catalogue.Storage.Count == 0 ? "No assessed storage location on this PC can hold Linux." : "";

    public bool IsAppSelected(string flatpak) => selectedApps.Contains(flatpak);

    // A person's checkbox. Only an app the engine detected can be checked.
    public void SelectApp(string flatpak, bool chosen)
    {
        if (!DetectedApps.Any(app => app.Flatpak == flatpak))
            throw new InvalidOperationException("This app was not detected by the engine");
        if (chosen) selectedApps.Add(flatpak);
        else selectedApps.Remove(flatpak);
    }

    // What the Apps section shows for one detected app.
    public static string AppLabel(ConfigurationApp app) => $"{app.Name} (for {app.DisplayName})";

    // The image and drive whose install space the form still needs, or null.
    public (string ImageRef, string StorageDrive)? PendingInstallSpace =>
        selected is null || storage is null || InstallSpaceFor(selected, storage) is not null ? null : (EffectiveImageRef(selected), storage.DriveLetter);

    private ConfigurationInstallSpace? InstallSpaceFor(ConfigurationImage image, ConfigurationStorage volume) =>
        installSpaces.TryGetValue((EffectiveImageRef(image), volume.DriveLetter), out var space) ? space : null;

    // The engine's answer for one image and drive, kept per pair so a late
    // answer for an earlier choice never stands in for the current one. The
    // disk size is lowered to fit, as the launchpad does.
    public void ApplyInstallSpace(ConfigurationInstallSpace space)
    {
        if (space is null || catalogue is null || space.ReserveGb is < MinimumInstallReserveGb or > 4096 ||
            !catalogue.Images.Any(image => EffectiveImageRef(image) == space.ImageRef) ||
            !catalogue.Storage.Any(volume => volume.DriveLetter == space.StorageDrive) ||
            space.SizeSource is not ("bundle" or "registry" or "default" or "unavailable"))
            throw new InvalidDataException("Install space observation is unsupported");
        installSpaces[(space.ImageRef, space.StorageDrive)] = space;
        FitDiskSize();
    }

    // No answer from the engine: assume the smallest image's reserve rather
    // than hold the form forever. The engine still refuses what does not fit.
    public void InstallSpaceUnavailable(string imageRef, string storageDrive) =>
        ApplyInstallSpace(new(imageRef, storageDrive, MinimumInstallReserveGb, "unavailable"));

    // What stays free beside the Linux disk: the reserve is given back when
    // the install ends, so it and Windows' headroom share the same space.
    public int? KeptFreeGb => selected is null || storage is null || InstallSpaceFor(selected, storage) is not { } space ? null
        : Math.Max(WindowsHeadroomGb, space.ReserveGb);

    // The largest Linux disk the selected drive can hold, or null until its
    // install space is known.
    public int? MaximumDiskSizeGb => KeptFreeGb is not int kept ? null
        : (int)Math.Min(storage!.MaximumRootDiskSizeGb, storage.FreeBytes / (1L << 30) - kept);

    // The smallest Linux disk the selected image installs into: its catalog
    // minDiskGiB (catalog/README.md, "Disk size"), never below 20 GB.
    public int MinimumDiskSizeGb => Math.Max(20, selected?.MinDiskSizeGb ?? 0);

    // A disk below the image's minimum grows to it, as the engine's own
    // default does. A size the organization fixed is never changed: the
    // form then says why it cannot install.
    private void RaiseToImageMinimum()
    {
        if (FixedDiskSizeGb is null && DiskSizeGb < MinimumDiskSizeGb) DiskSizeGb = MinimumDiskSizeGb;
    }

    private void FitDiskSize()
    {
        int floor = MinimumDiskSizeGb;
        if (FixedDiskSizeGb is null && MaximumDiskSizeGb is int largest && DiskSizeGb > largest && largest >= floor)
            DiskSizeGb = Math.Max(floor, largest / 5 * 5);
    }

    // The same names as reservedProfileAccount in app/profiles.go.
    private static bool ReservedAccount(string name) => name is "root" or "nobody" or "daemon" or "bin" or "sys";

    public string FormProblem
    {
        get
        {
            if (catalogue is null) return "Read the authenticated image catalogue before choosing Linux.";
            if (ImageMismatch) return "The requested image does not match an available variant.";
            if (selected is null) return "Choose a variant above.";
            if (!CanChoose(selected)) return selected.AdmissionBlockedReason;
            if (profileAccounts is not null)
            {
                var names = new HashSet<string>(StringComparer.Ordinal) { Username };
                foreach (var account in profileAccounts)
                    if (!Regex.IsMatch(account.LinuxUser, "^[a-z_][a-z0-9_-]{0,31}$") || ReservedAccount(account.LinuxUser) || !names.Add(account.LinuxUser))
                        return "Each Windows profile needs a unique Linux username (up to 32 lowercase letters, digits, - or _, starting with a letter or _), different from your primary account and from system names such as root.";
            }
            if (Username.Length == 0) return "Enter a Linux username.";
            if (!Regex.IsMatch(Username, "^[a-z_][a-z0-9_-]{0,31}$")) return "Username must be lowercase letters, digits, - or _, start with a letter or _, and have up to 32 characters.";
            if (ReservedAccount(Username)) return $"Linux keeps the name {Username} for itself. Choose another username.";
            if (Password.Length == 0) return "Set a password.";
            if (Password != PasswordConfirmation) return "Passwords do not match.";
            if (Hostname.Length != 0 && !Regex.IsMatch(Hostname, "^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$")) return "Choose a computer name with letters, digits, or hyphens.";
            if (DiskSizeGb < 20 || DiskSizeGb > 2048) return "Choose between 20 GB and 2048 GB for Linux.";
            if (DiskSizeGb < MinimumDiskSizeGb)
                return $"{MigrateFlow.ImageTitle(selected)} needs a Linux disk of at least {MinimumDiskSizeGb} GB. Choose {MinimumDiskSizeGb} GB or more.";
            if (Encryption is not ("none" or "tpm2-luks" or "luks-passphrase")) return "Choose a supported encryption option.";
            if (Encryption == "luks-passphrase" && LuksPassphrase.Length == 0) return "Set a LUKS passphrase, or switch to TPM or no encryption.";
            if (Encryption == "luks-passphrase" && LuksPassphrase.Any(char.IsControl)) return "The LUKS passphrase must not contain control characters, such as a line break or a tab. They cannot be typed when the PC starts.";
            if (StorageProblem.Length != 0) return StorageProblem;
            if (storage is null) return "Choose a drive for Linux.";
            // A disk at the image's own minimum that the volume cannot hold
            // gets the refusal below, which says how much to free (scheduled
            // run 50040009733: Bazzite's 40 GB on a C: with 23 GB free).
            bool atImageMinimum = MinimumDiskSizeGb > 20 && DiskSizeGb == MinimumDiskSizeGb;
            if (DiskSizeGb > storage.MaximumRootDiskSizeGb && !atImageMinimum) return "The selected volume does not have enough available space.";
            if (MaximumDiskSizeGb is not int largest) return $"Checking how much working space {MigrateFlow.ImageTitle(selected)} needs while it installs.";
            long freeGb = storage.FreeBytes / (1L << 30);
            if (largest < MinimumDiskSizeGb || (FixedDiskSizeGb is int fixedSize && fixedSize > largest))
                return FixedDiskSizeGb is int fixedGb
                    ? PolicyText.FixedDiskSizeTooLarge(storage.DriveLetter, freeGb, KeptFreeReason(), fixedGb)
                    : MinimumDiskSizeGb > 20
                        ? $"{storage.DriveLetter}: has {freeGb} GB free. {MigrateFlow.ImageTitle(selected)} needs a Linux disk of at least {MinimumDiskSizeGb} GB, and {KeptFreeReason()} has to stay free beside it. Free up at least {MinimumDiskSizeGb - largest} GB on {storage.DriveLetter}:, then try again."
                        : $"{storage.DriveLetter}: has {freeGb} GB free, and {KeptFreeReason()} has to stay free beside the Linux disk. Free up space first.";
            if (DiskSizeGb > largest)
                return $"{storage.DriveLetter}: has {freeGb} GB free, and {KeptFreeReason()} has to stay free beside the Linux disk. Choose {largest} GB or less, or free up space first.";
            return "";
        }
    }

    private string KeptFreeReason()
    {
        int reserve = InstallSpaceFor(selected!, storage!)!.ReserveGb;
        return reserve > WindowsHeadroomGb
            ? $"about {reserve} GB of working space to unpack {MigrateFlow.ImageTitle(selected!)} during the install (given back when it finishes)"
            : $"the {WindowsHeadroomGb} GB Windows needs to keep working";
    }

    public InstallConfig CreateDraft()
    {
        if (FormProblem.Length != 0) throw new InvalidOperationException("Linux configuration is incomplete");
        return new InstallConfig { ImageRef = EffectiveImageRef(selected!), Username = Username, Password = Password,
            Hostname = Hostname, DiskSizeGB = DiskSizeGb, Encryption = Encryption, LuksPassphrase = LuksPassphrase,
            WindowsLook = WindowsLook, ReplaceWindows = ReplaceWindows, SwitchKeep = SwitchKeep, Bootloader = catalogue!.Defaults.Bootloader,
            ComposeFs = catalogue.Defaults.ComposeFs, StorageDrive = storage!.DriveLetter,
            ProfileAccounts = profileAccounts?.Select(account => new ProfileAccount { WindowsDir = account.WindowsDir, LinuxUser = account.LinuxUser }).ToList(),
            Flatpaks = SelectedFlatpaks.ToList(), AllowExperimental = selected!.Experimental && showExperimental };
    }

    public void ApplyProfileAccounts(NativeInstallGrant grant)
    {
        profileAccounts = grant.ProfileAccounts.Select(account => new ProfileAccount { WindowsDir = account.WindowsDir, LinuxUser = account.LinuxUser }).ToList();
        ProfileWarnings = grant.ProfileWarnings.ToArray();
    }

    public void EditProfileAccount(string windowsDir, string linuxUser)
    {
        var account = profileAccounts?.SingleOrDefault(account => account.WindowsDir == windowsDir)
            ?? throw new InvalidOperationException("This Windows profile was not observed by the engine");
        account.LinuxUser = linuxUser;
    }

    public DriveMappingObservation ApplyDriveMapping(InstallDriveMapping directive, string currentRunId)
    {
        if (directive.SchemaVersion != 1 || directive.RunId.Length is < 1 or > 128 || directive.RunId != currentRunId ||
            !Regex.IsMatch(directive.DirectiveId, "^[0-9a-f]{32}$") || directive.Action != "install" ||
            mappedDirectives.Contains(directive.DirectiveId))
            throw new InvalidDataException("Drive directive identity is invalid or stale");
        mappedDirectives.Add(directive.DirectiveId);
        var requested = catalogue?.Images.SingleOrDefault(image => image.ImageRef == directive.ImageRef);
        if (requested is null)
        {
            ImageMismatch = true;
            return new(directive.RunId, directive.DirectiveId, false, true, false, InstallationBlockedReason);
        }
        // The directive must name its target volume; one observed volume is
        // never taken as the answer (E2EDriveTarget).
        ConfigurationStorage requestedStorage;
        IReadOnlyList<string> requestedApps;
        try
        {
            requestedStorage = E2EDriveTarget.Resolve(directive.StorageId, catalogue?.Storage ?? Array.Empty<ConfigurationStorage>());
            // Absent: every detected app, as a person's form starts. Named:
            // exactly those, each one the engine detected (E2EDriveApps).
            requestedApps = E2EDriveApps.Resolve(directive.Flatpaks, DetectedApps);
        }
        catch (E2EDriveRefusal refusal)
        {
            return new(directive.RunId, directive.DirectiveId, false, false, false, refusal.Message);
        }
        // A run that asks for the choice must not install without it.
        if (directive.SwitchKeep == true && (!OffersSwitchKeep || directive.ReplaceWindows == true))
            return new(directive.RunId, directive.DirectiveId, false, false, false,
                "The directive asks to keep the old system as a switch, and this form does not offer that choice.");
        selected = requested;
        storage = requestedStorage;
        ImageMismatch = false;
        Username = directive.Username;
        Password = directive.Password;
        PasswordConfirmation = directive.Password;
        Hostname = directive.Hostname;
        DiskSizeGb = directive.DiskSizeGb == 0 ? catalogue!.Defaults.DiskSizeGb : directive.DiskSizeGb;
        RaiseToImageMinimum();
        // As a person's form: the size never exceeds what the drive can hold
        // beside the image's install space, once that is known.
        FitDiskSize();
        // As the Wails drive loop does (directive.encryption || 'none'): a
        // directive that names no encryption installs unencrypted.
        Encryption = directive.Encryption.Length == 0 ? "none" : directive.Encryption;
        LuksPassphrase = directive.LuksPassphrase;
        WindowsLook = directive.WindowsLook ?? catalogue!.Defaults.WindowsLook;
        ReplaceWindows = directive.ReplaceWindows ?? false;
        SwitchKeep = directive.SwitchKeep ?? false;
        selectedApps.Clear();
        selectedApps.UnionWith(requestedApps);
        // Mapping a directive is not an Install click or a backend mutation.
        return new(directive.RunId, directive.DirectiveId, true, false, false, InstallationBlockedReason);
    }
}
