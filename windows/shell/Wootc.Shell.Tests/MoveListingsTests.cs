using System.Text.Json;
using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;
using Wootc.Shell.Gallery;
using Xunit;

namespace Wootc.Shell.Tests;

// The Move list takes the Bootables name, look and Preview mark from the
// helper's `moves` command (helper/PROTOCOL.md). Display only.
public sealed class MoveListingsTests
{
    private const string Ref = "ghcr.io/ublue-os/bluefin:stable";
    private const string Logo = "https://raw.githubusercontent.com/example/logos/0123456789abcdef/logo.svg";
    private const string DarkLogo = "https://raw.githubusercontent.com/example/logos/0123456789abcdef/dark.png";

    private static ConfigurationImage Image(string id = "bluefin", string name = "Bluefin Classic", string imageRef = Ref, string listing = "ublue-os/bluefin") =>
        new(id, name, imageRef, "green", true, "", false, "", false, "GNOME", "Fedora",
            Logo: "https://raw.githubusercontent.com/example/bundled/1/logo.png", LogoDark: "https://raw.githubusercontent.com/example/bundled/1/dark.png",
            Color: "#111111", Listing: listing);

    private static HelperListed Listed(string name = "Bluefin", string logo = Logo, string dark = DarkLogo, string color = "#3550ec", bool preview = true) =>
        new(name, logo, dark, color, preview);

    private static HelperMove Move(HelperListed? listed, string id = "bluefin", string listing = "ublue-os/bluefin", string imageRef = Ref) =>
        new(id, listing, imageRef, listed);

    private static ConfigurationImage Overlaid(ConfigurationImage image, params HelperMove[] moves) =>
        Assert.Single(MoveListings.Overlay([image], moves));

    [Fact]
    public void TheParserReadsTheMovesEvent()
    {
        var parsed = Assert.IsType<HelperMoves>(HelperEventParser.Parse($$$"""
            {"event":"moves","moves":[
             {"id":"bluefin","listing":"ublue-os/bluefin","platforms":{"windows-x86_64":{"imageRef":"{{{Ref}}}","status":"green"}},
              "listed":{"displayName":"Bluefin","logo":"{{{Logo}}}","logoDark":"","color":"#3550ec","signer":"x/y","architectures":["amd64"],"preview":true}},
             {"id":"other","listing":"","platforms":{},"listed":null},
             {"listing":"no/id"}, 7]}
            """.ReplaceLineEndings(" ")));
        Assert.Equal(new[] { Move(new("Bluefin", Logo, "", "#3550ec", true)), new HelperMove("other", "", "", null) }, parsed.Moves);
    }

    [Theory]
    [InlineData("""{"event":"moves"}""")]
    [InlineData("""{"event":"moves","moves":{}}""")]
    [InlineData("""{"event":"moves","moves":[""")]
    public void AMalformedMovesEventIsNoEvent(string line) => Assert.Null(HelperEventParser.Parse(line));

    private sealed class MovesHelper(Func<Task<HelperOutcome>> answer) : IMediaHelper
    {
        public List<(string[] Arguments, bool Elevated)> Runs { get; } = [];
        public Task<HelperOutcome> RunAsync(IReadOnlyList<string> arguments, bool elevated, Action<HelperEvent> onEvent, CancellationToken cancellationToken)
        {
            Runs.Add((arguments.ToArray(), elevated));
            return answer();
        }
    }

    [Fact]
    public async Task TheListingsAreReadWithoutElevation()
    {
        var helper = new MovesHelper(() => Task.FromResult(new HelperOutcome(HelperOutcomeKind.Succeeded, 0, new HelperMoves([Move(Listed())]), "", "")));
        Assert.Equal(Move(Listed()), Assert.Single(await MoveListings.ReadAsync(helper, CancellationToken.None)));
        var run = Assert.Single(helper.Runs);
        Assert.Equal(new[] { "moves" }, run.Arguments);
        Assert.False(run.Elevated);
    }

