using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// Machine policy as the shell presents it (HKLM\SOFTWARE\Policies\<policyKey>).
// The engine enforces the same policy; these pin the shell's own reading.
public sealed class OrganizationPolicyTests
{
    // A registry stand-in: values by (subkey, name); "" is the policy key.
    private sealed class FakeSource(Dictionary<(string Subkey, string Name), object>? values = null) : IPolicySource
    {
        private readonly Dictionary<(string Subkey, string Name), object> values = values ?? new();
        public object? Value(string subkey, string name) => values.TryGetValue((subkey, name), out var value) ? value : null;
        public IReadOnlyList<object> Values(string subkey) => values.Where(pair => pair.Key.Subkey == subkey).Select(pair => pair.Value).ToArray();
    }

    private static OrganizationPolicy Read(params ((string, string) Key, object Value)[] values) =>
        OrganizationPolicy.Read(new FakeSource(values.ToDictionary(item => item.Key, item => item.Value)));

    private static readonly LaunchParse Link = LaunchLink.Parse("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64");
    private static readonly LaunchParse MigrateLink = LaunchLink.Parse("tunaos-media-writer://migrate?image=ohio");

    [Fact]
    public void AMissingKeyIsNoPolicy()
    {
        var policy = OrganizationPolicy.Read(new FakeSource());
        Assert.Equal(OrganizationPolicy.None with { AllowedImages = policy.AllowedImages }, policy);
        Assert.Empty(policy.AllowedImages);
        Assert.False(policy.IsManaged);
    }

    [Theory]
    [InlineData(1, true)]
    [InlineData(2, true)]
    [InlineData(0, false)]
    public void ADwordSwitchIsOnWhenNonzero(int value, bool on)
    {
        var policy = Read((("", "DisableMigrate"), value), (("", "DisableWriteMedia"), value));
        Assert.Equal(on, policy.DisableMigrate);
        Assert.Equal(on, policy.DisableWriteMedia);
        Assert.Equal(on, policy.IsManaged);
    }

    [Fact]
    public void AWrongTypeLeavesThePolicyUnset()
    {
        var policy = Read((("", "DisableMigrate"), "1"), (("", "DisableWriteMedia"), 1L), (("", "DiskSizeGB"), "64"), (("", "DefaultImage"), 3));
        Assert.False(policy.DisableMigrate);
        Assert.False(policy.DisableWriteMedia);
        Assert.Null(policy.DiskSizeGb);
        Assert.Equal("", policy.DefaultImage);
        Assert.False(policy.IsManaged);
    }

    [Fact]
    public void AllowedImagesAreTheSubkeyStringValues()
    {
        var policy = Read(
            (("AllowedImages", "1"), "bluefin"),
            (("AllowedImages", "second"), " ghcr.io/ublue-os/aurora:stable "),
            (("AllowedImages", "duplicate"), "bluefin"),
            (("AllowedImages", "empty"), "  "),
            (("AllowedImages", "number"), 7),
            (("", "bluefin"), "not in the subkey"));
        Assert.Equal(new[] { "bluefin", "ghcr.io/ublue-os/aurora:stable" }, policy.AllowedImages.Order(StringComparer.Ordinal));
    }

    [Fact]
    public void AnEmptyAllowedImagesSubkeyIsNoRestriction()
    {
        var policy = Read((("AllowedImages", "1"), ""));
        Assert.Empty(policy.AllowedImages);
        Assert.False(policy.IsManaged);
    }

    [Theory]
    [InlineData(64, 64)]
    [InlineData(20, 20)]
    [InlineData(2048, 2048)]
    [InlineData(19, null)]
    [InlineData(4096, null)]
    [InlineData(0, null)]
    public void DiskSizeIsFixedOnlyInTheEngineRange(int value, int? fixedGb) =>
        Assert.Equal(fixedGb, Read((("", "DiskSizeGB"), value)).DiskSizeGb);

    [Fact]
    public void DefaultImageAndManagedInstallAreRead()
    {
        var policy = Read((("", "DefaultImage"), " dakota "), (("ManagedInstall", "Enabled"), 1));
        Assert.Equal("dakota", policy.DefaultImage);
        Assert.True(policy.ManagedInstall);
        Assert.True(policy.IsManaged);
    }

