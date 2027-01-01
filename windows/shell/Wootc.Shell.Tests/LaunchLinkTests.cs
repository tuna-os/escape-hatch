using System.Text.Json;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// helper/PROTOCOL.md "Opening the app on a target": the links the website
// opens, and the ones the app must refuse with nothing selected.
public sealed class LaunchLinkTests
{
    private const string Digest = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    [Theory]
    [InlineData("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64", "yellowfin:gnome:linux/amd64")]
    [InlineData("tunaos-media-writer://build?target=yellowfin:gnome:linux/amd64", "yellowfin:gnome:linux/amd64")]
    [InlineData("tunaos-media-writer://build/?target=bonito%3Agnome%3Alinux%2Famd64", "bonito:gnome:linux/amd64")]
    [InlineData("TUNAOS-MEDIA-WRITER://BUILD?target=bonito%3Akde%3Alinux%2Farm64", "bonito:kde:linux/arm64")]
    [InlineData("tunaos-media-writer://build?target=albacore%3Agnome-asahi%3Alinux%2Farm64%2Fv8", "albacore:gnome-asahi:linux/arm64/v8")]
    [InlineData("tunaos-media-writer://build?utm_source=site&target=yellowfin%3Agnome%3Alinux%2Famd64", "yellowfin:gnome:linux/amd64")]
    public void BuildLinksOpenTheirTarget(string link, string target)
    {
        var parsed = LaunchLink.Parse(link);
        Assert.Null(parsed.Refusal);
        Assert.Equal(new LaunchRequest(target), parsed.Request);
    }

    [Fact]
    public void ACellLinkCarriesItsCellAndDigest()
    {
        var parsed = LaunchLink.Parse($"tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell=ghcr.io%2Ftuna-os%2Fbonito%3Agnome-installer&digest={Uri.EscapeDataString(Digest)}");
        Assert.Equal(new LaunchRequest("bonito:gnome:linux/amd64", "ghcr.io/tuna-os/bonito:gnome-installer", Digest), parsed.Request);
        var cellOnly = LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell=ghcr.io%2Ftuna-os%2Fbonito%3Agnome-installer");
        Assert.Equal(new LaunchRequest("bonito:gnome:linux/amd64", "ghcr.io/tuna-os/bonito:gnome-installer"), cellOnly.Request);
    }

    [Theory]
    [InlineData("https://iso.tunaos.org/build?target=yellowfin%3Agnome%3Alinux%2Famd64")]
    [InlineData("tunaos-media-writer:build?target=yellowfin%3Agnome%3Alinux%2Famd64")]
    [InlineData("tunaos-media-writer://write?target=yellowfin%3Agnome%3Alinux%2Famd64")]
    [InlineData("tunaos-media-writer://build/extra?target=yellowfin%3Agnome%3Alinux%2Famd64")]
    [InlineData("tunaos-media-writer://build")]
    [InlineData("tunaos-media-writer://build?target=")]
    [InlineData("tunaos-media-writer://build?cell=ghcr.io%2Fx")]
    [InlineData("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&target=bonito%3Agnome%3Alinux%2Famd64")]
    public void AnythingButOneTargetOnBuildIsRefused(string link)
    {
        var parsed = LaunchLink.Parse(link);
        Assert.Null(parsed.Request);
        Assert.Equal(LaunchLink.NotABuildLink, parsed.Refusal);
    }

    [Theory]
    [InlineData("Yellowfin:gnome:linux/amd64")]
    [InlineData("yellowfin:gnome")]
    [InlineData("yellowfin:gnome:linux")]
    [InlineData("yellowfin:gnome:linux-x/amd64")]
    [InlineData("yellowfin:gnome:linux/amd64/")]
    [InlineData("yellow fin:gnome:linux/amd64")]
    [InlineData("yellowfin:gnome:linux/amd64;calc.exe")]
    public void IdsNotShapedLikeCatalogTargetsAreRefused(string id)
    {
        var link = LaunchLink.Parse($"tunaos-media-writer://build?target={Uri.EscapeDataString(id)}");
        Assert.Null(link.Request);
        Assert.Equal(LaunchLink.BadTarget(id), link.Refusal);
        Assert.Null(LaunchLink.FromArguments(["--target", id])!.Request);
    }