    [Fact]
    public async Task AMissingFailingOrBrokenHelperGivesNoListings()
    {
        Assert.Empty(await MoveListings.ReadAsync(new MovesHelper(() => Task.FromResult(
            new HelperOutcome(HelperOutcomeKind.Failed, 1, null, "network", "offline"))), CancellationToken.None));
        Assert.Empty(await MoveListings.ReadAsync(new MovesHelper(() => throw new System.ComponentModel.Win32Exception("blocked")), CancellationToken.None));
    }

    [Fact]
    public void AListingGivesTheNameLookAndPreviewAndNothingElse()
    {
        var image = Image();
        var shown = Overlaid(image, Move(Listed()));
        Assert.Equal("Bluefin", MigrateFlow.ImageTitle(shown));
        Assert.Equal((Logo, DarkLogo, "#3550ec", true), (shown.Logo, shown.LogoDark, shown.Color, shown.Preview));
        Assert.Contains(MigrateFlow.Preview, MigrateFlow.ImageName(shown));
        Assert.DoesNotContain(MigrateFlow.Preview, MigrateFlow.ImageName(image));
        // Identity, admission and what is installed stay the engine's.
        Assert.Equal(image, shown with { ListedName = "", Preview = false, Logo = image.Logo, LogoDark = image.LogoDark, Color = image.Color });
    }

    [Theory]
    [InlineData("other", "ublue-os/bluefin", Ref)]
    [InlineData("bluefin", "other/bluefin", Ref)]
    [InlineData("bluefin", "ublue-os/bluefin", "registry.example/own/bluefin:stable")]
    public void AnImageThatDiffersInIdListingOrRefIsLeftAlone(string id, string listing, string imageRef) =>
        Assert.Equal(Image(), Overlaid(Image(), Move(Listed(), id, listing, imageRef)));

    [Fact]
    public void WithoutAListingTheImageIsAsBefore()
    {
        Assert.Equal(Image(), Overlaid(Image()));
        Assert.Equal(Image(), Overlaid(Image(), Move(null)));
        Assert.Equal(Image(listing: ""), Overlaid(Image(listing: ""), Move(Listed(), listing: "")));
    }

    [Fact]
    public void EmptyOrRefusedLooksKeepTheCatalogOnes()
    {
        foreach (var listed in new[] { Listed("", "", "", "", false), Listed(" ", "http://example.org/a.png", "https://example.org/b.svg", "blue", false) })
            Assert.Equal(Image(), Overlaid(Image(), Move(listed)));
    }

    [Fact]
    public void ATunaOSSystemKeepsItsTitle()
    {
        var image = Image(imageRef: "ghcr.io/tuna-os/yellowfin:gnome");
        var shown = Overlaid(image, Move(Listed(), imageRef: image.ImageRef));
        Assert.Equal(MigrateFlow.ImageTitle(image), MigrateFlow.ImageTitle(shown));
        Assert.True(shown.Preview);
    }

    [Fact]
    public void SystemsThatWouldShareATitleKeepTheirCatalogNames()
    {
        ConfigurationImage[] images = [Image("a", "A", "r/a:1", "o/a"), Image("b", "B", "r/b:1", "o/b"), Image("c", "C", "r/c:1", "o/c")];
        string[] Titles(params string[] listed) => MoveListings.Overlay(images, images.Select((image, index) =>
            Move(Listed(listed[index]), image.Id, image.Listing, image.ImageRef)).ToArray()).Select(MigrateFlow.ImageTitle).ToArray();
        Assert.Equal(new[] { "A", "B", "New" }, Titles("Same", "Same", "New"));
        // A listed name that is another system's catalog name, and the name
        // that falling back then meets.
        Assert.Equal(new[] { "A", "B", "C" }, Titles("B", "C", "C"));
    }