    [Theory]
    [InlineData("{}", "wootc")]
    [InlineData("""{"policyKey":""}""", "wootc")]
    [InlineData("""{"policyKey":null}""", "wootc")]
    [InlineData("""{"policyKey":"wootc"}""", "wootc")]
    [InlineData("""{"policyKey":"TunaOS\\MediaWriter"}""", @"TunaOS\MediaWriter")]
    [InlineData("""{"policyKey":"Bluefin\\Installer"}""", @"Bluefin\Installer")]
    public void ThePolicyKeyComesFromTheBrand(string brandJson, string key)
    {
        Assert.Equal(key, OrganizationPolicy.PolicyKey(brandJson));
        Assert.Equal($@"SOFTWARE\Policies\{key}", OrganizationPolicy.RegistryPath(key));
    }

    [Theory]
    [InlineData("""{"policyKey":"\\TunaOS"}""")]
    [InlineData("""{"policyKey":"TunaOS\\"}""")]
    [InlineData("""{"policyKey":"TunaOS\\\\MediaWriter"}""")]
    [InlineData("""{"policyKey":"Tuna OS"}""")]
    [InlineData("""{"policyKey":1}""")]
    public void AMalformedPolicyKeyIsABrokenBrand(string brandJson) =>
        Assert.Throws<InvalidDataException>(() => OrganizationPolicy.PolicyKey(brandJson));

    [Fact]
    public void WithoutPolicyBothModesAreOfferedAndMigrateOpensFirst()
    {
        var decision = ModeDecision.Decide(OrganizationPolicy.None, null);
        Assert.True(decision.MigrateAvailable);
        Assert.True(decision.WriteAvailable);
        Assert.Equal(ShellMode.Migrate, decision.Initial);
        Assert.Equal("", decision.LinkRefusal);
    }

    [Fact]
    public void WithoutPolicyALinkOpensTheWriter()
    {
        var decision = ModeDecision.Decide(OrganizationPolicy.None, Link);
        Assert.Equal(ShellMode.Write, decision.Initial);
        Assert.Same(Link, decision.Launch);
        Assert.Equal("", decision.LinkRefusal);
    }

    [Fact]
    public void DisableMigrateLeavesOnlyTheWriter()
    {
        var decision = ModeDecision.Decide(OrganizationPolicy.None with { DisableMigrate = true }, null);
        Assert.False(decision.MigrateAvailable);
        Assert.True(decision.WriteAvailable);
        Assert.Equal(ShellMode.Write, decision.Initial);
    }

    [Fact]
    public void DisableWriteMediaLeavesOnlyMigrate()
    {
        var decision = ModeDecision.Decide(OrganizationPolicy.None with { DisableWriteMedia = true }, null);
        Assert.True(decision.MigrateAvailable);
        Assert.False(decision.WriteAvailable);
        Assert.Equal(ShellMode.Migrate, decision.Initial);
        Assert.Equal("", decision.LinkRefusal);
    }

    [Fact]
    public void BothOffTurnsTheAppOff()
    {
        var decision = ModeDecision.Decide(OrganizationPolicy.None with { DisableMigrate = true, DisableWriteMedia = true }, Link);
        Assert.False(decision.MigrateAvailable);
        Assert.False(decision.WriteAvailable);
        Assert.Equal(ShellMode.TurnedOff, decision.Initial);
        Assert.Null(decision.Launch);
        Assert.Equal(PolicyText.LinkRefused, decision.LinkRefusal);
        Assert.Contains("turned off Bluefin Installer", PolicyText.AppTurnedOff("Bluefin Installer"));
    }

    [Fact]
    public void DisableWriteMediaRefusesLaunchLinksWithThePolicyText()
    {
        foreach (var link in new[] { Link, LaunchLink.FromTarget("bonito:gnome:linux/amd64"), LaunchLink.Parse("tunaos-media-writer://write") })
        {
            var decision = ModeDecision.Decide(OrganizationPolicy.None with { DisableWriteMedia = true }, link);
            Assert.Null(decision.Launch);
            Assert.Equal(ShellMode.Migrate, decision.Initial);
            Assert.Equal("This link cannot be opened. Turned off by your organization.", decision.LinkRefusal);
            Assert.EndsWith(PolicyText.TurnedOff, decision.LinkRefusal);
        }
    }

    [Fact]
    public void WithoutPolicyAMigrateLinkOpensMigrate()
    {
        var decision = ModeDecision.Decide(OrganizationPolicy.None, MigrateLink);
        Assert.Equal(ShellMode.Migrate, decision.Initial);
        Assert.Same(MigrateLink, decision.Launch);
        Assert.Equal("", decision.LinkRefusal);
    }

