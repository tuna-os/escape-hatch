using System.Text.Json;
using System.Text.Json.Nodes;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// The "Write a USB Installer" mode end to end over the real helper client
// and a fake helper process: what is selected, what runs, and what the
// person is told.
public sealed class MediaWriterFlowTests : IDisposable
{
    private const string Digest = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    private const string Cell = "ghcr.io/tuna-os/bonito:gnome-installer";
    private readonly string cache = Path.Combine(Path.GetTempPath(), $"wootc-media-flow-{Guid.NewGuid():N}");

    internal const string Catalog = """{"event":"catalog","snapshotDigest":"sha256:aa","defaultTarget":"yellowfin:gnome:linux/amd64","desktops":[{"id":"gnome","label":"GNOME"}],"bases":[{"id":"yellowfin","label":"AlmaLinux Kitten 10"},{"id":"bonito","label":"Fedora"}],"targets":[{"id":"yellowfin:gnome:linux/amd64","base":"yellowfin","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/yellowfin:gnome","compressedSize":1},{"id":"bonito:gnome:linux/amd64","base":"bonito","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/bonito:gnome","compressedSize":1},{"id":"bonito:gnome:linux/amd64/nvidia","base":"bonito","desktop":"gnome","platform":"linux/amd64/nvidia","edition":"nvidia","hardware":"nvidia","image":"ghcr.io/tuna-os/bonito:gnome-nvidia","compressedSize":1},{"id":"yellowfin:gnome:linux/arm64","base":"yellowfin","desktop":"gnome","platform":"linux/arm64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/yellowfin:gnome","compressedSize":1}]}""";
    internal const string Stick = """{"event":"drives","drives":[{"id":"usb-SanDisk_Ultra_4C53","path":"\\\\.\\PhysicalDrive2","name":"SanDisk Ultra","sizeBytes":32000000000,"bus":"usb","removable":true,"mounted":["E:\\"],"systemDisk":false}]}""";

    public void Dispose()
    {
        if (Directory.Exists(cache)) Directory.Delete(cache, true);
    }

    // Answers each subcommand like the helper; write reports a verified stick.
    private static FakeHelperLauncher Helper(Func<FakeHelperRun, int?>? overrideRun = null, string drives = Stick) => new(run =>
    {
        if (overrideRun?.Invoke(run) is int code) return Task.FromResult(code);
        switch (run.Subcommand[0])
        {
            case "catalog": run.Emit(Catalog); break;
            case "drives": run.Emit(drives); break;
            case "medium": run.Emit($$"""{"event":"done","path":"staged.img","bytes":2000000000,"sha256":"ab","manifest":"{{Digest}}","verified":true}"""); break;
            case "build": run.Emit("""{"event":"done","path":"staged.iso","bytes":2000000000,"sha256":"ab"}"""); break;
            case "write":
                run.Emit("""{"event":"progress","phase":"verify","current":2,"total":2,"unit":"bytes","message":"Checking"}""");
                run.Emit("""{"event":"done","device":"usb-SanDisk_Ultra_4C53","bytes":2000000000,"verified":true}""");
                break;
            default: return Task.FromResult(2);
        }
        return Task.FromResult(0);
    });

    private MediaWriterFlow Flow(FakeHelperLauncher launcher, string bootablesRefusal = "") =>
        new(new MediaHelperClient("tunaos-media-helper.exe", launcher, Path.Combine(cache, "runs"), pollInterval: TimeSpan.FromMilliseconds(10)), cache, "linux/amd64", bootablesRefusal);

