using System.Text.Json;
using System.Xml.Linq;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

// The Bootables list of the writer (#945). The list rules mirror
// macos/.../ListingTests.swift; the flow rules run over a fake helper.
public sealed class MediaWriterListingTests : IDisposable
{
    private readonly string cache = Path.Combine(Path.GetTempPath(), $"wootc-media-list-{Guid.NewGuid():N}");

    public void Dispose()
    {
        if (Directory.Exists(cache)) Directory.Delete(cache, true);
    }

    private static Listing Item(string id, string name, string variant = "", string desktop = "kde", string family = "f",
        bool experimental = false, bool recommended = false, string note = "") =>
        new(id, name, variant, variant.Length == 0 ? name : $"{name} {variant}", "", note, desktop, desktop.ToUpperInvariant(),
            "Fedora", family, $"Family {family}", "", experimental, recommended, "", "", "");

    private static readonly Listing[] Sample =
    [
        Item("a/x-gnome", "X", "GNOME", "gnome"), Item("a/x", "X"), Item("a/new", "A new one", experimental: true),
        Item("a/server", "Server", desktop: "none"), Item("b/y-nvidia", "Y", "NVIDIA", family: "g"),
        Item("b/y-start", "Y", "Start", family: "g", note: "Start here if you are new."),
    ];

    // The list only makes USB sticks, so it sits under the heading for a
    // different computer, and "For This Computer" comes last, as on the Mac.
    [Fact]
    public void ListSitsInTheSectionForADifferentComputer()
    {
        var root = new DirectoryInfo(AppContext.BaseDirectory);
        while (root is not null && !Directory.Exists(Path.Combine(root.FullName, "shell", "Wootc.Shell"))) root = root.Parent;
        Assert.NotNull(root);
        var view = XDocument.Load(Path.Combine(root.FullName, "shell", "Wootc.Shell", "MediaWriter", "MediaWriterView.xaml"));
        XNamespace x = "http://schemas.microsoft.com/winfx/2006/xaml";
        var names = view.Descendants().Select(element => (string?)element.Attribute(x + "Name")).ToList();
        int Place(string name)
        {
            Assert.Contains(name, names);
            return names.IndexOf(name);
        }

        Assert.True(Place("WriterOtherComputerHeading") < Place("WriterSystemsPanel"));
        Assert.True(Place("WriterSystemsPanel") < Place("WriterThisComputerPanel"));
    }

    [Fact]
    public void ListGroupsVersionsUnderTheirSystemAndProject()
    {
        var families = SystemList.Families(Sample);
        Assert.Equal(["f", "g"], families.Select(family => family.Id));
        // The preview comes last although its name sorts first; no server.
        Assert.Equal(["a/x", "a/new"], families[0].Systems.Select(system => system.First.Id));
        Assert.Equal(["a/x", "a/x-gnome"], families[0].Systems[0].Versions.Select(version => version.Id));
        Assert.Equal("b/y-start", families[1].Systems[0].First.Id);
        Assert.Equal(["a/x", "a/x-gnome"], SystemList.Versions("a/x-gnome", Sample).Select(version => version.Id));
        Assert.Equal(["gnome", "kde"], SystemList.Desktops(Sample).Select(desktop => desktop.Id));
    }

    [Fact]
    public void ListFilters()
    {
        Listing[] list = [Item("a/x", "Bazzite"), Item("a/z", "Bluefin", desktop: "gnome")];
        static IEnumerable<string> Ids(IEnumerable<SystemFamily> families) => families.SelectMany(family => family.Systems).Select(system => system.First.Id);
        Assert.Equal(["a/z"], Ids(SystemList.Families(list, desktop: "gnome")));
        Assert.Equal(["a/x"], Ids(SystemList.Families(list, search: "fedora  BAZZ")));
        Assert.Empty(SystemList.Families(list, search: "arch"));
    }

    [Fact]
    public void RecommendedSystemsAreNewHereAndOnlyThere()
    {
        Listing[] list = [Item("a/x", "X", recommended: true), Item("a/y", "Y"), Item("b/z", "Z", family: "g", recommended: true)];
        var shown = SystemList.Shown(list, "", "");
        Assert.Equal(["a/x", "b/z"], shown.NewHere.Select(system => system.First.Id));
        Assert.Equal(["a/y"], shown.Families.SelectMany(family => family.Systems).Select(system => system.First.Id));
        Assert.Equal(["f"], shown.Families.Select(family => family.Id));
        var searched = SystemList.Shown(list, "", "x");
        Assert.Empty(searched.NewHere);
        Assert.Single(searched.Families);
    }