    [Fact]
    public void DisableMigrateRefusesMigrateLinksButNotBuildLinks()
    {
        var refused = ModeDecision.Decide(OrganizationPolicy.None with { DisableMigrate = true }, MigrateLink);
        Assert.Null(refused.Launch);
        Assert.Equal(ShellMode.Write, refused.Initial);
        Assert.Equal(PolicyText.LinkRefused, refused.LinkRefusal);

        var kept = ModeDecision.Decide(OrganizationPolicy.None with { DisableMigrate = true }, Link);
        Assert.Same(Link, kept.Launch);
        Assert.Equal(ShellMode.Write, kept.Initial);
        Assert.Equal("", kept.LinkRefusal);
    }

    [Fact]
    public void DisableWriteMediaRefusesBuildLinksButNotMigrateLinks()
    {
        var refused = ModeDecision.Decide(OrganizationPolicy.None with { DisableWriteMedia = true }, Link);
        Assert.Null(refused.Launch);
        Assert.Equal(ShellMode.Migrate, refused.Initial);
        Assert.Equal(PolicyText.LinkRefused, refused.LinkRefusal);

        var kept = ModeDecision.Decide(OrganizationPolicy.None with { DisableWriteMedia = true }, MigrateLink);
        Assert.Same(MigrateLink, kept.Launch);
        Assert.Equal(ShellMode.Migrate, kept.Initial);
        Assert.Equal("", kept.LinkRefusal);
    }

    [Fact]
    public void ManagedConfigurationPreselectsAnOfferedDefaultAndFixesTheDiskSize()
    {
        var configuration = Configured(OrganizationPolicy.None with { DefaultImage = "aurora", DiskSizeGb = 64 });
        Assert.Equal("aurora", configuration.SelectedImage?.Id);
        Assert.Equal(64, configuration.FixedDiskSizeGb);
        configuration.DiskSizeGb = 30;
        Assert.Equal(64, configuration.DiskSizeGb);
    }

    [Theory]
    [InlineData("aurora")]
    [InlineData("ublue-os/aurora")]
    public void ADefaultNamedByIdOrListingSelectsTheImage(string name) =>
        Assert.Equal("aurora", Configured(OrganizationPolicy.None with { DefaultImage = name }).SelectedImage?.Id);

    [Fact]
    public void AnUnknownDefaultListingSelectsNothing() =>
        Assert.Null(Configured(OrganizationPolicy.None with { DefaultImage = "ublue-os/unknown" }).SelectedImage);

    [Fact]
    public void ADefaultTheEngineDidNotOfferSelectsNothing()
    {
        var configuration = Configured(OrganizationPolicy.None with { DefaultImage = "bazzite" });
        Assert.Null(configuration.SelectedImage);
        Assert.Null(configuration.FixedDiskSizeGb);
        configuration.DiskSizeGb = 30;
        Assert.Equal(30, configuration.DiskSizeGb);
    }

    [Fact]
    public void AFixedDiskSizeIsNeverLoweredToFitTheDrive()
    {
        var configuration = Configured(OrganizationPolicy.None with { DefaultImage = "aurora", DiskSizeGb = 200 });
        configuration.SelectStorage("volume-c");
        configuration.Username = "ada";
        configuration.Password = "secret";
        configuration.PasswordConfirmation = "secret";
        configuration.Encryption = "none";
        configuration.ApplyInstallSpace(new("ghcr.io/ublue-os/aurora:stable", "C", 22, "default"));
        Assert.Equal(200, configuration.DiskSizeGb);
        Assert.Contains("Your organization set 200 GB for Linux", configuration.FormProblem);
    }

    // The engine has already dropped images AllowedImages does not match.
    private static ConsumerConfiguration Configured(OrganizationPolicy policy)
    {
        var configuration = new ConsumerConfiguration("wootc");
        configuration.ApplyCatalogue(new ConfigurationCatalogue(1, "wootc", "embedded", new string('a', 64),
            [
                new("bluefin", "Bluefin", "ghcr.io/ublue-os/bluefin:stable", "green", true, "", false, "", true),
                new("aurora", "Aurora", "ghcr.io/ublue-os/aurora:stable", "green", true, "", false, "", true, Listing: "ublue-os/aurora"),
            ], "stable", false, new(40, "none", "auto", false, false),
            [new("volume-c", "C", Guid.NewGuid().ToString(), Guid.NewGuid().ToString(), "0123456789abcdef", 150L << 30, 2048)]));
        configuration.ApplyOrganizationPolicy(policy);
        return configuration;
    }
}