    [Theory]
    [InlineData("&cell=ghcr.io/tuna-os/x:y&cell=ghcr.io/tuna-os/x:z", LaunchLink.BadCell)]
    [InlineData("&cell=ghcr.io/tuna-os/x:y&digest=" + Digest + "&digest=" + Digest, LaunchLink.BadCell)]
    [InlineData("&cell=", LaunchLink.BadCell)]
    [InlineData("&cell=%2Ftmp%2Flayout", LaunchLink.BadCell)]
    [InlineData("&cell=--resume", LaunchLink.BadCell)]
    [InlineData("&cell=a", LaunchLink.BadCell)]
    [InlineData("&digest=" + Digest, LaunchLink.BadDigest)]
    [InlineData("&cell=ghcr.io/tuna-os/x:y&digest=sha256:0123", LaunchLink.BadDigest)]
    [InlineData("&cell=ghcr.io/tuna-os/x:y&digest=sha512:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", LaunchLink.BadDigest)]
    [InlineData("&cell=ghcr.io/tuna-os/x:y&digest=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", LaunchLink.BadDigest)]
    public void CellLinksAddTheirRefusals(string query, string refusal)
    {
        var parsed = LaunchLink.Parse("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64" + query);
        Assert.Null(parsed.Request);
        Assert.Equal(refusal, parsed.Refusal);
    }

    [Theory]
    [InlineData("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite", "ublue-os/bazzite")]
    [InlineData("tunaos-media-writer://build?bootables=ublue-os/bazzite", "ublue-os/bazzite")]
    [InlineData("tunaos-media-writer://build/?utm_source=site&bootables=Some-Owner%2Fos-2", "Some-Owner/os-2")]
    public void BootablesLinksNameOnlyTheirListing(string link, string listing)
    {
        var parsed = LaunchLink.Parse(link);
        Assert.Null(parsed.Refusal);
        Assert.Equal(new LaunchRequest("", Bootables: listing), parsed.Request);
        Assert.Equal(listing, LaunchLink.FromArguments([link])!.Request!.Bootables);
    }

    [Theory]
    [InlineData("bootables=ublue-os%2Fbazzite&bootables=ublue-os%2Faurora")]
    [InlineData("bootables=")]
    [InlineData("bootables")]
    [InlineData("bootables=ublue-os%2Fbazzite&target=yellowfin%3Agnome%3Alinux%2Famd64")]
    [InlineData("target=yellowfin%3Agnome%3Alinux%2Famd64&bootables=ublue-os%2Fbazzite")]
    [InlineData("bootables=ublue-os%2Fbazzite&cell=ghcr.io%2Fx")]
    [InlineData("bootables=ublue-os%2Fbazzite&digest=" + Digest)]
    public void ABootablesListingGoesAlone(string query)
    {
        var parsed = LaunchLink.Parse("tunaos-media-writer://build?" + query);
        Assert.Null(parsed.Request);
        Assert.Equal(LaunchLink.NotABuildLink, parsed.Refusal);
    }

    [Theory]
    [InlineData("bazzite")]
    [InlineData("ublue-os/")]
    [InlineData("/bazzite")]
    [InlineData("ublue-os/b")]
    [InlineData("ublue-os/Bazzite")]
    [InlineData("ublue-os/-bazzite")]
    [InlineData("ublue-os/bazzite/extra")]
    [InlineData("ublue--os/bazzite")]
    [InlineData("-ublue/bazzite")]
    [InlineData("ublue_os/bazzite")]
    [InlineData("ublue-os/bazzite;calc.exe")]
    [InlineData("ublue-os/bazzite ")]
    [InlineData("a234567890123456789012345678901234567890/bazzite")]
    public void ListingsNotShapedLikeOwnerSlashIdAreRefused(string listing)
    {
        var parsed = LaunchLink.Parse($"tunaos-media-writer://build?bootables={Uri.EscapeDataString(listing)}");
        Assert.Null(parsed.Request);
        Assert.Equal(LaunchLink.BadListing(listing), parsed.Refusal);
    }

    [Fact]
    public void ListingLimitsMatchTheHelper()
    {
        Assert.True(LaunchLink.IsListing("a/bb"));
        Assert.True(LaunchLink.IsListing("a23456789012345678901234567890123456789/b" + new string('c', 62)));
        Assert.False(LaunchLink.IsListing("a/b" + new string('c', 63)));
        Assert.True(LaunchLink.IsListing("ublue-os/bazzite-deck"));
    }