    private const string Catalog = """{"event":"catalog","snapshotDigest":"sha256:aa","defaultTarget":"yellowfin:gnome:linux/amd64","desktops":[{"id":"gnome","label":"GNOME"}],"bases":[{"id":"yellowfin","label":"AlmaLinux"}],"targets":[{"id":"yellowfin:gnome:linux/amd64","base":"yellowfin","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/yellowfin:gnome","compressedSize":1}]}""";
    private const string Listings = """{"event":"listings","listings":[{"listing":"ublue-os/bazzite","name":"Bazzite","variant":"","displayName":"Bazzite","summary":"s","variantNote":"","desktop":"kde","desktopName":"KDE Plasma","base":"Fedora","family":"ublue","familyName":"Universal Blue","familySummary":"","experimental":false,"recommended":true,"logo":"","logoDark":"","color":"#112233"},{"listing":"ublue-os/bluefin","name":"Bluefin","displayName":"Bluefin","desktop":"gnome","family":"ublue"},{"name":"no id"}]}""";
    private const string Signer = "ublue-os/bazzite";
    private const string Image = "ghcr.io/ublue-os/bazzite:stable";

    private static void Check(FakeHelperRun run)
    {
        string listing = run.Subcommand[2];
        run.Emit($$"""{"event":"bootables","listing":"{{listing}}","displayName":"Bazzite","image":"{{Image}}","digest":"sha256:ab"}""");
        run.Emit($$"""{"event":"signature","image":"{{Image}}","signedBy":"{{Signer}}","method":"keyless","keyPath":"","platformDigest":"sha256:cd"}""");
    }

    private static FakeHelperLauncher Helper(Func<FakeHelperRun, Task<int?>>? other = null) => new(async run =>
    {
        if (other is not null && await other(run) is int code) return code;
        switch (run.Subcommand[0])
        {
            case "catalog": run.Emit(Catalog); return 0;
            case "drives": run.Emit("""{"event":"drives","drives":[{"id":"usb-1","name":"Stick","sizeBytes":32000000000,"bus":"usb","removable":true,"mounted":[],"systemDisk":false}]}"""); return 0;
            case "systems": run.Emit("""{"event":"systems","systems":[]}"""); return 0;
            case "listings": run.Emit(Listings); return 0;
            case "check-image": Check(run); return 0;
            case "build":
                Check(run);
                run.Emit("""{"event":"done","path":"staged.iso","bytes":1,"sha256":"ab"}""");
                return 0;
            case "write": run.Emit("""{"event":"done","device":"usb-1","bytes":1,"verified":true}"""); return 0;
            default: return 2;
        }
    });

    private MediaWriterFlow Flow(FakeHelperLauncher launcher, string refusal = "", string platform = "linux/amd64", string? systemsRefusal = null) =>
        new(new MediaHelperClient("tunaos-media-helper.exe", launcher, Path.Combine(cache, "runs"), pollInterval: TimeSpan.FromMilliseconds(10)), cache, platform, refusal, systemsRefusal);

    [Fact]
    public async Task TheListIsReadAndAChosenListingIsCheckedThenBuilt()
    {
        var launcher = Helper();
        var flow = Flow(launcher);
        await flow.LoadAsync();
        Assert.Equal(["ublue-os/bazzite", "ublue-os/bluefin"], flow.Listings.Select(listing => listing.Id));
        Assert.Equal("#112233", flow.Listings[0].Color);
        flow.SelectListing("ublue-os/bazzite");
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        await flow.OpenListingAsync();
        Assert.False(flow.LinkRefused, flow.LinkMessage);
        Assert.Equal("bootables:ublue-os/bazzite", flow.SelectedImage!.TargetId);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "build" or "write");

