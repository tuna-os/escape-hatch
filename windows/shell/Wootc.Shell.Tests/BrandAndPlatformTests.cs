using System.Text.Json;
using System.Text.RegularExpressions;
using System.Xml.Linq;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class BrandAndPlatformTests
{
    private static string Repository
    {
        get
        {
            for (var directory = new DirectoryInfo(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
                if (File.Exists(Path.Combine(directory.FullName, "shell", "global.json"))) return directory.FullName;
            throw new InvalidOperationException("Repository root not found");
        }
    }

    public static IEnumerable<object[]> ShippedBrands() =>
        Directory.GetDirectories(Path.Combine(Repository, "app", "branding")).Select(d => new object[] { Path.GetFileName(d) });

    [Theory]
    [MemberData(nameof(ShippedBrands))]
    public void EveryShippedBrandTranslatesToAValidNativeTheme(string id)
    {
        var brand = JsonSerializer.Deserialize<Branding>(File.ReadAllText(Path.Combine(Repository, "app", "branding", id, "brand.json")))!;
        var theme = BrandTheme.From(brand);
        Assert.Equal(!string.IsNullOrEmpty(brand.Accent), theme.Accent is not null);
        Assert.Equal(!string.IsNullOrEmpty(brand.Background), theme.Ground != BrandGround.System);
    }

    [Fact]
    public void DarkBrandGroundsSelectTheDarkControlTheme()
    {
        var bazzite = new Branding { Accent = "#8a2be2", AccentText = "#ffffff", Background = "#0f0f0f", Card = "#1c1c1c", Text = "#f0f0f0" };
        var theme = BrandTheme.From(bazzite);
        Assert.Equal(BrandGround.Dark, theme.Ground);
        Assert.Equal(new BrandColor(0x8a, 0x2b, 0xe2), theme.Accent);
        Assert.Equal(BrandGround.Light, BrandTheme.From(new Branding { Background = "#fafafa", Card = "#ffffff", Text = "#111111" }).Ground);
        Assert.Equal(BrandGround.System, BrandTheme.From(new Branding { Accent = "#2f9e8f", AccentText = "#ffffff" }).Ground);
    }

    [Theory]
    [InlineData("8a2be2")]
    [InlineData("#8a2be")]
    [InlineData("#8a2be2ff")]
    [InlineData("purple")]
    [InlineData("#gg0000")]
    [InlineData("rgb(1,2,3)")]
    public void NonHexColoursAreRefused(string value) =>
        Assert.Throws<InvalidDataException>(() => BrandTheme.From(new Branding { Accent = value, AccentText = "#ffffff" }));

    [Fact]
    public void UnreadableOrPartialPalettesAreRefused()
    {
        Assert.Throws<InvalidDataException>(() => BrandTheme.From(new Branding { Accent = "#ffffff", AccentText = "#fefefe" }));
        Assert.Throws<InvalidDataException>(() => BrandTheme.From(new Branding { Accent = "#3550ec" }));
        Assert.Throws<InvalidDataException>(() => BrandTheme.From(new Branding { Background = "#000000", Text = "#ffffff" }));
        Assert.Throws<InvalidDataException>(() => BrandTheme.From(new Branding { Background = "#000000", Card = "#111111", Text = "#222222" }));
        Assert.Throws<InvalidDataException>(() => BrandTheme.From(new Branding { FontFamily = "ms-appx:///font.ttf#Evil" }));
    }

    [Theory]
    [InlineData(10, 0, 17762, false)]
    [InlineData(10, 0, 14393, false)]
    [InlineData(6, 3, 9600, false)]
    [InlineData(10, 0, 17763, true)]
    [InlineData(10, 0, 26100, true)]
    [InlineData(11, 0, 0, true)]
    public void MinimumOsAdmitsOnlyTheFloorAndLater(int major, int minor, int build, bool supported)
    {
        var observed = new Version(major, minor, build);
        Assert.Equal(supported, MinimumOs.IsSupported(observed));
        if (!supported) Assert.Contains($"build {build}", MinimumOs.RefusalMessage(observed));
    }

    // TargetPlatformMinVersion, SupportedOSPlatformVersion and the setup's
    // MinVersion are separate settings. They must all name the runtime floor.
    [Fact]
    public void ProjectAndSetupFloorsMatchTheRuntimeGate()
    {
        string floor = MinimumOs.Floor.ToString(4);
        foreach (string project in new[] { "Wootc.Shell/Wootc.Shell.csproj", "Wootc.Shell.Native/Wootc.Shell.Native.csproj" })
        {
            var properties = XDocument.Load(Path.Combine(Repository, "shell", project)).Descendants("PropertyGroup").Elements().ToList();
            var supported = properties.Where(e => e.Name.LocalName == "SupportedOSPlatformVersion").Select(e => e.Value).ToList();
            Assert.Equal(new[] { floor }, supported);
            if (project.StartsWith("Wootc.Shell/", StringComparison.Ordinal))
                Assert.Equal(new[] { floor }, properties.Where(e => e.Name.LocalName == "TargetPlatformMinVersion").Select(e => e.Value));
        }
        string setup = File.ReadAllText(Path.Combine(Repository, "shell", "packaging", "preview.iss"));
        Assert.Equal($"10.0.{MinimumOs.Build}", Regex.Match(setup, @"^MinVersion=(\S+)\s*$", RegexOptions.Multiline).Groups[1].Value);
    }

    private static ConfigurationImage Image(string name, string imageRef, string desktop = "", string distinguisher = "") =>
        new(name.ToLowerInvariant(), name, imageRef, "green", true, "", false, "", true, desktop, "", distinguisher);

    [Theory]
    [MemberData(nameof(ShippedBrands))]
    public void OnlyBrandsWithoutTheirOwnCatalogAreVendorNeutral(string id)
    {
        var brand = JsonSerializer.Deserialize<Branding>(File.ReadAllText(Path.Combine(Repository, "app", "branding", id, "brand.json")))!;
        bool neutral = BrandIdentity.IsVendorNeutral(brand);
        Assert.Equal(brand.Catalog.Count == 0, neutral);
        var bluefin = Image("Bluefin", "ghcr.io/ublue-os/bluefin:stable");
        if (neutral)
        {
            // Nothing in a neutral header names the brand's distribution
            // until the person picks a system, and then it names that system.
            Assert.NotEqual(brand.Name, BrandIdentity.Subtitle(brand, null));
            Assert.Equal(MigrateFlow.ImageTitle(bluefin), BrandIdentity.Subtitle(brand, bluefin));
            Assert.Equal(MigrateFlow.ImageTitle(bluefin), BrandIdentity.TitleBarSubtitle(brand, bluefin));
            // The USB writer's header is about the stick, whatever was picked
            // for a move.
            Assert.Equal(BrandIdentity.StickSubtitle, BrandIdentity.Subtitle(brand, bluefin, makingStick: true));
            Assert.Equal("", BrandIdentity.TitleBarSubtitle(brand, bluefin, makingStick: true));
            // The install and done pages name the system being installed.
            Assert.Equal(MigrateFlow.ImageTitle(bluefin), BrandIdentity.SystemName(brand, bluefin));
        }
        else
        {
            // A vendor's own build keeps its name whatever is picked.
            Assert.Equal(brand.Name, BrandIdentity.Subtitle(brand, null));
            Assert.Equal(brand.Name, BrandIdentity.Subtitle(brand, bluefin));
            Assert.Equal("", BrandIdentity.TitleBarSubtitle(brand, bluefin));
            Assert.Equal(brand.Name, BrandIdentity.Subtitle(brand, bluefin, makingStick: true));
            Assert.Equal(brand.Name, BrandIdentity.SystemName(brand, bluefin));
        }
        Assert.Equal(brand.Name, BrandIdentity.SystemName(brand, null));
        // Screen text: a neutral build never calls the installed system by
        // the brand's own distribution, and the brand itself is untouched.
        string name = brand.Name;
        var manage = BrandIdentity.ForScreens(brand, null);
        var install = BrandIdentity.ForScreens(brand, bluefin);
        Assert.Equal(name, brand.Name);
        if (neutral)
        {
            Assert.Equal(BrandIdentity.NeutralSystemName, manage.Name);
            Assert.Equal(MigrateFlow.ImageTitle(bluefin), install.Name);
            Assert.DoesNotContain(name, MaintenanceText.ManageTitle(manage));
            Assert.DoesNotContain(name, MigrateFlow.WayBack(manage));
            Assert.Equal(brand.ProductName, manage.ProductName);
            Assert.True(BrandIdentity.IsVendorNeutral(manage));
        }
        else
        {
            Assert.Same(brand, manage);
            Assert.Same(brand, install);
        }
        Assert.Equal("", BrandIdentity.TitleBarSubtitle(brand, null));
    }

    [Fact]
    public void ASystemsMarkIsTheFirstLetterOfItsDisplayedName()
    {
        Assert.Equal("B", BrandIdentity.Monogram(Image("Bluefin", "ghcr.io/ublue-os/bluefin:stable")));
        Assert.Equal("T", BrandIdentity.Monogram(Image("Yellowfin", MigrateFlow.TunaOSRegistry + "yellowfin:gnome", "GNOME", "AlmaLinux Kitten")));
        Assert.Equal("Z", BrandIdentity.Monogram("  zirconium"));
        Assert.Equal("É", BrandIdentity.Monogram("élan"));
        Assert.Equal("", BrandIdentity.Monogram("— ·"));
    }

    // The app offers systems of several projects, so a text that shows before
    // a person picks one, or about another project's system, names no TunaOS.
    [Fact]
    public void GeneralScreensNameNoSystem()
    {
        var fixedTexts = new[] { typeof(MigrateFlow), typeof(MediaWriterText), typeof(BrandIdentity), typeof(PolicyText) }
            .SelectMany(type => type.GetFields())
            .Where(field => field.IsLiteral && field.FieldType == typeof(string))
            .Select(field => (string)field.GetRawConstantValue()!).ToArray();
        Assert.Contains(MediaWriterText.MigrateMode, fixedTexts);
        var other = new[]
        {
            MediaWriterText.BootablesSigner(new WriterBootables("ublue-os/bazzite", "ghcr.io/ublue-os/bazzite:stable", "sha256:0", "ublue-os/bazzite")),
            MediaWriterText.SystemAbout(new HelperSystem("vanilla-os", "Vanilla OS", "", "github.com/Vanilla-OS", "vanilla.iso", 1)),
        };
        Assert.DoesNotContain(fixedTexts.Concat(other), text => text.Contains("TunaOS", StringComparison.Ordinal));
    }
}