    [Fact]
    public void ArgumentsCarryALinkOrATarget()
    {
        // The setup's shell\open\command passes the link as the only argument.
        Assert.Equal("yellowfin:gnome:linux/amd64", LaunchLink.FromArguments(["tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64"])!.Request!.TargetId);
        Assert.Equal("bonito:gnome:linux/amd64", LaunchLink.FromArguments(["--target", "bonito:gnome:linux/amd64"])!.Request!.TargetId);
        Assert.Equal("bonito:gnome:linux/amd64", LaunchLink.FromArguments(["--target=bonito:gnome:linux/amd64"])!.Request!.TargetId);
        Assert.NotNull(LaunchLink.FromArguments(["--target"])!.Refusal);
        Assert.NotNull(LaunchLink.FromArguments(["tunaos-media-writer://open"])!.Refusal);
        Assert.Null(LaunchLink.FromArguments([]));
        Assert.Null(LaunchLink.FromArguments(["--unrelated"]));
    }

    // Migrate links (tunaos-media-writer://migrate?image=…)

    [Theory]
    [InlineData("ohio")]
    [InlineData("bazzite")]
    [InlineData("yellowfin-gnome")]
    [InlineData("ghcr.io/tuna-os/ohio:stable")]
    [InlineData("ghcr.io:443/tuna-os/ohio:stable")]
    public void MigrateImagesAreEntryIdsOrImageReferences(string image)
    {
        Assert.True(LaunchLink.IsMigrateImage(image), image);
        Assert.Equal(new MigrateRequest(image), LaunchLink.FromMigrate(image)!.Migrate);
    }

    [Theory]
    [InlineData("")]
    [InlineData("Ohio")]
    [InlineData("ohio gnome")]
    [InlineData("/home/u/ohio.iso")]
    [InlineData("https://iso.tunaos.org/ohio.iso")]
    [InlineData("ghcr.io/tuna-os/ohio")]
    [InlineData("ghcr.io/tuna-os/../other:stable")]
    [InlineData("user:pass@ghcr.io/tuna-os/ohio:stable")]
    public void MigrateImagesThatAreNotAreRefused(string image)
    {
        Assert.False(LaunchLink.IsMigrateImage(image), image);
        var parsed = LaunchLink.FromMigrate(image);
        Assert.Null(parsed.Migrate);
        Assert.Equal(LaunchLink.BadMigrate(image), parsed.Refusal);
    }

    [Fact]
    public void MigrateLinksAreParsed()
    {
        Assert.Equal(new MigrateRequest("ohio"),
            LaunchLink.Parse("tunaos-media-writer://migrate?image=ohio").Migrate);
        Assert.Equal(new MigrateRequest("ghcr.io/tuna-os/ohio:stable"),
            LaunchLink.Parse("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Astable").Migrate);
        Assert.Equal(new MigrateRequest("bazzite", "replace"),
            LaunchLink.Parse("tunaos-media-writer://migrate?image=bazzite&switch=replace").Migrate);
        Assert.Equal(new MigrateRequest("ohio", "try"),
            LaunchLink.Parse("tunaos-media-writer://migrate?image=ohio&switch=try").Migrate);
        Assert.Equal(new MigrateRequest("ohio"),
            LaunchLink.Parse("tunaos-media-writer://migrate/?image=ohio").Migrate);
        Assert.Equal(new MigrateRequest("ohio"),
            LaunchLink.Parse("TUNAOS-MEDIA-WRITER://MIGRATE?image=ohio").Migrate);
    }

    [Theory]
    [InlineData("tunaos-media-writer://migrate", LaunchLink.NotAMigrateLink)]
    [InlineData("tunaos-media-writer://migrate?image=", LaunchLink.NotAMigrateLink)]
    [InlineData("tunaos-media-writer://migrate?image=ohio&image=bazzite", LaunchLink.NotAMigrateLink)]
    [InlineData("tunaos-media-writer://migrate/extra?image=ohio", LaunchLink.NotABuildLink)]
    [InlineData("tunaos-media-writer://build?image=ohio", LaunchLink.NotABuildLink)]
    public void MigrateLinksWithoutExactlyOneImageAreRefused(string link, string refusal)
    {
        var parsed = LaunchLink.Parse(link);
        Assert.Null(parsed.Migrate);
        Assert.Null(parsed.Request);
        Assert.Equal(refusal, parsed.Refusal);
    }