        flow.SelectDrive("usb-1");
        flow.Continue();
        await flow.WriteAsync();
        Assert.True(flow.Screen == WriterScreen.Done, flow.Outcome?.Message);
        var build = launcher.Runs.Single(run => run.Subcommand[0] == "build");
        Assert.Equal(["build", "--bootables", "ublue-os/bazzite"], build.Subcommand.Take(3));
    }

    [Fact]
    public async Task ARefusedCheckSelectsAndWritesNothing()
    {
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "check-image") return Task.FromResult<int?>(null);
            run.Emit("""{"event":"error","kind":"signature","message":"Not signed."}""");
            return Task.FromResult<int?>(1);
        }));
        await flow.LoadAsync();
        flow.SelectListing("ublue-os/bazzite");
        await flow.OpenListingAsync();
        Assert.Equal("Not signed.", flow.ListingProblem);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.DoesNotContain(flow.Images, image => image.Bootables is not null);
        flow.SelectListing("ublue-os/bluefin");
        Assert.Equal("", flow.ListingProblem);
        Assert.False(flow.LinkRefused);
        Assert.Equal("", flow.LinkMessage);
    }

    // The warning of a newer link is not the open system's to erase.
    [Fact]
    public async Task LeavingARefusedSystemKeepsANewerLinkRefusal()
    {
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "check-image") return Task.FromResult<int?>(null);
            run.Emit("""{"event":"error","kind":"signature","message":"Not signed."}""");
            return Task.FromResult<int?>(1);
        }));
        await flow.LoadAsync();
        flow.SelectListing("ublue-os/bazzite");
        await flow.OpenListingAsync();
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=nope"));
        string refusal = flow.LinkMessage;
        flow.SelectListing(null);
        Assert.True(flow.LinkRefused);
        Assert.Equal(refusal, flow.LinkMessage);
    }

    [Theory]
    [InlineData(false, false, new string[0])]
    [InlineData(true, false, new[] { MediaWriterText.GoodFirstDesktop })]
    [InlineData(false, true, new[] { MediaWriterText.Experimental })]
    [InlineData(true, true, new[] { MediaWriterText.GoodFirstDesktop, MediaWriterText.Experimental })]
    public void AListRowShowsEveryTagOfItsSystem(bool recommended, bool experimental, string[] tags) =>
        Assert.Equal(tags, MediaWriterText.ListingRowTags(Item("a/x", "X", recommended: recommended, experimental: experimental)));

    [Fact]
    public void BackReturnsToTheRowOfTheOpenSystem()
    {
        Assert.Equal("a/x", SystemList.RowOf("a/x-gnome", Sample, SystemList.Shown(Sample, "", "")));
        // A filter may show the system by another version than its first.
        Assert.Equal("a/x-gnome", SystemList.RowOf("a/x", Sample, SystemList.Shown(Sample, "gnome", "")));
        Listing[] suggested = [Item("a/x", "X", recommended: true)];
        Assert.Equal("a/x", SystemList.RowOf("a/x", suggested, SystemList.Shown(suggested, "", "")));
        Assert.Null(SystemList.RowOf("a/x", Sample, SystemList.Shown(Sample, "", "no such words")));
    }

    private const string OwnImage = "ghcr.io/me/my-os";
    private const string OwnDigest = "sha256:cd";

    private static FakeHelperLauncher OwnHelper(string signedBy = "me/my-os", string builtDigest = OwnDigest) => Helper(run =>
    {
        if (run.Subcommand[0] is not ("check-image" or "build")) return Task.FromResult<int?>(null);
        string digest = run.Subcommand[0] == "build" ? builtDigest : OwnDigest;
        run.Emit($$"""{"event":"signature","image":"{{OwnImage}}:latest","signedBy":"{{signedBy}}","method":"keyless","platformDigest":"{{digest}}","installer":true}""");
        if (run.Subcommand[0] == "build") run.Emit("""{"event":"done","path":"staged.iso","bytes":1,"sha256":"ab"}""");
        return Task.FromResult<int?>(0);
    });

    [Fact]
    public async Task AnOwnImageIsCheckedForItsSignerThenBuilt()
    {
        var launcher = OwnHelper();
        var flow = Flow(launcher);
        await flow.LoadAsync();
        await flow.CheckOwnImageAsync($" {OwnImage} ", "me/my-os");
        Assert.Equal("", flow.OwnImageProblem);
        Assert.Equal(OwnImage + ":latest", flow.SelectedImage!.Target.Image);
        Assert.False(flow.SelectedImage.MayLackInstaller);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "build" or "write");
        flow.SelectDrive("usb-1");
        flow.Continue();
        await flow.WriteAsync();
        Assert.True(flow.Screen == WriterScreen.Done, flow.Outcome?.Message);
        Assert.Equal(["check-image", "--image", OwnImage, "--signed-by", "me/my-os"], launcher.Runs.Single(run => run.Subcommand[0] == "check-image").Subcommand);
        Assert.Equal(["build", "--image", OwnImage + ":latest", "--signed-by", "me/my-os"], launcher.Runs.Single(run => run.Subcommand[0] == "build").Subcommand.Take(5));
    }

    [Fact]
    public async Task AnOwnImageOfAnotherSignerSelectsNothing()
    {
        var flow = Flow(OwnHelper(signedBy: "someone/else"));
        await flow.LoadAsync();
        var before = flow.SelectedImage;
        await flow.CheckOwnImageAsync(OwnImage, "me/my-os");
        Assert.NotEqual("", flow.OwnImageProblem);
        Assert.Same(before, flow.SelectedImage);
        flow.CloseOwnImage();
        Assert.Equal("", flow.OwnImageProblem);
    }

    [Fact]
    public async Task AnOwnImageThatMovedAfterItsCheckIsNotWritten()
    {
        var launcher = OwnHelper(builtDigest: "sha256:ef");
        var flow = Flow(launcher);
        await flow.LoadAsync();
        await flow.CheckOwnImageAsync(OwnImage, "me/my-os");
        flow.SelectDrive("usb-1");
        flow.Continue();
        await flow.WriteAsync();
        Assert.Equal("verify-mismatch", flow.Outcome?.ErrorKind);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "write");
    }

    [Theory]
    [InlineData("docker.io/me/my-os", "me/my-os", "")]
    [InlineData(OwnImage, "not a repository", "")]
    [InlineData(OwnImage, "me/my-os", "Turned off.")] // a limited choice
    public async Task AWrongFieldOrALimitedChoiceNeverReachesTheHelper(string image, string signer, string refusal)
    {
        var launcher = OwnHelper();
        var flow = Flow(launcher, refusal);
        await flow.LoadAsync();
        Assert.Equal(refusal.Length == 0, flow.OffersOwnImage);
        await flow.CheckOwnImageAsync(image, signer);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "check-image");
        Assert.DoesNotContain(flow.Images, candidate => candidate.Bootables is not null);
    }

    // The newest choice wins, and closing the fields stops their check.
    [Theory]
    [InlineData("close")]
    [InlineData("image")]
    [InlineData("listing")]
    public async Task ANewerChoiceDropsTheCheckOfAnOwnImage(string choice)
    {
        var started = new TaskCompletionSource();
        var flow = Flow(Helper(async run =>
        {
            if (run.Subcommand[0] != "check-image") return null;
            started.TrySetResult();
            Assert.True(await run.WaitForCancelFileAsync(TimeSpan.FromSeconds(10)));
            return 130;
        }));
        await flow.LoadAsync();
        var check = flow.CheckOwnImageAsync(OwnImage, "me/my-os");
        await started.Task;
        Assert.True(flow.CheckingOwnImage);
        if (choice == "close") flow.CloseOwnImage();
        else if (choice == "image") flow.SelectImage("yellowfin:gnome:linux/amd64");
        else flow.SelectListing("ublue-os/bluefin");
        Assert.False(flow.CheckingOwnImage);
        await check;
        Assert.Equal("", flow.OwnImageProblem);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    private const string ArmListings = """{"event":"listings","listings":[{"listing":"ublue-os/bazzite","name":"Bazzite","desktop":"kde","family":"ublue","architectures":["amd64","arm64"]},{"listing":"ublue-os/bazzite-nvidia","name":"Bazzite","variant":"NVIDIA","desktop":"kde","family":"ublue","architectures":["amd64"]},{"listing":"a/arm","name":"Arm","desktop":"gnome","family":"a","architectures":["arm64"]}]}""";

    private static FakeHelperLauncher ArmHelper() => Helper(run =>
    {
        if (run.Subcommand[0] != "listings") return Task.FromResult<int?>(null);
        run.Emit(ArmListings);
        return Task.FromResult<int?>(0);
    });

    // The stick is for a different computer, so this PC's own processor
    // neither hides a system nor picks its build (#946).
    [Theory]
    [InlineData("linux/amd64")]
    [InlineData("linux/arm64")]
    public async Task TheListAndItsDefaultDoNotDependOnThisPc(string computer)
    {
        var launcher = ArmHelper();
        var flow = Flow(launcher, platform: computer);
        await flow.LoadAsync();
        Assert.Contains("--all-platforms", launcher.Runs.Single(run => run.Subcommand[0] == "listings").Subcommand);
        Assert.Equal(["linux/amd64", "linux/amd64", "linux/arm64"], flow.Listings.Select(flow.PlatformOf));
    }

    [Theory]
    [InlineData("linux/amd64")]
    [InlineData("linux/arm64")]
    public async Task ThePickedComputerTypeIsCheckedAndBuilt(string platform)
    {
        var launcher = ArmHelper();
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.SelectListing("ublue-os/bazzite");
        flow.SelectPlatform(platform);
        await flow.OpenListingAsync();
        Assert.Equal(platform, flow.StickPlatform);
        Assert.Equal(platform == "linux/arm64", flow.SelectedImage!.Label.Contains(MediaWriterText.ArmComputer, StringComparison.Ordinal));
        flow.SelectDrive("usb-1");
        flow.Continue();
        await flow.WriteAsync();
        Assert.True(flow.Screen == WriterScreen.Done, flow.Outcome?.Message);
        foreach (string command in new[] { "check-image", "build" })
        {
            var arguments = launcher.Runs.Single(run => run.Subcommand[0] == command).Subcommand.ToList();
            Assert.Equal(platform, arguments[arguments.IndexOf("--platform") + 1]);
        }
    }

    [Fact]
    public async Task ThePickedComputerTypeStaysOnlyWhereItExists()
    {
        var flow = Flow(ArmHelper());
        await flow.LoadAsync();
        string Shown() => flow.PlatformOf(flow.PickedListing!);
        flow.SelectListing("ublue-os/bazzite");
        flow.SelectPlatform("linux/arm64");
        Assert.Equal("linux/arm64", Shown());
        flow.SelectListing("ublue-os/bazzite-nvidia");
        flow.SelectPlatform("linux/arm64"); // no such build
        Assert.Equal("linux/amd64", Shown());
        flow.SelectListing("ublue-os/bazzite");
        Assert.Equal("linux/amd64", Shown());
        flow.SelectPlatform("linux/arm64");
        flow.SelectListing(null);
        flow.SelectListing("ublue-os/bazzite");
        Assert.Equal("linux/amd64", Shown());
    }

    // A link names no kind of computer. On an ARM PC too it selects the Intel
    // or AMD build, says so, and opens the page where that can be changed.
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task ALinkOnAnArmPcOpensThePageAndNamesTheComputer(bool beforeLoad)
    {
        var refusals = ChoiceRefusals.For(OrganizationPolicy.None, Brand("tunaos"));
        var flow = Flow(ArmHelper(), refusals.Bootables, "linux/arm64", refusals.Systems);
        var link = LaunchLink.Parse("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite");
        if (beforeLoad) flow.OpenLink(link);
        await flow.LoadAsync();
        if (!beforeLoad) flow.OpenLink(link);
        await flow.LinkCheck;
        Assert.False(flow.LinkRefused, flow.LinkMessage);
        Assert.Equal("ublue-os/bazzite", flow.PickedListing?.Id);
        Assert.Contains(MediaWriterText.IntelOrAmdComputer, flow.SelectedImage!.Label, StringComparison.Ordinal);
    }

    [Fact]
    public async Task ALinkToAnArmOnlySystemChecksItsArmBuild()
    {
        var launcher = ArmHelper();
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?bootables=a%2Farm"));
        await flow.LinkCheck;
        Assert.Equal("linux/arm64", flow.StickPlatform);
        Assert.Contains("linux/arm64", launcher.Runs.Single(run => run.Subcommand[0] == "check-image").Subcommand);
    }

    [Theory]
    [InlineData("listing")]
    [InlineData("image")]
    [InlineData("link")]
    [InlineData("offer")]
    [InlineData("continue")]
    public async Task ANewerChoiceReplacesACheckStillRunning(string choice)
    {
        var started = new TaskCompletionSource();
        var flow = Flow(Helper(async run =>
        {
            if (run.Subcommand[0] != "check-image") return null;
            started.TrySetResult();
            Assert.True(await run.WaitForCancelFileAsync(TimeSpan.FromSeconds(10)));
            Check(run);
            return 130;
        }));
        await flow.LoadAsync();
        flow.SelectDrive("usb-1");
        flow.SelectListing("ublue-os/bazzite");
        var check = flow.OpenListingAsync();
        await started.Task.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.True(flow.CheckingListing);
        if (choice == "listing") flow.SelectListing("ublue-os/bluefin");
        else if (choice == "image") flow.SelectImage("yellowfin:gnome:linux/amd64");
        else if (choice == "link") flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64"));
        else if (choice == "offer") flow.Preselect("ghcr.io/tuna-os/yellowfin:gnome");
        else flow.Continue();
        await check.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.False(flow.CheckingListing);
        Assert.Equal("", flow.ListingProblem);
        Assert.DoesNotContain(flow.Images, image => image.Bootables is not null);
    }

    [Fact]
    public async Task ALimitedChoiceOfSystemsReadsNoList()
    {
        var launcher = Helper();
        var flow = Flow(launcher, "refused by policy");
        await flow.LoadAsync();
        Assert.Empty(flow.Listings);
        flow.SelectListing("ublue-os/bazzite");
        await flow.OpenListingAsync();
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "listings" or "check-image");
    }

    // The bundled Branding/brand.json of a build is the brand's own file.
    private static Branding Brand(string id)
    {
        var root = new DirectoryInfo(AppContext.BaseDirectory);
        while (root is not null && !Directory.Exists(Path.Combine(root.FullName, "app", "branding"))) root = root.Parent;
        Assert.NotNull(root);
        return JsonSerializer.Deserialize<Branding>(File.ReadAllText(Path.Combine(root.FullName, "app", "branding", id, "brand.json")))!;
    }

    // release.yml packages "tunaos", which hides the custom image field and
    // still offers every Bootables system.
    [Theory]
    [InlineData("tunaos", true)]
    [InlineData("wootc", true)]
    [InlineData("aurora", false)]
    [InlineData("bazzite", false)]
    [InlineData("bluefin", false)]
    public void OnlyABrandWithoutItsOwnCatalogOffersTheList(string brand, bool offered) =>
        Assert.Equal(offered, ChoiceRefusals.For(OrganizationPolicy.None, Brand(brand)).Bootables.Length == 0);

    [Theory]
    [InlineData("tunaos")]
    [InlineData("wootc")]
    [InlineData("bazzite")]
    public void AllowedImagesLeavesOutTheListAndTheOtherSystems(string brand)
    {
        var policy = OrganizationPolicy.None with { AllowedImages = ["ghcr.io/tuna-os/yellowfin:gnome"] };
        var refusals = ChoiceRefusals.For(policy, Brand(brand));
        Assert.Equal(PolicyText.BootablesRefused, refusals.Bootables);
        Assert.Equal(PolicyText.BootablesRefused, refusals.Systems);
    }

    // The released app hides the custom image field of a move, not of a stick.
    // A vendor's own build hides both.
    [Theory]
    [InlineData("tunaos", true)]
    [InlineData("wootc", true)]
    [InlineData("bluefin", false)]
    [InlineData("aurora", false)]
    [InlineData("bazzite", false)]
    public void OnlyAVendorsBuildHidesAnImageOfOnesOwn(string brand, bool offered)
    {
        var refusals = ChoiceRefusals.For(OrganizationPolicy.None, Brand(brand));
        Assert.Equal(offered, Flow(Helper(), refusals.Bootables, systemsRefusal: refusals.Systems).OffersOwnImage);
    }

    // The released app: the list, its check and a Bootables link work; the
    // other systems, which are not in the list, stay out.
    [Fact]
    public async Task TheReleasedBrandReadsTheListAndOpensItsLinks()
    {
        var launcher = Helper();
        var refusals = ChoiceRefusals.For(OrganizationPolicy.None, Brand("tunaos"));
        var flow = Flow(launcher, refusals.Bootables, systemsRefusal: refusals.Systems);
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite"));
        await flow.LoadAsync();
        Assert.False(flow.LinkRefused, flow.LinkMessage);
        Assert.NotEmpty(flow.Listings);
        Assert.Equal("bootables:ublue-os/bazzite", flow.SelectedImage!.TargetId);
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?system=vanilla-os"));
        Assert.True(flow.LinkRefused);
        Assert.Equal(refusals.Systems, flow.LinkMessage);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "systems" or "system");
    }

    [Theory]
    [InlineData(1)]
    [InlineData(0)]
    public async Task WithoutAListTheTunaOsImagesStayUsable(int code)
    {
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "listings") return Task.FromResult<int?>(null);
            if (code == 0) run.Emit("""{"event":"listings","listings":[]}""");
            return Task.FromResult<int?>(code);
        }));
        await flow.LoadAsync();
        Assert.Empty(flow.Listings);
        flow.SelectDrive("usb-1");
        Assert.True(flow.CanContinue);
        Assert.Equal("", flow.Problem);
    }

    private const string BazziteLink = "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite";
    private const string TargetLink = "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64";

    [Fact]
    public async Task ABootablesLinkOpensThePageOfItsSystem()
    {
        var launcher = Helper();
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        Assert.Null(flow.PickedListing);
        await flow.LinkCheck;
        Assert.Equal("ublue-os/bazzite", flow.PickedListing?.Id);
        Assert.Equal("bootables:ublue-os/bazzite", flow.SelectedImage!.TargetId);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "build" or "write");
    }

    // LoadAsync applies a waiting link before it reads the list, so either
    // the check or the list can answer first.
    [Theory]
    [InlineData("check")]
    [InlineData("list")]
    public async Task ALinkOpenedBeforeTheListOpensItsPage(string first)
    {
        var (flow, load, release) = await LinkedBeforeTheList(first);
        release.SetResult();
        await load;
        await flow.LinkCheck;
        Assert.Equal("ublue-os/bazzite", flow.PickedListing?.Id);
    }

    [Theory]
    [InlineData("image")]
    [InlineData("image and back")]
    [InlineData("link")]
    [InlineData("offer")]
    public async Task AChoiceMadeBeforeTheListArrivesOpensNoPage(string choice)
    {
        var (flow, load, release) = await LinkedBeforeTheList("check");
        if (choice.StartsWith("image", StringComparison.Ordinal)) flow.SelectImage("yellowfin:gnome:linux/amd64");
        if (choice == "image and back") flow.SelectImage("bootables:ublue-os/bazzite");
        if (choice == "link") flow.OpenLink(LaunchLink.Parse(TargetLink));
        if (choice == "offer") flow.Preselect("ghcr.io/tuna-os/yellowfin:gnome");
        release.SetResult();
        await load;
        Assert.Null(flow.PickedListing);
    }

    // Continue is a newer choice than a link's page that has not opened yet,
    // whether the page waits for the list or for the link's check.
    [Theory]
    [InlineData("check", false)]
    [InlineData("check", true)]
    [InlineData("list", false)]
    [InlineData("list", true)]
    public async Task APageStillToComeDoesNotOpenAfterContinue(string first, bool back)
    {
        var (flow, load, release) = await LinkedBeforeTheList(first);
        // The check has not answered yet when the list is read first.
        if (first == "list")
            while (flow.Drives.Count == 0) await Task.Delay(10);
        flow.SelectDrive("usb-1");
        flow.Continue();
        Assert.Equal(WriterScreen.Confirm, flow.Screen);
        if (back) flow.Back();
        release.SetResult();
        await load;
        await flow.LinkCheck;
        Assert.Null(flow.PickedListing);
        Assert.Equal("bootables:ublue-os/bazzite", flow.SelectedImage!.TargetId);
    }

    // A link that comes after Continue is the newer choice.
    [Fact]
    public async Task ALinkAfterContinueStillOpensItsPage()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.SelectDrive("usb-1");
        flow.Continue();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck;
        Assert.Equal(WriterScreen.Choose, flow.Screen);
        Assert.True(flow.PageShown);
    }

    // The writer's title is shared by all its screens, so a page hides it only
    // while the page itself is on screen.
    [Fact]
    public async Task ThePageIsShownOnlyOnTheChoiceStep()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.SelectDrive("usb-1");
        Assert.False(flow.PageShown);
        flow.SelectListing("ublue-os/bluefin");
        Assert.True(flow.PageShown);
        // The page has its own Back: the window's Back button goes.
        Assert.False(flow.OffersLeave);
        flow.SelectListing(null);
        Assert.True(flow.OffersLeave);
        flow.SelectListing("ublue-os/bluefin");
        flow.Continue();
        Assert.False(flow.PageShown);
    }

    // Holds back the answer that is not `first` until `release` is set.
    private async Task<(MediaWriterFlow, Task, TaskCompletionSource)> LinkedBeforeTheList(string first)
    {
        var release = new TaskCompletionSource();
        var listed = new TaskCompletionSource();
        var flow = Flow(Helper(async run =>
        {
            if (run.Subcommand[0] == (first == "check" ? "listings" : "check-image")) await release.Task;
            if (run.Subcommand[0] == "listings") listed.TrySetResult();
            return null;
        }));
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        var load = flow.LoadAsync();
        if (first == "check")
        {
            while (flow.LinkCheck.IsCompleted && flow.SelectedImage?.Bootables is null) await Task.Delay(10);
            await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));
        }
        else await listed.Task.WaitAsync(TimeSpan.FromSeconds(10));
        return (flow, load, release);
    }

    [Theory]
    [InlineData("failed")]
    [InlineData("superseded")]
    public async Task ACheckThatDoesNotSelectOpensNoPage(string how)
    {
        var started = new TaskCompletionSource();
        var flow = Flow(Helper(async run =>
        {
            if (run.Subcommand[0] != "check-image") return null;
            started.TrySetResult();
            if (how == "failed") return 1;
            Assert.True(await run.WaitForCancelFileAsync(TimeSpan.FromSeconds(10)));
            Check(run);
            return 130;
        }));
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        var check = flow.LinkCheck;
        await started.Task.WaitAsync(TimeSpan.FromSeconds(10));
        if (how == "superseded") flow.OpenLink(LaunchLink.Parse(TargetLink));
        await check.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.Null(flow.PickedListing);
    }

    [Theory]
    [InlineData("target")]
    [InlineData("system")]
    [InlineData("bootables")]
    [InlineData("offer")]
    [InlineData("image")]
    public async Task ANewerChoiceClosesThePageOfAnOlderLink(string choice)
    {
        int checks = 0;
        var flow = Flow(Helper(run => Task.FromResult<int?>(
            run.Subcommand[0] == "check-image" && ++checks > 1 ? 1 : null)));
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck;
        Assert.NotNull(flow.PickedListing);
        if (choice == "target") flow.OpenLink(LaunchLink.Parse(TargetLink));
        else if (choice == "system") flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?system=vanilla-os"));
        else if (choice == "bootables") flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?bootables=ublue-os%2Fbluefin"));
        else if (choice == "offer") flow.Preselect("ghcr.io/tuna-os/yellowfin:gnome");
        else flow.SelectImage("yellowfin:gnome:linux/amd64");
        await flow.LinkCheck;
        Assert.Null(flow.PickedListing);
    }

    [Fact]
    public async Task APageThePersonOpenedStaysThroughANewerChoice()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck;
        flow.SelectListing("ublue-os/bluefin");
        flow.OpenLink(LaunchLink.Parse(TargetLink));
        Assert.Equal("ublue-os/bluefin", flow.PickedListing?.Id);
    }

    // The page stands alone, so a pass closes it: the person lands on the
    // stick step with the system selected (#945).
    [Theory]
    [InlineData("pick")]
    [InlineData("link")]
    public async Task APassedCheckFromThePageClosesIt(string openedBy)
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        if (openedBy == "link")
        {
            flow.OpenLink(LaunchLink.Parse(BazziteLink));
            await flow.LinkCheck;
        }
        else flow.SelectListing("ublue-os/bazzite");
        Assert.NotNull(flow.PickedListing);
        await flow.OpenListingAsync();
        Assert.Null(flow.PickedListing);
        Assert.Equal("bootables:ublue-os/bazzite", flow.SelectedImage!.TargetId);
        Assert.Equal("", flow.ListingProblem);
    }

    [Fact]
    public async Task AFailedCheckKeepsThePageOpen()
    {
        var flow = Flow(Helper(run => Task.FromResult<int?>(run.Subcommand[0] == "check-image" ? 1 : null)));
        await flow.LoadAsync();
        flow.SelectListing("ublue-os/bazzite");
        await flow.OpenListingAsync();
        Assert.Equal("ublue-os/bazzite", flow.PickedListing?.Id);
        Assert.NotEqual("", flow.ListingProblem);
    }

    // "Write a USB installer" on the move asks for the stick step, so no page
    // may cover it.
    [Theory]
    [InlineData("ghcr.io/tuna-os/yellowfin:gnome")]
    [InlineData("ghcr.io/someone/unlisted:latest")]
    public async Task AStickOfferClosesAPageThePersonOpened(string image)
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.SelectListing("ublue-os/bluefin");
        flow.Preselect(image);
        Assert.Null(flow.PickedListing);
    }
}
