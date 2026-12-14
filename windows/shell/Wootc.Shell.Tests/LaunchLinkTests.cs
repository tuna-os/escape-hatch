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
    [InlineData("yellowfin:gnome:linux/amd64/v8/extra")]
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
    [InlineData("&cell=a&cell=b", LaunchLink.BadCell)]
    [InlineData("&cell=a&digest=" + Digest + "&digest=" + Digest, LaunchLink.BadCell)]
    [InlineData("&cell=", LaunchLink.BadCell)]
    [InlineData("&digest=" + Digest, LaunchLink.BadDigest)]
    [InlineData("&cell=a&digest=sha256:0123", LaunchLink.BadDigest)]
    [InlineData("&cell=a&digest=sha512:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", LaunchLink.BadDigest)]
    [InlineData("&cell=a&digest=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", LaunchLink.BadDigest)]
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
}
