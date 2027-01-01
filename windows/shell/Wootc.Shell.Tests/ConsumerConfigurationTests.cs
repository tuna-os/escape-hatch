using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class ConsumerConfigurationTests
{
    private const string StorageId = "observed-volume-identity";
    private const string Reference = "ghcr.io/tuna-os/yellowfin:gnome";
    private static ConfigurationCatalogue Catalogue() => new(1, "wootc", "embedded", new string('a', 64),
        new[] { new ConfigurationImage("yellowfin", "Yellowfin GNOME", Reference, "green", true, "", false, "", false) }, "alpha", false,
        new ConfigurationDefaults(40, "tpm2-luks", "auto", false, false), new[] { new ConfigurationStorage(StorageId, "F",
            "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "0123456789abcdef", 128L * 1024 * 1024 * 1024, 100) });
    private static ConsumerConfiguration Complete()
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(Catalogue());
        Assert.True(model.SelectImage("yellowfin"));
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "linux_user";
        model.Password = "public fixture password";
        model.PasswordConfirmation = "public fixture password";
        model.Hostname = "linux-pc";
        model.ApplyInstallSpace(new(Reference, "F", ConsumerConfiguration.MinimumInstallReserveGb, "registry"));
        return model;
    }
    private static InstallDriveMapping Directive(string imageRef = Reference, string run = "hosted-current", string id = "1234567890abcdef1234567890abcdef") =>
        new() { SchemaVersion = 1, RunId = run, DirectiveId = id, Action = "install", ImageRef = imageRef,
            Username = "fixture", Password = "public fixture password", Hostname = "fixture-pc", DiskSizeGb = 48, Encryption = "", StorageId = StorageId };

    private static ConsumerConfiguration OnDrive(long freeGib, int maximumRootGb)
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(Catalogue() with { Storage = new[] { Catalogue().Storage[0] with { FreeBytes = freeGib << 30, MaximumRootDiskSizeGb = maximumRootGb } } });
        Assert.True(model.SelectImage("yellowfin"));
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "linux_user";
        model.Password = model.PasswordConfirmation = "public fixture password";
        return model;
    }

    private static readonly ConfigurationApp[] Apps =
    {
        new("org.gimp.GIMP", "GIMP", "GIMP 2.10.36"),
        new("org.inkscape.Inkscape", "Inkscape", "Inkscape 1.4.2"),
        new("org.audacityteam.Audacity", "Audacity", "Audacity 3.7.1"),
    };

    private static ConsumerConfiguration CompleteWithApps()
    {
        var model = Complete();
        model.ApplyCatalogue(Catalogue() with { Apps = Apps });
        Assert.True(model.SelectImage("yellowfin"));
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "linux_user";
        model.Password = model.PasswordConfirmation = "public fixture password";
        model.ApplyInstallSpace(new(Reference, "F", ConsumerConfiguration.MinimumInstallReserveGb, "registry"));
        return model;
    }

    [Fact]
    public void EveryDetectedAppStartsCheckedAndThePlanSendsTheCheckedOnes()
    {
        var model = CompleteWithApps();
        Assert.Equal(Apps, model.DetectedApps);
        Assert.Equal(new[] { "org.gimp.GIMP", "org.inkscape.Inkscape", "org.audacityteam.Audacity" }, model.CreateDraft().Flatpaks);
        model.SelectApp("org.inkscape.Inkscape", false);
        Assert.False(model.IsAppSelected("org.inkscape.Inkscape"));
        Assert.Equal(new[] { "org.gimp.GIMP", "org.audacityteam.Audacity" }, model.CreateDraft().Flatpaks);
        // Order stays the engine's, whatever order the boxes were clicked in.
        model.SelectApp("org.inkscape.Inkscape", true);
        Assert.Equal(new[] { "org.gimp.GIMP", "org.inkscape.Inkscape", "org.audacityteam.Audacity" }, model.CreateDraft().Flatpaks);
        foreach (var app in Apps) model.SelectApp(app.Flatpak, false);
        Assert.Empty(model.CreateDraft().Flatpaks);
        Assert.Throws<InvalidOperationException>(() => model.SelectApp("org.kde.krita", true));
        Assert.Equal("GIMP (for GIMP 2.10.36)", ConsumerConfiguration.AppLabel(Apps[0]));
    }

    [Fact]
    public void NoDetectedAppSendsAnEmptyListAndANewReadChecksEveryAppAgain()
    {
        var model = Complete();
        Assert.Empty(model.DetectedApps);
        Assert.Empty(model.CreateDraft().Flatpaks);
        var withApps = CompleteWithApps();
        withApps.SelectApp("org.gimp.GIMP", false);
        withApps.ApplyCatalogue(Catalogue() with { Apps = Apps });
        Assert.True(withApps.IsAppSelected("org.gimp.GIMP"));
    }

    [Fact]
    public void AnAmbiguousOrMalformedAppObservationIsRefused()
    {
        var model = new ConsumerConfiguration("wootc");
        foreach (var apps in new[]
        {
            new[] { Apps[0], Apps[0] with { DisplayName = "GIMP 3" } },
            new[] { Apps[0] with { Flatpak = "gimp" } },
            new[] { Apps[0] with { Flatpak = "org.gimp.GIMP; rm -rf /" } },
            new[] { Apps[0] with { Name = " " } },
            new[] { Apps[0] with { DisplayName = "" } },
            new ConfigurationApp[] { null! },
        }) Assert.Throws<InvalidDataException>(() => model.ApplyCatalogue(Catalogue() with { Apps = apps }));
    }

    [Fact]
    public void ADriveDirectiveSetsTheAppsAndTheWindowsAppearance()
    {
        var absent = CompleteWithApps();
        Assert.True(absent.ApplyDriveMapping(Directive(), "hosted-current").Mapped);
        // Absent keys: every detected app, and the engine's appearance default.
        Assert.Equal(new[] { "org.gimp.GIMP", "org.inkscape.Inkscape", "org.audacityteam.Audacity" }, absent.SelectedFlatpaks);
        Assert.False(absent.WindowsLook);

        var named = CompleteWithApps();
        var directive = Directive();
        Assert.True(named.ApplyDriveMapping(new InstallDriveMapping
        {
            SchemaVersion = 1, RunId = directive.RunId, DirectiveId = directive.DirectiveId, Action = "install", ImageRef = Reference,
            Username = "fixture", Password = "public fixture password", Hostname = "fixture-pc", StorageId = StorageId,
            WindowsLook = true, Flatpaks = new[] { "org.audacityteam.Audacity", "org.inkscape.Inkscape" },
        }, "hosted-current").Mapped);
        Assert.Equal(new[] { "org.inkscape.Inkscape", "org.audacityteam.Audacity" }, named.SelectedFlatpaks);
        Assert.True(named.WindowsLook);
        Assert.True(named.CreateDraft().WindowsLook);

        var none = CompleteWithApps();
        Assert.True(none.ApplyDriveMapping(new InstallDriveMapping
        {
            SchemaVersion = 1, RunId = directive.RunId, DirectiveId = directive.DirectiveId, Action = "install", ImageRef = Reference,
            Username = "fixture", Password = "public fixture password", Hostname = "fixture-pc", StorageId = StorageId,
            Flatpaks = Array.Empty<string>(),
        }, "hosted-current").Mapped);
        Assert.Empty(none.CreateDraft().Flatpaks);
    }

    [Theory]
    [InlineData("org.kde.krita", "names app org.kde.krita, which the engine did not detect")]
    [InlineData("org.gimp.GIMP,org.gimp.GIMP", "names app org.gimp.GIMP more than once")]
    [InlineData("not an id", "not a Flatpak ID")]
    public void AnUndetectedOrRepeatedAppRefusesTheDirectiveAndMapsNothing(string flatpaks, string says)
    {
        var model = CompleteWithApps();
        model.SelectApp("org.gimp.GIMP", false);
        var directive = Directive();
        var outcome = model.ApplyDriveMapping(new InstallDriveMapping
        {
            SchemaVersion = 1, RunId = directive.RunId, DirectiveId = directive.DirectiveId, Action = "install", ImageRef = Reference,
            Username = "fixture", Password = "public fixture password", Hostname = "fixture-pc", StorageId = StorageId,
            Flatpaks = flatpaks.Split(','),
        }, "hosted-current");
        Assert.False(outcome.Mapped);
        Assert.False(outcome.ImageMismatch);
        Assert.Contains(says, outcome.BlockedReason);
        // Nothing was mapped: the form keeps what it had.
        Assert.Equal("linux_user", model.Username);
        Assert.False(model.IsAppSelected("org.gimp.GIMP"));
    }

    [Fact]
    public void ProfileAccountsAreShownEditedAndCopiedIntoTheNextPlan()
    {
        var model = Complete();
        Assert.Null(model.CreateDraft().ProfileAccounts);
        var observed = new ProfileAccount { WindowsDir = "田中", LinuxUser = "user1" };
        model.ApplyProfileAccounts(new NativeInstallGrant
        {
            ProfileAccounts = new() { observed },
            ProfileWarnings = new() { "Windows profile 田中 needs a generated Linux account; review user1 before installing." },
        });
        Assert.Equal("田中", Assert.Single(model.ProfileAccounts).WindowsDir);
        Assert.Contains("generated", Assert.Single(model.ProfileWarnings));
        model.EditProfileAccount("田中", "tanaka");
        Assert.Equal("user1", observed.LinuxUser);
        var draft = model.CreateDraft();
        Assert.Equal("tanaka", Assert.Single(draft.ProfileAccounts!).LinuxUser);
        model.EditProfileAccount("田中", "other");
        Assert.Equal("tanaka", Assert.Single(draft.ProfileAccounts!).LinuxUser);
        Assert.Throws<InvalidOperationException>(() => model.EditProfileAccount("unobserved", "user2"));
        model.EditProfileAccount("田中", new string('a', 32));
        Assert.Empty(model.FormProblem);
        Assert.Equal(new string('a', 32), Assert.Single(model.CreateDraft().ProfileAccounts!).LinuxUser);
    }

    [Theory]
    [InlineData("linux_user")]
    [InlineData("root")]
    [InlineData("nobody")]
    [InlineData("Root")]
    [InlineData("../escape")]
    [InlineData("")]
    public void InvalidOrPrimaryCollidingProfileNamesBlockThePlan(string edited)
    {
        var model = Complete();
        model.ApplyProfileAccounts(new NativeInstallGrant { ProfileAccounts = new() { new() { WindowsDir = "田中", LinuxUser = "user1" } } });
        model.EditProfileAccount("田中", edited);
        Assert.Contains("unique Linux username", model.FormProblem);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    [Fact]
    public void InstallWaitsForTheImagesInstallSpace()
    {
        var model = OnDrive(128, 100);
        Assert.Equal((Reference, "F"), model.PendingInstallSpace);
        Assert.Null(model.MaximumDiskSizeGb);
        Assert.Contains("Checking how much working space", model.FormProblem);
        Assert.Contains(MigrateFlow.ImageTitle(model.SelectedImage!), model.FormProblem);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
        model.ApplyInstallSpace(new(Reference, "F", 22, "registry"));
        Assert.Null(model.PendingInstallSpace);
        Assert.Empty(model.FormProblem);
    }

    // Native run 38902999307: 58 GB free, a 22 GB reserve, and the catalogue's
    // 40 GB default. The launchpad would have offered 35 GB; so does the form.
    [Fact]
    public void TheDefaultIsLoweredToWhatTheDriveHoldsBesideTheReserve()
    {
        var model = OnDrive(58, 58);
        Assert.Equal(40, model.DiskSizeGb);
        model.ApplyInstallSpace(new(Reference, "F", 22, "registry"));
        Assert.Equal(36, model.MaximumDiskSizeGb);
        Assert.Equal(35, model.DiskSizeGb);
        Assert.Empty(model.FormProblem);
        Assert.Equal(35, model.CreateDraft().DiskSizeGB);
    }

    [Fact]
    public void ADirectiveWithoutASizeGetsTheFittedDefault()
    {
        var model = OnDrive(58, 58);
        model.ApplyInstallSpace(new(Reference, "F", 22, "registry"));
        var result = model.ApplyDriveMapping(new InstallDriveMapping { SchemaVersion = 1, RunId = "hosted-current",
            DirectiveId = "1234567890abcdef1234567890abcdef", Action = "install", ImageRef = Reference, Username = "fixture",
            Password = "public fixture password", StorageId = StorageId }, "hosted-current");
        Assert.True(result.Mapped);
        Assert.Equal(35, model.DiskSizeGb);
        Assert.Empty(model.FormProblem);
    }

    // An image whose catalog minDiskGiB is above the form's size: the size
    // grows to it, a smaller size is refused, and the fit never lowers it
    // below the minimum (aurora-dx in a 30 GB disk, run 49731242313).
    private static ConsumerConfiguration OnDriveWithMinimum(long freeGib, int maximumRootGb, int minimumGb)
    {
        var model = new ConsumerConfiguration("wootc");
        var image = Catalogue().Images[0] with { MinDiskSizeGb = minimumGb };
        model.ApplyCatalogue(Catalogue() with { Images = new[] { image },
            Storage = new[] { Catalogue().Storage[0] with { FreeBytes = freeGib << 30, MaximumRootDiskSizeGb = maximumRootGb } } });
        Assert.True(model.SelectImage("yellowfin"));
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "linux_user";
        model.Password = model.PasswordConfirmation = "public fixture password";
        return model;
    }

    [Fact]
    public void TheDiskGrowsToTheImageMinimumAndASmallerSizeIsRefused()
    {
        var model = OnDriveWithMinimum(200, 180, 45);
        Assert.Equal(45, model.MinimumDiskSizeGb);
        Assert.Equal(45, model.DiskSizeGb);
        model.ApplyInstallSpace(new(Reference, "F", 25, "registry"));
        Assert.Empty(model.FormProblem);
        model.DiskSizeGb = 30;
        Assert.Contains("45 GB", model.FormProblem);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    [Fact]
    public void ADirectiveBelowTheImageMinimumGetsTheMinimum()
    {
        var model = OnDriveWithMinimum(200, 180, 60);
        var result = model.ApplyDriveMapping(Directive(), "hosted-current");
        Assert.True(result.Mapped);
        Assert.Equal(60, model.DiskSizeGb);
    }

    [Fact]
    public void ADriveThatCannotHoldTheImageMinimumSaysHowMuchToFree()
    {
        // 58 GB free, 25 GB of working space: 33 GB fits, the image needs 45.
        var model = OnDriveWithMinimum(58, 58, 45);
        model.ApplyInstallSpace(new(Reference, "F", 25, "registry"));
        Assert.Equal(45, model.DiskSizeGb);
        Assert.Contains("58 GB free", model.FormProblem);
        Assert.Contains("45 GB", model.FormProblem);
        Assert.Contains("12 GB", model.FormProblem);
    }

    [Fact]
    public void AVolumeTooSmallForTheImageMinimumSaysHowMuchToFree()
    {
        // Scheduled run 50040009733: 23 GB free, and the volume's own limit
        // is below the image's 40 GB minimum. The form must still say how
        // much to free, not only that the volume is too small.
        var model = OnDriveWithMinimum(23, 21, 40);
        Assert.Equal(40, model.DiskSizeGb);
        Assert.Null(model.MaximumDiskSizeGb);
        model.ApplyInstallSpace(new(Reference, "F", 22, "registry"));
        Assert.Contains("23 GB free", model.FormProblem);
        Assert.Contains("40 GB", model.FormProblem);
        Assert.Contains("39 GB", model.FormProblem);
    }

    [Fact]
    public void ASizeAboveTheFitIsRefusedWithTheLaunchpadsWords()
    {
        var model = OnDrive(58, 58);
        model.ApplyInstallSpace(new(Reference, "F", 29, "registry"));
        Assert.Equal(25, model.DiskSizeGb);
        model.DiskSizeGb = 30;
        Assert.StartsWith("F: has 58 GB free", model.FormProblem);
        Assert.Contains("about 29 GB of working space", model.FormProblem);
        Assert.Contains(MigrateFlow.ImageTitle(model.SelectedImage!), model.FormProblem);
        Assert.Contains("Choose 29 GB or less", model.FormProblem);
        var small = OnDrive(40, 40);
        small.ApplyInstallSpace(new(Reference, "F", 22, "registry"));
        Assert.Equal(40, small.DiskSizeGb);
        Assert.StartsWith("F: has 40 GB free", small.FormProblem);
        Assert.EndsWith("Free up space first.", small.FormProblem);
    }

    [Fact]
    public void WindowsHeadroomCountsWhenItIsLargerThanTheReserve()
    {
        var model = OnDrive(128, 100);
        model.ApplyInstallSpace(new(Reference, "F", 22, "registry"));
        Assert.Equal(100, model.MaximumDiskSizeGb);
        model.InstallSpaceUnavailable(Reference, "F");
        Assert.Equal(22, model.KeptFreeGb);
        Assert.Equal(Math.Max(ConsumerConfiguration.WindowsHeadroomGb, 22), model.KeptFreeGb);
    }

    [Fact]
    public void AnInstallSpaceOutsideTheObservationIsRefused()
    {
        var model = OnDrive(128, 100);
        foreach (var space in new ConfigurationInstallSpace[] { new("ghcr.io/example/other:1", "F", 22, "registry"),
            new(Reference, "C", 22, "registry"), new(Reference, "F", 21, "registry"), new(Reference, "F", 22, "guess") })
            Assert.Throws<InvalidDataException>(() => model.ApplyInstallSpace(space));
        Assert.NotNull(model.PendingInstallSpace);
        // Another drive's or image's answer never satisfies the selected pair.
        Assert.Contains("Checking how much working space", model.FormProblem);
    }

    [Fact]
    public void ALateAnswerForAnotherChoiceNeverReplacesTheCurrentOne()
    {
        var two = new ConfigurationStorage("other-volume", "G", "33333333-3333-3333-3333-333333333333",
            "44444444-4444-4444-4444-444444444444", "fedcba9876543210", 58L << 30, 58);
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(Catalogue() with { Storage = new[] { Catalogue().Storage[0], two } });
        model.SelectImage("yellowfin");
        model.SelectStorage("other-volume");
        model.ApplyInstallSpace(new(Reference, "G", 22, "registry"));
        Assert.Equal(36, model.MaximumDiskSizeGb);
        model.ApplyInstallSpace(new(Reference, "F", 29, "registry"));
        Assert.Equal(36, model.MaximumDiskSizeGb);
        model.ApplyCatalogue(Catalogue() with { Storage = new[] { Catalogue().Storage[0], two } });
        model.SelectImage("yellowfin");
        model.SelectStorage("other-volume");
        Assert.NotNull(model.PendingInstallSpace);
    }

    [Fact]
    public void DraftDoesNotGrantInstallationAuthorization()
    {
        var model = Complete();
        Assert.Empty(model.FormProblem);
        Assert.False(model.CanInstall);
        Assert.Equal("Check this plan with the engine before you install.", model.InstallationBlockedReason);
        var draft = model.CreateDraft();
        Assert.Equal(Reference, draft.ImageRef);
        Assert.Equal("linux_user", draft.Username);
        Assert.Equal("linux-pc", draft.Hostname);
        Assert.Equal("auto", draft.Bootloader);
        Assert.False(draft.ComposeFs);
        Assert.Equal("F", draft.StorageDrive);
        Assert.Equal("tpm2-luks", draft.Encryption);
    }

    [Fact]
    public void MissingObservationDoesNotBecomeAnImageChoice()
    {
        var model = new ConsumerConfiguration("wootc");
        Assert.Empty(model.Images);
        Assert.False(model.SelectImage("yellowfin"));
        Assert.Contains("authenticated image catalogue", model.InstallationBlockedReason);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    [Fact]
    public void CatalogueIdentityAndChannelControlsRejectAmbiguousChoices()
    {
        var model = Complete();
        foreach (var invalid in new[] {
            Catalogue() with { SchemaVersion = 2 }, Catalogue() with { BrandId = "bluefin" },
            Catalogue() with { Source = "guessed" }, Catalogue() with { MetadataSha256 = "unknown" },
            Catalogue() with { Channel = "future" }, Catalogue() with { Images = Array.Empty<ConfigurationImage>() },
            Catalogue() with { Images = new[] { Catalogue().Images[0], Catalogue().Images[0] } },
            Catalogue() with { Images = new[] { Catalogue().Images[0] with { ImageRef = "" } } },
            Catalogue() with { Images = new[] { Catalogue().Images[0] with { RequiresMokEnrollment = true } } }
        }) Assert.Throws<InvalidDataException>(() => model.ApplyCatalogue(invalid));
        Assert.Equal(Reference, model.SelectedImage!.ImageRef);
    }

    [Fact]
    public void CatalogueCopyPreservesObservedChoiceWhenCallerChangesItsArray()
    {
        var array = new[] { Catalogue().Images[0] };
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(Catalogue() with { Images = array });
        array[0] = array[0] with { ImageRef = "ghcr.io/tuna-os/other:latest" };
        Assert.True(model.SelectImage("yellowfin"));
        Assert.Equal(Reference, model.SelectedImage!.ImageRef);
    }

    [Theory]
    [InlineData("username", "Username must be lowercase")]
    [InlineData("password", "Passwords do not match")]
    [InlineData("hostname", "computer name")]
    [InlineData("disk", "20 GB")]
    [InlineData("encryption", "supported encryption")]
    [InlineData("luks", "Set a LUKS passphrase")]
    public void ActualFormFieldsExposeTheirBlockedReason(string field, string reason)
    {
        var model = Complete();
        switch (field)
        {
            case "username": model.Username = "Uppercase"; break;
            case "password": model.PasswordConfirmation = "different public fixture"; break;
            case "hostname": model.Hostname = "contains spaces"; break;
            case "disk": model.DiskSizeGb = 19; break;
            case "encryption": model.Encryption = "unknown"; break;
            case "luks": model.Encryption = "luks-passphrase"; break;
        }
        Assert.Contains(reason, model.InstallationBlockedReason);
        Assert.False(model.CanInstall);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    // The engine refuses the same names (TestInstallPolicyChecksPrimaryUsername).
    [Theory]
    [InlineData("root")]
    [InlineData("nobody")]
    [InlineData("daemon")]
    [InlineData("bin")]
    [InlineData("sys")]
    [InlineData("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")] // 33 characters
    public void PrimaryUsernameThatUseraddWouldRefuseBlocksTheForm(string username)
    {
        var model = Complete();
        model.Username = username;
        Assert.NotEmpty(model.FormProblem);
        Assert.False(model.CanInstall);
    }

    [Theory]
    [InlineData("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")] // 32 characters
    [InlineData("alice-")]
    [InlineData("a--b")]
    public void PrimaryUsernameThatTheEngineAcceptsPassesTheForm(string username)
    {
        var model = Complete();
        model.Username = username;
        Assert.Empty(model.FormProblem);
    }

    // The engine applies the same rule (TestInstallPolicyChecksDiskPassphrase).
    [Theory]
    [InlineData("luks-passphrase", "correct \"horse\" \\battery \u00e9", true)]
    [InlineData("luks-passphrase", "a\nb", false)]
    [InlineData("luks-passphrase", "secret\r\n", false)]
    [InlineData("luks-passphrase", "a\tb", false)]
    [InlineData("luks-passphrase", "a\u007f", false)]
    [InlineData("luks-passphrase", "a\u0085b", false)]
    [InlineData("none", "a\nb", true)]
    public void DiskPassphraseWithAControlCharacterBlocksTheForm(string encryption, string passphrase, bool accepted)
    {
        var model = Complete();
        model.Encryption = encryption;
        model.LuksPassphrase = passphrase;
        Assert.Equal(accepted, model.FormProblem.Length == 0);
    }

    [Fact]
    public void MatchingDriveIdentityMapsExactImageAndConfigurationWithoutInstallReceipt()
    {
        var model = Complete();
        var result = model.ApplyDriveMapping(Directive(), "hosted-current");
        Assert.True(result.Mapped);
        Assert.False(result.ImageMismatch);
        Assert.False(result.InstallDriven);
        Assert.Equal("hosted-current", result.RunId);
        Assert.Equal("1234567890abcdef1234567890abcdef", result.DirectiveId);
        var draft = model.CreateDraft();
        Assert.Equal(Reference, draft.ImageRef);
        Assert.Equal("fixture", draft.Username);
        Assert.Equal(48, draft.DiskSizeGB);
        // The catalogue default is tpm2-luks; the drive follows the Wails loop.
        Assert.Equal("none", draft.Encryption);
        Assert.False(model.CanInstall);
        Assert.DoesNotContain("public fixture password", Directive().ToString());
    }

    [Fact]
    public void ImageMismatchCannotSelectDefaultOrChangePrivateConfiguration()
    {
        var model = Complete();
        var result = model.ApplyDriveMapping(Directive("ghcr.io/tuna-os/other:latest"), "hosted-current");
        Assert.False(result.Mapped);
        Assert.True(result.ImageMismatch);
        Assert.False(result.InstallDriven);
        Assert.Equal("linux_user", model.Username);
        Assert.Equal(Reference, model.SelectedImage!.ImageRef);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
        Assert.Throws<InvalidDataException>(() => model.ApplyDriveMapping(Directive(), "hosted-current"));
        Assert.Equal("linux_user", model.Username);
    }

    [Fact]
    public void MissingStorageObservationNeverDefaultsToC()
    {
        var model = Complete();
        model.ApplyCatalogue(Catalogue() with { Storage = Array.Empty<ConfigurationStorage>() });
        model.SelectImage("yellowfin");
        Assert.False(model.SelectStorage(StorageId));
        Assert.Equal(model.StorageProblem, model.FormProblem);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    [Fact]
    public void EmptyStorageShowsTheEngineReason()
    {
        const string reason = "public fixture reason";
        var model = Complete();
        model.ApplyCatalogue(Catalogue() with { Storage = Array.Empty<ConfigurationStorage>(), StorageBlockedReason = reason });
        model.SelectImage("yellowfin");
        Assert.Equal(reason, model.StorageProblem);
        Assert.Equal(reason, model.FormProblem);
        // An engine that names no cause still leaves no silent empty list.
        model.ApplyCatalogue(Catalogue() with { Storage = Array.Empty<ConfigurationStorage>() });
        Assert.NotEqual("", model.StorageProblem);
        // A list with a choice has nothing to explain.
        model.ApplyCatalogue(Catalogue());
        Assert.Equal("", model.StorageProblem);
    }

    // The engine can refuse each install while it still lists a drive: the
    // alpha channel with BitLocker on C: and an unencrypted second drive.
    [Fact]
    public void AnEngineReasonBlocksAListedDrive()
    {
        const string reason = "public fixture reason";
        var model = Complete();
        Assert.Equal("", model.FormProblem);
        model.ApplyCatalogue(Catalogue() with { StorageBlockedReason = reason });
        model.SelectImage("yellowfin");
        Assert.Null(model.PreselectedStorage);
        Assert.True(model.SelectStorage(StorageId));
        Assert.Equal(reason, model.StorageProblem);
        Assert.Equal(reason, model.FormProblem);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    [Fact]
    public void OnlyASingleEligibleDriveIsPreselected()
    {
        var model = new ConsumerConfiguration("wootc");
        var only = Catalogue().Storage[0];
        model.ApplyCatalogue(Catalogue());
        Assert.Equal(StorageId, model.PreselectedStorage?.Id);
        model.ApplyCatalogue(Catalogue() with { Storage = new[] { only, only with { Id = "another-volume", DriveLetter = "G" } } });
        Assert.Null(model.PreselectedStorage);
        model.ApplyCatalogue(Catalogue() with { Storage = Array.Empty<ConfigurationStorage>() });
        Assert.Null(model.PreselectedStorage);
    }

    [Fact]
    public void DriveOptionShowsLetterFreeSpaceAndNewDrive()
    {
        // Whole GB, rounded down: never more than the drive has.
        var volume = Catalogue().Storage[0] with { DriveLetter = "C", FreeBytes = (185L << 30) - 1 };
        Assert.Equal("C: \u2014 184 GB free", ConsumerConfiguration.StorageLabel(volume));
        Assert.Equal("C: \u2014 create new Linux drive (184 GB free)", ConsumerConfiguration.StorageLabel(volume with { NewVolume = true }));
    }

    [Fact]
    public void EngineImageAdmissionRefusalBecomesTheDisabledReason()
    {
        var model = Complete();
        model.ApplyCatalogue(Catalogue() with { Images = new[] { Catalogue().Images[0] with {
            Admitted = false, AdmissionBlockedReason = "This image is not supported in this channel." } } });
        model.SelectImage("yellowfin");
        Assert.Equal("This image is not supported in this channel.", model.FormProblem);
        Assert.False(model.CanInstall);
    }

    [Fact]
    public void WrongRunAndReplayRefuseBeforeChangingFields()
    {
        var model = Complete();
        Assert.Throws<InvalidDataException>(() => model.ApplyDriveMapping(Directive(run: "old-run"), "hosted-current"));
        Assert.Equal("linux_user", model.Username);
        model.ApplyDriveMapping(Directive(), "hosted-current");
        model.Username = "user_choice";
        Assert.Throws<InvalidDataException>(() => model.ApplyDriveMapping(Directive(), "hosted-current"));
        Assert.Equal("user_choice", model.Username);
    }

    // "Replace Windows" is never chosen for the person, reaches the plan only
    // when chosen, and a new catalogue clears it.
    [Fact]
    public void ReplaceWindowsIsOffByDefaultAndReachesThePlan()
    {
        var model = Complete();
        Assert.False(model.ReplaceWindows);
        Assert.False(model.CreateDraft().ReplaceWindows);
        model.ReplaceWindows = true;
        Assert.True(model.CreateDraft().ReplaceWindows);
        model.ApplyCatalogue(Catalogue());
        Assert.False(model.ReplaceWindows);
    }

    // The engine refuses "Replace Windows" for a composefs or systemd-boot
    // image unless the session allows it (replaceWindowsRefusal), so the form
    // does not offer it, and lets go of a choice made for another image.
    [Theory]
    [InlineData(false, "grub2", true, false, true)]
    [InlineData(true, "grub2", true, false, false)]
    [InlineData(false, "systemd-boot", true, false, false)]
    [InlineData(true, "systemd-boot", true, false, false)]
    [InlineData(true, "systemd-boot", true, true, true)]
    [InlineData(false, "grub2", false, false, false)]
    [InlineData(true, "systemd-boot", false, true, false)]
    public void ReplaceWindowsIsOfferedOnlyForAnImageTheEngineAccepts(bool composeFs, string bootloader, bool policyOffers, bool composefsAllowed, bool offered)
    {
        var first = TwoImageCatalogue().Images[0];
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(TwoImageCatalogue() with
        {
            Images = new[] { first, TwoImageCatalogue().Images[1] with { ComposeFs = composeFs, Bootloader = bootloader } },
            ReplaceWindowsOffered = policyOffers, ReplaceWindowsComposefs = composefsAllowed,
        });
        Assert.True(model.SelectImage(first.Id));
        model.ReplaceWindows = true;
        Assert.Equal(policyOffers, model.ReplaceWindows);

        Assert.True(model.SelectImage("dakota"));
        Assert.Equal(offered, model.OffersReplaceWindows);
        Assert.Equal(offered, model.ReplaceWindows);
        // A checkbox read back late does not set it again.
        model.ReplaceWindows = true;
        Assert.Equal(offered, model.ReplaceWindows);

        // Going back offers it again, but does not choose it again.
        Assert.True(model.SelectImage(first.Id));
        Assert.Equal(policyOffers, model.OffersReplaceWindows);
        Assert.Equal(offered, model.ReplaceWindows);
    }

    // The rule reads what the engine's snapshot says about each image.
    [Fact]
    public void TheProjectionCarriesWhatReplaceWindowsNeeds()
    {
        var snapshot = new NativeConfigurationSnapshot { Policy = new() { ReplaceWindowsOffered = true, ReplaceWindowsComposefs = true } };
        snapshot.Images.Add(new NativeConfigurationImage { Image = new() { Id = "dakota", Bootloader = "systemd-boot", ComposeFs = true } });
        var catalogue = ConfigurationProjection.ToCatalogue(snapshot);
        Assert.True(catalogue.ReplaceWindowsOffered);
        Assert.True(catalogue.ReplaceWindowsComposefs);
        Assert.Equal("systemd-boot", catalogue.Images[0].Bootloader);
        Assert.True(catalogue.Images[0].ComposeFs);
        Assert.False(ConfigurationProjection.ToCatalogue(new NativeConfigurationSnapshot()).ReplaceWindowsOffered);
    }

    private static ConsumerConfiguration OfferingSwitchKeep()
    {
        var model = Complete();
        model.ApplyCatalogue(Catalogue() with { SwitchKeepOffered = true });
        Assert.True(model.SelectImage("yellowfin"));
        Assert.True(model.SelectStorage(StorageId));
        model.ApplyInstallSpace(new(Reference, "F", ConsumerConfiguration.MinimumInstallReserveGb, "registry"));
        return model;
    }

    // "Switch and keep" (#948): off by default, only where offered, cleared by
    // a new catalogue, and never together with "Replace Windows".
    [Fact]
    public void SwitchKeepIsAChoiceOfItsOwnAndOnlyWhereOffered()
    {
        var closed = Complete();
        Assert.False(closed.OffersSwitchKeep);
        closed.SwitchKeep = true;
        Assert.False(closed.SwitchKeep);

        var model = Complete();
        model.ApplyCatalogue(Catalogue() with { SwitchKeepOffered = true });
        Assert.True(model.OffersSwitchKeep);
        Assert.False(model.SwitchKeep);
        model.SwitchKeep = true;
        Assert.True(model.SwitchKeep);
        model.ReplaceWindows = true;
        Assert.True(model.ReplaceWindows);
        Assert.False(model.SwitchKeep);
        model.SwitchKeep = true;
        Assert.False(model.SwitchKeep);
        model.ReplaceWindows = false;
        model.SwitchKeep = true;
        model.ApplyCatalogue(Catalogue() with { SwitchKeepOffered = true });
        Assert.False(model.SwitchKeep);
    }

    [Fact]
    public void TheProjectionCarriesTheSwitchKeepOffer()
    {
        var snapshot = new NativeConfigurationSnapshot { Policy = new() { SwitchKeepOffered = true } };
        Assert.True(ConfigurationProjection.ToCatalogue(snapshot).SwitchKeepOffered);
        Assert.False(ConfigurationProjection.ToCatalogue(new NativeConfigurationSnapshot()).SwitchKeepOffered);
    }

    // The directive's choice reaches the plan. Where the form does not offer
    // it, the directive is refused, so a run cannot pass without it.
    [Fact]
    public void ADriveDirectiveSetsSwitchKeepOrIsRefused()
    {
        var directive = Directive();
        var chosen = new InstallDriveMapping
        {
            SchemaVersion = 1, RunId = directive.RunId, DirectiveId = directive.DirectiveId, Action = "install", ImageRef = Reference,
            Username = "fixture", Password = "public fixture password", Hostname = "fixture-pc", StorageId = StorageId,
            SwitchKeep = true,
        };
        var offered = OfferingSwitchKeep();
        Assert.True(offered.ApplyDriveMapping(chosen, "hosted-current").Mapped);
        Assert.True(offered.SwitchKeep);
        Assert.True(offered.CreateDraft().SwitchKeep);

        var closed = CompleteWithApps();
        var refused = closed.ApplyDriveMapping(chosen, "hosted-current");
        Assert.False(refused.Mapped);
        Assert.NotEqual("", refused.BlockedReason);
        Assert.False(closed.SwitchKeep);

        var absent = OfferingSwitchKeep();
        absent.SwitchKeep = true;
        Assert.True(absent.ApplyDriveMapping(Directive(), "hosted-current").Mapped);
        Assert.False(absent.SwitchKeep);
    }

    // A drive directive sets "Replace Windows" as a person's checkbox does,
    // and one that does not name it leaves it off.
    [Fact]
    public void ADriveDirectiveSetsReplaceWindows()
    {
        var absent = CompleteWithApps();
        absent.ReplaceWindows = true;
        Assert.True(absent.ApplyDriveMapping(Directive(), "hosted-current").Mapped);
        Assert.False(absent.ReplaceWindows);
        Assert.False(absent.CreateDraft().ReplaceWindows);

        var named = CompleteWithApps();
        var directive = Directive();
        Assert.True(named.ApplyDriveMapping(new InstallDriveMapping
        {
            SchemaVersion = 1, RunId = directive.RunId, DirectiveId = directive.DirectiveId, Action = "install", ImageRef = Reference,
            Username = "fixture", Password = "public fixture password", Hostname = "fixture-pc", StorageId = StorageId,
            ReplaceWindows = true,
        }, "hosted-current").Mapped);
        Assert.True(named.ReplaceWindows);
        Assert.True(named.CreateDraft().ReplaceWindows);
    }

    // Migrate links (tunaos-media-writer://migrate?image=…)

    private const string DakotaReference = "ghcr.io/projectbluefin/dakota:stable";

    private static ConfigurationCatalogue TwoImageCatalogue() => new(1, "wootc", "embedded", new string('a', 64),
        new[]
        {
            new ConfigurationImage("yellowfin", "Yellowfin GNOME", Reference, "green", true, "", false, "", false),
            new ConfigurationImage("dakota", "Dakota", DakotaReference, "experimental", true, "", false, "", false),
        }, "alpha", false,
        new ConfigurationDefaults(40, "tpm2-luks", "auto", false, false), new[] { new ConfigurationStorage(StorageId, "F",
            "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "0123456789abcdef", 128L * 1024 * 1024 * 1024, 100) });

    private static ConsumerConfiguration Linked(string image, string mode = "keep")
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(TwoImageCatalogue());
        model.SetMigrateLink(new MigrateRequest(image, mode));
        return model;
    }

    [Fact]
    public void AMigrateLinkPreselectsItsSystemByEntryId()
    {
        var model = Linked("dakota");
        Assert.Equal("dakota", model.SelectedImage?.Id);
        Assert.Equal("dakota", model.LinkedImage?.Id);
        Assert.Equal(DakotaReference, model.LinkedImageRef);
        Assert.Equal("keep", model.LinkedSwitch);
        Assert.Equal("", model.LinkNotice);
    }

    [Fact]
    public void AMigrateLinkPreselectsItsSystemByImageReference()
    {
        var model = Linked(DakotaReference);
        Assert.Equal("dakota", model.SelectedImage?.Id);
        Assert.Equal(DakotaReference, model.EffectiveImageRef(model.SelectedImage!));
    }

    [Fact]
    public void AMigrateLinkInstallsTheCatalogueReferenceInTheDraft()
    {
        var model = Linked(DakotaReference);
        Assert.Equal(DakotaReference, model.LinkedImageRef);
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "linux_user";
        model.Password = model.PasswordConfirmation = "public fixture password";
        model.Hostname = "linux-pc";
        model.ApplyInstallSpace(new(DakotaReference, "F", ConsumerConfiguration.MinimumInstallReserveGb, "registry"));
        Assert.Equal(DakotaReference, model.CreateDraft().ImageRef);
        Assert.False(model.ReplaceWindows, "a link's switch=replace is recorded, never applied to ReplaceWindows");
    }

    [Fact]
    public void AMigrateLinkSwitchModeIsRecordedNotApplied()
    {
        var model = Linked("dakota", "replace");
        Assert.Equal("replace", model.LinkedSwitch);
        Assert.False(model.ReplaceWindows);
    }

    [Fact]
    public void AMigrateLinkWaitsForTheCatalogue()
    {
        var model = new ConsumerConfiguration("wootc");
        model.SetMigrateLink(new MigrateRequest("dakota"));
        Assert.Null(model.SelectedImage); // nothing to match before the catalogue loads
        model.ApplyCatalogue(TwoImageCatalogue());
        Assert.Equal("dakota", model.SelectedImage?.Id);
        Assert.Equal("dakota", model.LinkedImage?.Id);
    }

    [Fact]
    public void AMigrateLinkForAnUnknownSystemIsRefused()
    {
        var model = Linked("ohio");
        Assert.Null(model.SelectedImage);
        Assert.Null(model.LinkedImage);
        Assert.Equal("This link cannot be opened. The catalogue does not offer ohio.", model.LinkNotice);
    }

    [Fact]
    public void PickingAnotherSystemClearsTheLink()
    {
        var model = Linked("dakota");
        Assert.True(model.SelectImage("yellowfin"));
        Assert.Null(model.LinkedImage);
        Assert.Equal("", model.LinkedImageRef);
        Assert.Equal("keep", model.LinkedSwitch);
        Assert.Equal(Reference, model.EffectiveImageRef(model.SelectedImage!));
    }
}