    // The move page's USB offer (#945): the writer selects that system when
    // it lists it, before or after its catalog is read.
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task TheStickOfferPreselectsAListedSystem(bool loaded)
    {
        var flow = Flow(Helper());
        if (loaded) await flow.LoadAsync();
        flow.Preselect("ghcr.io/tuna-os/bonito:gnome");
        await flow.LoadAsync();
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    // A person tells sticks apart by name, size and drive letter. Sticks
    // that match in all three are numbered.
    [Fact]
    public async Task SticksAreListedByNameSizeAndDriveLetter()
    {
        static object Drive(int n, string name, params string[] mounted) => new
        {
            id = $"usb-{n}", path = $@"\\.\PhysicalDrive{n}", name, sizeBytes = 32_000_000_000, bus = "usb", removable = true, mounted, systemDisk = false,
        };
        string drives = JsonSerializer.Serialize(new { @event = "drives", drives = new[] { Drive(1, "SanDisk Ultra", @"E:\", @"F:\"), Drive(2, "Kingston"), Drive(3, "Kingston") } });
        var flow = Flow(Helper(drives: drives));
        await flow.LoadAsync();
        Assert.Equal(["SanDisk Ultra — 32 GB (E:, F:)", "Kingston — 32 GB, number 1", "Kingston — 32 GB, number 2"], flow.Drives.Select(drive => drive.Label));
    }

    private const string Unlisted = "ghcr.io/example/unlisted:stable";

    private static void AssertNothingIsOffered(MediaWriterFlow flow)
    {
        Assert.Equal(WriterScreen.Choose, flow.Screen);
        Assert.Null(flow.SelectedImage);
        Assert.True(flow.LinkRefused);
        Assert.NotEqual("", flow.LinkMessage);
        Assert.False(flow.CanContinue);
    }

    // No other system may stay selected under an offer for this one.
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task TheStickOfferSelectsNothingForAnUnlistedSystem(bool loaded)
    {
        var flow = Flow(Helper());
        if (loaded) await flow.LoadAsync();
        flow.Preselect(Unlisted);
        await flow.LoadAsync();
        AssertNothingIsOffered(flow);
    }

    [Fact]
    public async Task TheStickOfferForAnUnlistedSystemLeavesTheEraseConfirmation()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        Assert.Equal(WriterScreen.Confirm, flow.Screen);
        flow.Preselect(Unlisted);
        AssertNothingIsOffered(flow);
    }

    [Fact]
    public async Task TheStickOfferDropsTheCellOfAnEarlierLink()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse($"tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell={Uri.EscapeDataString(Cell)}&digest={Digest}"));
        Assert.Equal(Cell, flow.SourceCell);
        flow.Preselect("ghcr.io/tuna-os/bonito:gnome");
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.Equal("", flow.SourceCell);
    }

    [Fact]
    public async Task ALinkNewerThanAPendingStickOfferWins()
    {
        var flow = Flow(Helper());
        flow.Preselect("ghcr.io/tuna-os/yellowfin:gnome");
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"));
        await flow.LoadAsync();
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    // What was said about an earlier choice goes once the person picks a system.
    [Theory]
    [InlineData(Unlisted)]
    [InlineData(null)]
    public async Task ChoosingASystemClearsWhatWasSaidAboutTheLastOne(string? offered)
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        if (offered is null) flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64"));
        else flow.Preselect(offered);
        Assert.NotEqual("", flow.LinkMessage);
        flow.SelectImage("bonito:gnome:linux/amd64");

        Assert.Equal("", flow.LinkMessage);
        Assert.False(flow.LinkRefused);
    }

    // A write that ended, then another choice: the sticks are read again, as
    // after Back, whether the choice is a stick offer or a link.
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AChoiceAfterAWriteReadsTheSticksAgain(bool offer)
    {
        string drives = Stick;
        var launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "drives") return null;
            run.Emit(drives);
            return 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        await ChooseStickAndWrite(flow);
        Assert.Equal(WriterScreen.Done, flow.Screen);
        drives = """{"event":"drives","drives":[]}""";
        if (offer) flow.Preselect("ghcr.io/tuna-os/bonito:gnome");
        else flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"));

        Assert.Equal(WriterScreen.Choose, flow.Screen);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        while (flow.ReadingDrives) await Task.Delay(10, timeout.Token);
        Assert.Equal(2, launcher.Runs.Count(run => run.Subcommand[0] == "drives"));
        Assert.Null(flow.SelectedDrive);
        Assert.False(flow.CanContinue);
    }

    [Fact]
    public async Task AStickOfferNewerThanAPendingLinkDropsTheLink()
    {
        var launcher = BootablesHelper();
        var flow = Flow(launcher);
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        flow.Preselect("ghcr.io/tuna-os/bonito:gnome");
        Assert.Equal("", flow.LinkMessage);
        await flow.LoadAsync();

        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "check-image");
    }

    private const string Listing = "ublue-os/bazzite";
    private const string BazziteLink = "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite";
    private const string Listed = $$"""{"event":"bootables","listing":"ublue-os/bazzite","name":"Bazzite","variant":"GNOME","displayName":"Bazzite GNOME","image":"ghcr.io/ublue-os/bazzite:stable","digest":"{{Digest}}"}""";
    private static string Signed(string signedBy = "ublue-os/bazzite", string image = "ghcr.io/ublue-os/bazzite:stable") =>
        $$"""{"event":"signature","image":"{{image}}","signedBy":"{{signedBy}}","signedByUrl":"https://github.com/{{signedBy}}","branch":"main","method":"keyless","signedDigest":"{{Digest}}","platformDigest":"{{Digest}}"}""";