    [Theory]
    [InlineData("tunaos-media-writer://migrate?image=ohio&digest=" + Digest, LaunchLink.MigrateDigest)]
    [InlineData("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Astable&digest=" + Digest, LaunchLink.MigrateDigest)]
    [InlineData("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Aanything&digest=" + Digest, LaunchLink.MigrateDigest)]
    [InlineData("tunaos-media-writer://migrate?image=ohio&digest=sha256:xyz", LaunchLink.MigrateDigest)]
    [InlineData("tunaos-media-writer://migrate?image=ohio&digest=" + Digest + "&digest=" + Digest, LaunchLink.MigrateDigest)]
    [InlineData("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%40" + Digest, "This link cannot be opened. \"ghcr.io/tuna-os/ohio@" + Digest + "\" is not a migrate-catalog entry id, a listing or an image reference such as ghcr.io/tuna-os/ohio:stable.")]
    [InlineData("tunaos-media-writer://migrate?image=ohio&switch=replace&switch=keep", LaunchLink.BadSwitch)]
    [InlineData("tunaos-media-writer://migrate?image=ohio&switch=whole", LaunchLink.BadSwitch)]
    public void MigrateLinksAddTheirRefusals(string link, string refusal)
    {
        var parsed = LaunchLink.Parse(link);
        Assert.Null(parsed.Migrate);
        Assert.Equal(refusal, parsed.Refusal);
    }

    [Fact]
    public void ArgumentsCarryAMigrateLinkOrImage()
    {
        Assert.Equal("ohio", LaunchLink.FromArguments(["tunaos-media-writer://migrate?image=ohio"])!.Migrate!.Image);
        Assert.Equal("ohio", LaunchLink.FromArguments(["--migrate", "ohio"])!.Migrate!.Image);
        Assert.Equal("ohio", LaunchLink.FromArguments(["--migrate=ohio"])!.Migrate!.Image);
        Assert.NotNull(LaunchLink.FromArguments(["--migrate"])!.Refusal);
        // The first launch argument wins, whichever action it is.
        Assert.Null(LaunchLink.FromArguments(["--migrate", "ohio", "--target", "bonito:gnome:linux/amd64"])!.Request);
        Assert.Null(LaunchLink.FromArguments(["--target", "bonito:gnome:linux/amd64", "--migrate", "ohio"])!.Migrate);
    }

    // helper/testdata/launch-links.json is the contract for the link grammar.
    // The Linux and macOS suites run the same cases. A case with `platforms`
    // that omits "windows" is not this app's.
    private static JsonElement Table()
    {
        string path = Path.Combine(AppContext.BaseDirectory, "Fixtures", "launch-links", "launch-links.json");
        return JsonDocument.Parse(File.ReadAllText(path)).RootElement.Clone();
    }

    private static List<JsonElement> Mine(JsonElement table, string key) =>
        table.GetProperty(key).EnumerateArray()
            .Where(entry => !entry.TryGetProperty("platforms", out var platforms) || platforms.EnumerateArray().Any(item => item.GetString() == "windows"))
            .ToList();

    [Fact]
    public void EveryBuildCaseOfTheSharedTableHasItsOutcome()
    {
        var cases = Mine(Table(), "build");
        Assert.NotEmpty(cases);
        foreach (var entry in cases)
        {
            string link = entry.GetProperty("link").GetString()!;
            var parsed = LaunchLink.Parse(link);
            if (entry.GetProperty("outcome").GetString() == "refuse")
            {
                Assert.True(parsed.Request is null && parsed.Refusal is not null, link);
                continue;
            }
            var expected = new LaunchRequest(
                entry.GetProperty("target").GetString()!, entry.GetProperty("cell").GetString()!,
                entry.GetProperty("digest").GetString()!, entry.GetProperty("bootables").GetString()!,
                entry.TryGetProperty("system", out var system) ? system.GetString()! : "");
            Assert.True(parsed.Refusal is null, link);
            Assert.Equal(expected, parsed.Request);
        }
    }

    [Fact]
    public void EveryMigrateCaseOfTheSharedTableHasItsOutcome()
    {
        var cases = Mine(Table(), "migrate");
        Assert.NotEmpty(cases);
        foreach (var entry in cases)
        {
            string link = entry.GetProperty("link").GetString()!;
            var parsed = LaunchLink.Parse(link);
            if (entry.GetProperty("outcome").GetString() == "refuse")
            {
                Assert.True(parsed.Migrate is null, link);
                continue;
            }
            Assert.Equal(new MigrateRequest(entry.GetProperty("image").GetString()!, entry.GetProperty("switch").GetString()!), parsed.Migrate);
        }
    }

    [Fact]
    public void EveryNamespaceCaseOfTheSharedTableHasItsOutcome()
    {
        var cases = Table().GetProperty("namespace").EnumerateArray().ToList();
        Assert.NotEmpty(cases);
        foreach (var entry in cases)
            Assert.Equal(entry.GetProperty("inside").GetBoolean(),
                LaunchLink.CellInNamespace(entry.GetProperty("cell").GetString()!, entry.GetProperty("image").GetString()!));
    }
}