    private static ConsumerConfiguration Model()
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(new(1, "wootc", "embedded", new string('a', 64),
            [Image("aurora", "Aurora", "ghcr.io/ublue-os/aurora:stable", "ublue-os/aurora"), Image()], "alpha", false,
            new ConfigurationDefaults(40, "tpm2-luks", "auto", false, false), []));
        return model;
    }

    [Fact]
    public void LateListingsKeepTheSelectionTheLinkAndTheOrder()
    {
        var model = Model();
        model.SetMigrateLink(new MigrateRequest("ublue-os/bluefin", "keep"));
        var ids = MigrateFlow.Ordered(model.OfferedImages).Select(image => (image.Id, image.ImageRef, image.Admitted)).ToArray();

        Assert.True(model.ApplyMoves([Move(Listed())]));

        Assert.Equal("Bluefin", MigrateFlow.ImageTitle(model.SelectedImage!));
        Assert.Same(model.Images[1], model.SelectedImage);
        Assert.Same(model.Images[1], model.LinkedImage);
        Assert.Equal(Ref, model.EffectiveImageRef(model.SelectedImage!));
        Assert.Equal(ids, MigrateFlow.Ordered(model.OfferedImages).Select(image => (image.Id, image.ImageRef, image.Admitted)).ToArray());
        // The same listings again change nothing.
        Assert.False(model.ApplyMoves([Move(Listed())]));
    }

    // Every refusal that names the system, and the Linux window's message,
    // use the listed name. 25 GB of working space is more than Windows keeps.
    [Theory]
    [InlineData(40, 100, 20, 0, null)]  // below the system's own minimum
    [InlineData(40, 100, 40, 0, null)]  // install space not known yet
    [InlineData(40, 50, 40, 25, null)]  // the minimum does not fit
    [InlineData(40, 50, 40, 25, 40)]    // the organization's size does not fit
    [InlineData(0, 40, 20, 25, null)]   // no size fits
    [InlineData(0, 60, 50, 25, null)]   // the chosen size does not fit
    public void RefusalsUseTheListedName(int minimum, int freeGb, int diskGb, int reserveGb, int? fixedGb)
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(new(1, "wootc", "embedded", new string('a', 64), [Image() with { MinDiskSizeGb = minimum }], "alpha", false,
            new ConfigurationDefaults(40, "none", "auto", false, false),
            [new ConfigurationStorage("volume", "F", "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222",
                "0123456789abcdef", (long)freeGb << 30, 100)]));
        model.ApplyOrganizationPolicy(OrganizationPolicy.None with { DiskSizeGb = fixedGb });
        Assert.True(model.SelectImage("bluefin"));
        Assert.True(model.SelectStorage("volume"));
        (model.Username, model.Password, model.PasswordConfirmation) = ("james", "secret", "secret");
        if (reserveGb != 0) model.ApplyInstallSpace(new(Ref, "F", reserveGb, "registry"));
        model.DiskSizeGb = diskGb;
        Assert.NotEqual("", model.FormProblem);

        Assert.True(model.ApplyMoves([Move(Listed("Listed Name"))]));

        Assert.DoesNotContain("Bluefin Classic", model.FormProblem);
        Assert.Contains("Listed Name", model.FormProblem);
        Assert.Contains("Listed Name", VMText.StartingBody(MigrateFlow.ImageTitle(model.SelectedImage!), new Branding { Name = "wootc" }));
    }

    [Fact]
    public void NoListingsChangeNothing()
    {
        var model = Model();
        Assert.False(model.ApplyMoves([]));
        Assert.False(new ConsumerConfiguration("wootc").ApplyMoves([Move(Listed())]));
    }

    [Theory]
    [InlineData(MigratePage.System, true)]
    [InlineData(MigratePage.Account, true)]
    [InlineData(MigratePage.Review, false)]
    [InlineData(MigratePage.Progress, false)]
    [InlineData(MigratePage.Done, false)]
    public void NamesDoNotChangeDuringAReviewOrAnInstall(MigratePage page, bool may) => Assert.Equal(may, MoveListings.MayRename(page));

    [Fact]
    public async Task TheScreenGalleryShowsAPreviewSystem()
    {
        var moves = await MoveListings.ReadAsync(new GalleryMediaHelper(), CancellationToken.None);
        var snapshot = JsonSerializer.Deserialize<NativeConfigurationSnapshot>(
            File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Fixtures", "native-gallery", "configuration.json")),
            new JsonSerializerOptions { PropertyNameCaseInsensitive = true })!;
        Assert.Contains(MoveListings.Overlay(ConfigurationProjection.ToCatalogue(snapshot).Images, moves), image => image.Preview);
    }
}