    // The helper's answer to check-image --bootables and build --bootables:
    // the listing, then who signed its image.
    private static FakeHelperLauncher BootablesHelper(string checkSigner = "ublue-os/bazzite", string buildSigner = "ublue-os/bazzite") => Helper(run =>
    {
        if (run.Subcommand is ["check-image", "--bootables", Listing])
        {
            run.Emit(Listed);
            run.Emit(Signed(checkSigner));
            return 0;
        }
        if (run.Subcommand is ["build", "--bootables", Listing, ..])
        {
            run.Emit(Listed);
            run.Emit(Signed(buildSigner));
            run.Emit("""{"event":"done","path":"staged.iso","bytes":2000000000,"sha256":"ab"}""");
            return 0;
        }
        return null;
    });

    private static async Task ChooseStickAndWrite(MediaWriterFlow flow)
    {
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        Assert.Equal(WriterScreen.Confirm, flow.Screen);
        await flow.WriteAsync();
    }

    [Fact]
    public async Task ALinkThatArrivesBeforeTheCatalogOpensItsCellAndWritesItElevated()
    {
        var launcher = Helper();
        var flow = Flow(launcher);
        flow.OpenLink(LaunchLink.Parse($"tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell={Uri.EscapeDataString(Cell)}&digest={Digest}"));
        Assert.False(flow.LinkRefused);
        await flow.LoadAsync();

        Assert.True(flow.Screen == WriterScreen.Choose, flow.Problem);
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.Equal(Cell, flow.SourceCell);
        Assert.Null(flow.SelectedDrive);
        Assert.False(flow.CanContinue);
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Done, flow.Screen);
        Assert.True(flow.Written!.Verified);
        var staged = Path.Combine(cache, "staged.img");
        var medium = launcher.Runs.Single(run => run.Subcommand[0] == "medium");
        Assert.Equal(["medium", "--cell", Cell, "--out", staged], medium.Subcommand);
        Assert.False(medium.Launch.Elevated);
        var write = launcher.Runs.Single(run => run.Subcommand[0] == "write");
        Assert.Equal(["write", "--iso", staged, "--device", "usb-SanDisk_Ultra_4C53"], write.Subcommand);
        Assert.True(write.Launch.Elevated);
        // The drive list never offers the disk that holds the staged image.
        Assert.Equal(["drives", "--exclude", cache], launcher.Runs.First(run => run.Subcommand[0] == "drives").Subcommand);
    }

    [Fact]
    public async Task AStagedImageWhoseManifestDiffersFromTheLinkIsNeverWritten()
    {
        var launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "medium") return null;
            run.Emit("""{"event":"done","path":"staged.img","bytes":1,"sha256":"ab","manifest":"sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff","verified":true}""");
            return 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse($"tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell={Uri.EscapeDataString(Cell)}&digest={Digest}"));
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Failed, flow.Screen);
        Assert.Equal("verify-mismatch", flow.Outcome!.ErrorKind);
        Assert.Contains(Digest, flow.Outcome.Message);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "write");
    }

    // The package ships no write-medium engine until tacklebox#512 merges.
    // A cell link then fails with the helper's own words, and nothing is
    // built or written in its place.
    [Fact]
    public async Task ACellLinkWithoutTheFetcherShowsTheHelpersErrorAndWritesNothing()
    {
        const string missing = "The installer-image fetcher that comes with this app is missing. Please reinstall Escape Hatch.";
        var launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "medium") return null;
            run.Emit($$"""{"event":"error","kind":"engine","message":"{{missing}}"}""");
            return 1;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse($"tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell={Uri.EscapeDataString(Cell)}"));
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Failed, flow.Screen);
        Assert.Equal(missing, flow.Outcome!.Message);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "build" or "write");
    }

    [Fact]
    public async Task ACellOutsideTheCatalogImagesNamespaceIsRefusedAndNothingIsSelected()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        var before = flow.SelectedImage;
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell=evil.example%2Fx%2Fy%3A1"));

        Assert.True(flow.LinkRefused);
        Assert.Equal(before, flow.SelectedImage);
        Assert.Equal("", flow.SourceCell);
    }

    [Fact]
    public async Task WithoutACellTheChosenTargetIsBuilt()
    {
        var launcher = Helper();
        var flow = Flow(launcher);
        await flow.LoadAsync();

        // Only standard, generic images for this PC are listed; the default is selected.
        Assert.Equal(["yellowfin:gnome:linux/amd64", "bonito:gnome:linux/amd64"], flow.Images.Select(image => image.TargetId));
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.Equal("TunaOS GNOME · based on AlmaLinux Kitten 10", flow.SelectedImage.Label);
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Done, flow.Screen);
        Assert.Equal(["build", "--target", "yellowfin:gnome:linux/amd64", "--out", Path.Combine(cache, "staged.iso")], launcher.Runs.Single(run => run.Subcommand[0] == "build").Subcommand);
    }

    [Fact]
    public async Task ALinkToATargetTheCatalogDoesNotOfferIsRefusedAndSelectsNothing()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.SelectImage("bonito:gnome:linux/amd64");
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=marlin%3Agnome%3Alinux%2Famd64"));

        Assert.True(flow.LinkRefused);
        Assert.Contains("does not offer marlin:gnome:linux/amd64", flow.LinkMessage);
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    [Fact]
    public async Task AnyCatalogTargetCanBeLinkedEvenOneTheListDoesNotShow()
    {
        var flow = Flow(Helper());
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.FromArguments(["--target", "bonito:gnome:linux/amd64/nvidia"])!);

        Assert.False(flow.LinkRefused);
        Assert.Equal("bonito:gnome:linux/amd64/nvidia", flow.SelectedImage!.TargetId);
        Assert.Contains(flow.Images, image => image.TargetId == "bonito:gnome:linux/amd64/nvidia");
    }

    private const string FailedNote = "It failed its installation test on 21 December 2026.";
    private const string NvidiaNote = "No test has installed this system with the NVIDIA driver.";
    // The same catalog with test results: Kitten passed, the NVIDIA and the
    // ARM image have no test, bonito:gnome failed.
    private static readonly string TestedCatalog = WithTestResults();

    private static string WithTestResults()
    {
        var catalog = JsonNode.Parse(Catalog)!.AsObject();
        var targets = catalog["targets"]!.AsArray();
        JsonNode Target(string id) => targets.Single(target => (string?)target!["id"] == id)!;
        Target("yellowfin:gnome:linux/amd64")["tested"] = "passed";
        Target("bonito:gnome:linux/amd64/nvidia")["tested"] = "untested";
        Target("bonito:gnome:linux/amd64/nvidia")["testNote"] = NvidiaNote;
        Target("bonito:gnome:linux/amd64/nvidia")["variant"] = "NVIDIA";
        // A result that this app does not know is not a pass.
        Target("yellowfin:gnome:linux/arm64")["tested"] = "a new word";
        targets.Remove(Target("bonito:gnome:linux/amd64"));
        catalog["withheld"] = new JsonArray(new JsonObject { ["id"] = "bonito:gnome:linux/amd64", ["note"] = FailedNote });
        catalog["generatedAt"] = "2026-12-22T06:00:00Z";
        return catalog.ToJsonString();
    }

    private MediaWriterFlow TestedFlow(out FakeHelperLauncher launcher)
    {
        launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "catalog") return null;
            run.Emit(TestedCatalog);
            return 0;
        });
        return Flow(launcher);
    }

    [Fact]
    public async Task UntestedImagesAreListedWithALabelAndATestedOneIsChosen()
    {
        const string kitten = "yellowfin:gnome:linux/amd64", nvidia = "bonito:gnome:linux/amd64/nvidia";
        var flow = TestedFlow(out var launcher);
        await flow.LoadAsync();
        Assert.NotEqual("", flow.TestedOn);
        Assert.Equal(kitten, flow.SelectedImage!.TargetId);
        Assert.False(flow.SelectedUntested);
        Assert.DoesNotContain(MediaWriterText.NotTested, flow.SelectedImage.Label);

        flow.OpenLink(LaunchLink.FromArguments(["--target", nvidia])!);
        Assert.False(flow.LinkRefused);
        Assert.True(flow.SelectedUntested);
        Assert.Equal(NvidiaNote, flow.SelectedImage!.Target.TestNote);
        Assert.Contains("nvidia", flow.SelectedImage.Label);
        Assert.Contains(MediaWriterText.NotTested, flow.SelectedImage.Label);
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        Assert.StartsWith(MediaWriterText.UntestedWarning, MediaWriterText.EraseWarning(flow.SelectedImage, flow.SelectedDrive!, flow.SelectedUntested));
        await ChooseStickAndWrite(flow);
        Assert.Equal(["build", "--target", nvidia], launcher.Runs.Single(run => run.Subcommand[0] == "build").Subcommand.Take(3));
    }

    [Fact]
    public async Task ALinkToAFailedImageIsRefusedWithTheReason()
    {
        var flow = TestedFlow(out _);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse($"tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell={Uri.EscapeDataString(Cell)}&digest={Digest}"));
        Assert.True(flow.LinkRefused);
        Assert.Contains(FailedNote, flow.LinkMessage);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    [Fact]
    public async Task ALinkWhileAWriteRunsIsRefused()
    {
        var writing = new TaskCompletionSource();
        var release = new TaskCompletionSource();
        var launcher = new FakeHelperLauncher(async run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(Catalog); return 0;
                case "drives": run.Emit(Stick); return 0;
                case "build": run.Emit("""{"event":"done","path":"staged.iso","bytes":1,"sha256":"ab"}"""); return 0;
                case "systems" or "listings": return 2;
            }
            writing.TrySetResult();
            await release.Task;
            run.Emit("""{"event":"done","device":"usb-SanDisk_Ultra_4C53","bytes":1,"verified":true}""");
            return 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        var write = flow.WriteAsync();
        await writing.Task.WaitAsync(TimeSpan.FromSeconds(10));
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"));

        Assert.True(flow.LinkRefused);
        Assert.Equal(WriterScreen.Working, flow.Screen);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        release.SetResult();
        await write;
        Assert.Equal(WriterScreen.Done, flow.Screen);
    }

    // The person must not take the stick being written for the one they chose.
    [Fact]
    public async Task AStickOfferWhileAWriteRunsSaysItWasNotTaken()
    {
        var release = new TaskCompletionSource();
        var writing = new TaskCompletionSource();
        var launcher = new FakeHelperLauncher(async run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(Catalog); return 0;
                case "drives": run.Emit(Stick); return 0;
                case "build": run.Emit("""{"event":"done","path":"staged.iso","bytes":1,"sha256":"ab"}"""); return 0;
                case "systems" or "listings": return 2;
            }
            writing.TrySetResult();
            await release.Task;
            run.Emit("""{"event":"done","device":"usb-SanDisk_Ultra_4C53","bytes":1,"verified":true}""");
            return 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        var write = flow.WriteAsync();
        await writing.Task.WaitAsync(TimeSpan.FromSeconds(10));
        flow.Preselect("ghcr.io/tuna-os/bonito:gnome");

        Assert.True(flow.LinkRefused);
        Assert.NotEqual("", flow.LinkMessage);
        Assert.Equal(WriterScreen.Working, flow.Screen);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        release.SetResult();
        await write;
        Assert.Equal(WriterScreen.Done, flow.Screen);
    }

    [Fact]
    public async Task AStickThatIsGoneAfterARefreshIsNoLongerSelected()
    {
        string drives = Stick;
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "drives") return null;
            run.Emit(drives);
            return 0;
        }));
        await flow.LoadAsync();
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        Assert.True(flow.CanContinue);
        drives = """{"event":"drives","drives":[]}""";
        await flow.RefreshDrivesAsync();

        Assert.Null(flow.SelectedDrive);
        Assert.False(flow.CanContinue);
    }

    [Fact]
    public async Task AWriteTheHelperDidNotVerifyIsNotDone()
    {
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "write") return null;
            run.Emit("""{"event":"done","device":"usb-SanDisk_Ultra_4C53","bytes":1,"verified":false}""");
            return 0;
        }));
        await flow.LoadAsync();
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Failed, flow.Screen);
        Assert.Equal("verify-mismatch", flow.Outcome!.ErrorKind);
    }

    [Fact]
    public async Task ADeviceChangedRefusalReachesTheFailureScreen()
    {
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "write") return null;
            run.Emit("""{"event":"error","kind":"device-changed","message":"The USB stick changed since it was chosen."}""");
            return 1;
        }));
        await flow.LoadAsync();
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Failed, flow.Screen);
        Assert.Equal("The USB stick changed", MediaWriterText.FailureTitle(flow.Outcome!));
        Assert.Equal("The USB stick changed since it was chosen.", flow.Outcome!.Message);
    }

    [Fact]
    public async Task CancellingDuringTheDownloadEndsCancelledWithoutAWrite()
    {
        var launcher = new FakeHelperLauncher(async run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(Catalog); return 0;
                case "drives": run.Emit(Stick); return 0;
            }
            run.Emit("""{"event":"progress","phase":"download","current":1,"total":10,"unit":"bytes","message":"Downloading"}""");
            return await run.WaitForCancelFileAsync(TimeSpan.FromSeconds(5)) ? 130 : 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.Changed += () => { if (flow.ProgressFraction == 0.1) flow.Cancel(); };
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Cancelled, flow.Screen);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "write");
    }

    // The helper adds no live overlay, so no installer, to an image that is not
    // in the catalog (helper/PROTOCOL.md, `build`).
    [Fact]
    public async Task OnlyABootablesImageMayHaveNoInstaller()
    {
        var flow = Flow(BootablesHelper());
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LoadAsync();
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));

        Assert.True(flow.SelectedImage!.MayLackInstaller);
        Assert.All(flow.Images.Where(image => image.Bootables is null), image => Assert.False(image.MayLackInstaller));
        var system = new HelperSystem("vanilla-os", "Vanilla OS", "", "github.com/Vanilla-OS", "vanilla.iso", 1);
        Assert.False((flow.SelectedImage with { Bootables = null, System = system }).MayLackInstaller);
    }

    // The listing as the helper reports it: with `installer` true or false, or
    // without the field.
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    [InlineData(null)]
    public async Task AListingIsAnInstallerOnlyWhenTheHelperSaysSo(bool? installer)
    {
        string listedLine = installer is { } value ? Listed[..^1] + $",\"installer\":{(value ? "true" : "false")}}}" : Listed;
        var launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "check-image") return null;
            run.Emit(listedLine);
            run.Emit(Signed());
            return 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));

        var image = flow.SelectedImage!;
        bool mayLack = installer != true;
        Assert.Equal(mayLack, image.MayLackInstaller);
        var drive = new WriterDrive("usb", "Stick", new HelperDrive("usb", "", "Stick", 1, "usb", true, [], false));
        string signer = MediaWriterText.BootablesSigner(image.Bootables!);
        foreach (string text in new[] { MediaWriterText.SourceAbout(image.Bootables!), MediaWriterText.EraseWarning(image, drive) })
        {
            Assert.Contains(signer, text);
            Assert.Equal(mayLack, text.Contains(MediaWriterText.TryOnly, StringComparison.Ordinal));
        }
        Assert.Equal(mayLack, MediaWriterText.DoneBody(image, new HelperDone(null, null, 1, null, null, true)).Contains(MediaWriterText.TryOnly, StringComparison.Ordinal));
    }

    [Fact]
    public async Task ABootablesLinkIsCheckedThenSelectedButNeverWrittenByItself()
    {
        var launcher = BootablesHelper();
        var flow = Flow(launcher);
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        Assert.False(flow.LinkRefused);
        await flow.LoadAsync();
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));

        Assert.False(flow.LinkRefused, flow.LinkMessage);
        Assert.False(flow.CheckingLink);
        Assert.Equal(WriterScreen.Choose, flow.Screen);
        var listed = flow.SelectedImage!.Bootables!;
        Assert.Equal(new WriterBootables(Listing, "ghcr.io/ublue-os/bazzite:stable", Digest, "ublue-os/bazzite"), listed);
        Assert.Equal("Bazzite GNOME", flow.SelectedImage.Label);
        Assert.Contains("ublue-os/bazzite", flow.LinkMessage);
        var check = launcher.Runs.Single(run => run.Subcommand[0] == "check-image");
        Assert.Equal(["check-image", "--bootables", Listing], check.Subcommand);
        Assert.False(check.Launch.Elevated);
        // Opening the link chose no stick and started nothing.
        Assert.Null(flow.SelectedDrive);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "build" or "medium" or "write");

        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        Assert.Contains("ublue-os/bazzite", MediaWriterText.EraseWarning(flow.SelectedImage, flow.SelectedDrive!));
        await flow.WriteAsync();

        Assert.True(flow.Screen == WriterScreen.Done, flow.Outcome?.Message);
        var staged = Path.Combine(cache, "staged.iso");
        // The helper reads the signed catalog again and checks the image again.
        Assert.Equal(["build", "--bootables", Listing, "--out", staged], launcher.Runs.Single(run => run.Subcommand[0] == "build").Subcommand);
        Assert.True(launcher.Runs.Single(run => run.Subcommand[0] == "write").Launch.Elevated);
    }

    [Fact]
    public async Task ABootablesListingTheHelperRefusesSelectsNothing()
    {
        var launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "check-image") return null;
            run.Emit("""{"event":"error","kind":"usage","reason":"hidden","listing":"ublue-os/bazzite","message":"Bootables hides ublue-os/bazzite."}""");
            return 2;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));

        Assert.True(flow.LinkRefused);
        Assert.Equal("Bootables hides ublue-os/bazzite.", flow.LinkMessage);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.DoesNotContain(flow.Images, image => image.Bootables is not null);
    }

    [Theory]
    [InlineData("other/signer", "ghcr.io/ublue-os/bazzite:stable", "", true)]
    [InlineData("ublue-os/bazzite", "ghcr.io/ublue-os/aurora:stable", "", false)]
    [InlineData("", "ghcr.io/ublue-os/bazzite:stable", "", false)]
    [InlineData("ublue-os/bazzite", "ghcr.io/ublue-os/bazzite:stable", "ublue-os/aurora", false)]
    public async Task ACheckIsTakenOnlyWhenItsEventsAgree(string signedBy, string image, string listing, bool accepted)
    {
        var launcher = Helper(run =>
        {
            if (run.Subcommand[0] != "check-image") return null;
            run.Emit(listing.Length == 0 ? Listed : Listed.Replace(Listing, listing, StringComparison.Ordinal));
            run.Emit(Signed(signedBy, image));
            return 0;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));

        // A signer other than the catalog's would have failed in the helper;
        // the app shows whichever signer the helper checked.
        Assert.Equal(!accepted, flow.LinkRefused);
        if (accepted) Assert.Equal(signedBy, flow.SelectedImage!.Bootables!.SignedBy);
        else Assert.Null(flow.SelectedImage!.Bootables);
    }

    [Fact]
    public async Task AnImageSignedByAnotherRepositoryAtBuildTimeIsNeverWritten()
    {
        var launcher = BootablesHelper(buildSigner: "someone/else");
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));
        await ChooseStickAndWrite(flow);

        Assert.Equal(WriterScreen.Failed, flow.Screen);
        Assert.Equal("verify-mismatch", flow.Outcome!.ErrorKind);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "write");
    }

    [Fact]
    public async Task ALimitedChoiceOfSystemsRefusesBootablesLinks()
    {
        var launcher = BootablesHelper();
        var flow = Flow(launcher, "refused by policy");
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await flow.LinkCheck;

        Assert.True(flow.LinkRefused);
        Assert.Equal("refused by policy", flow.LinkMessage);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "check-image");
        // Catalog targets still open.
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"));
        Assert.False(flow.LinkRefused);
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    [Fact]
    public async Task ANewerLinkReplacesABootablesCheckThatIsStillRunning()
    {
        var started = new TaskCompletionSource<FakeHelperRun>();
        var launcher = new FakeHelperLauncher(async run =>
        {
            switch (run.Subcommand[0])
            {
                case "catalog": run.Emit(Catalog); return 0;
                case "drives": run.Emit(Stick); return 0;
                case "check-image":
                    started.TrySetResult(run);
                    Assert.True(await run.WaitForCancelFileAsync(TimeSpan.FromSeconds(10)));
                    run.Emit(Listed);
                    run.Emit(Signed());
                    return 130;
            }
            return 2;
        });
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(BazziteLink));
        await started.Task.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.True(flow.CheckingLink);
        var check = flow.LinkCheck;
        flow.OpenLink(LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"));
        await check.WaitAsync(TimeSpan.FromSeconds(10));

        Assert.False(flow.CheckingLink);
        Assert.False(flow.LinkRefused);
        Assert.Equal("bonito:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.DoesNotContain(flow.Images, image => image.Bootables is not null);
    }

    private const string Vanilla = """{"id":"vanilla-os","name":"Vanilla OS","note":"Turn off Secure Boot first.","from":"github.com/Vanilla-OS/live-iso","file":"Vanilla-OS.iso","bytes":BYTES}""";
    private const string VanillaLink = "tunaos-media-writer://build?system=vanilla-os";

    // The helper's answers to systems, system --id and system --id --out.
    private static FakeHelperLauncher SystemHelper(long bytes = 1_756_446_720, string done = "\"verified\":true") => Helper(run =>
    {
        string system = Vanilla.Replace("BYTES", bytes.ToString(System.Globalization.CultureInfo.InvariantCulture), StringComparison.Ordinal);
        switch (run.Subcommand)
        {
            case ["systems"]:
                run.Emit($$"""{"event":"systems","systems":[{{system}},{"name":"no id"}]}""");
                return 0;
            case ["system", "--id", "vanilla-os", ..]:
                run.Emit("""{"event":"system",""" + system[1..]);
                if (run.Subcommand.Contains("--out")) run.Emit($$"""{"event":"done","path":"staged.iso","bytes":1756446720,"sha256":"ab",{{done}} }""");
                return 0;
            default: return null;
        }
    });

    [Fact]
    public async Task ASystemLinkIsSelectedThenItsOwnInstallerIsWritten()
    {
        var launcher = SystemHelper();
        var flow = Flow(launcher);
        flow.OpenLink(LaunchLink.Parse(VanillaLink));
        await flow.LoadAsync();
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));

        Assert.False(flow.LinkRefused, flow.LinkMessage);
        var system = flow.SelectedImage!.System!;
        Assert.Equal("vanilla-os", system.Id);
        // The link and the list name the same system once.
        Assert.Single(flow.Images, image => image.System is not null);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "build" or "medium" or "write" || run.Subcommand.Contains("--out"));
        Assert.Contains(system.From, MediaWriterText.SystemAbout(system));
        Assert.Contains(system.Note, MediaWriterText.SystemAbout(system));

        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        flow.Continue();
        Assert.Contains(system.From, MediaWriterText.EraseWarning(flow.SelectedImage, flow.SelectedDrive!));
        await flow.WriteAsync();

        Assert.True(flow.Screen == WriterScreen.Done, flow.Outcome?.Message);
        var staged = Path.Combine(cache, "staged.iso");
        var fetch = launcher.Runs.Single(run => run.Subcommand.Contains("--out"));
        Assert.Equal(["system", "--id", "vanilla-os", "--out", staged], fetch.Subcommand);
        Assert.False(fetch.Launch.Elevated);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "build");
        Assert.True(launcher.Runs.Single(run => run.Subcommand[0] == "write").Launch.Elevated);
    }

    [Fact]
    public async Task OtherSystemsFollowTheTunaOsImagesAndTheDefaultStays()
    {
        var flow = Flow(SystemHelper());
        await flow.LoadAsync();
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
        Assert.Equal("system:vanilla-os", flow.Images[^1].TargetId);
        flow.SelectImage("system:vanilla-os");
        await ChooseStickAndWrite(flow);
        Assert.Equal(WriterScreen.Done, flow.Screen);
    }

    [Theory]
    [InlineData("\"verified\":false")]
    [InlineData("\"x\":1")]
    public async Task ASystemInstallerThatWasNotCheckedIsNeverWritten(string done)
    {
        var launcher = SystemHelper(done: done);
        var flow = Flow(launcher);
        await flow.LoadAsync();
        flow.SelectImage("system:vanilla-os");
        await ChooseStickAndWrite(flow);
        Assert.Equal("verify-mismatch", flow.Outcome!.ErrorKind);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] == "write");
    }

    [Fact]
    public async Task AStickTooSmallForTheSystemCannotBeWritten()
    {
        var flow = Flow(SystemHelper(bytes: 32_000_000_001));
        await flow.LoadAsync();
        flow.SelectDrive("usb-SanDisk_Ultra_4C53");
        Assert.True(flow.CanContinue);
        flow.SelectImage("system:vanilla-os");
        Assert.True(flow.DriveTooSmall);
        Assert.False(flow.CanContinue);
        flow.SelectImage("yellowfin:gnome:linux/amd64");
        Assert.True(flow.CanContinue);
    }

    [Fact]
    public async Task ASystemTheHelperRefusesSelectsNothing()
    {
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "system") return null;
            run.Emit("""{"event":"error","kind":"usage","reason":"unknown","listing":"vanilla-os","message":"No such system."}""");
            return 2;
        }));
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(VanillaLink));
        await flow.LinkCheck.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.True(flow.LinkRefused);
        Assert.Equal("No such system.", flow.LinkMessage);
        Assert.Equal("yellowfin:gnome:linux/amd64", flow.SelectedImage!.TargetId);
    }

    [Fact]
    public async Task ALimitedChoiceOfSystemsOffersNoOtherSystem()
    {
        var launcher = SystemHelper();
        var flow = Flow(launcher, "refused by policy");
        await flow.LoadAsync();
        flow.OpenLink(LaunchLink.Parse(VanillaLink));
        await flow.LinkCheck;
        Assert.True(flow.LinkRefused);
        Assert.DoesNotContain(flow.Images, image => image.System is not null);
        Assert.DoesNotContain(launcher.Runs, run => run.Subcommand[0] is "system" or "systems");
    }

    [Fact]
    public async Task AFailedCatalogReadCanBeRetried()
    {
        bool offline = true;
        var flow = Flow(Helper(run =>
        {
            if (run.Subcommand[0] != "catalog" || !offline) return null;
            run.Emit("""{"event":"error","kind":"network","message":"Could not load the list of images."}""");
            return 1;
        }));
        await flow.LoadAsync();
        Assert.Equal(WriterScreen.CatalogFailed, flow.Screen);
        Assert.Contains("Could not load the list of images.", flow.Problem);
        offline = false;
        await flow.LoadAsync();
        Assert.Equal(WriterScreen.Choose, flow.Screen);
    }
}
