using Wootc.Shell.Core;
using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// Which offered image a migrate link names, and the exact ref the install
// pulls: the resolution behind ConsumerConfiguration.SetMigrateLink.
public sealed class MigrateLinkResolutionTests
{
    [Fact]
    public void AListingFindsTheSameImageAsItsId()
    {
        var images = new[]
        {
            new ConfigurationImage("dakota", "Dakota", "ghcr.io/projectbluefin/dakota:latest", "green", true, "", false, "", false,
                Listing: "projectbluefin/dakota"),
        };
        Assert.True(LaunchLink.IsMigrateImage("projectbluefin/dakota"));
        Assert.Equal(MigrateLinkResolution.Resolve(new MigrateRequest("dakota"), images),
            MigrateLinkResolution.Resolve(new MigrateRequest("projectbluefin/dakota"), images));
        Assert.Null(MigrateLinkResolution.Resolve(new MigrateRequest("projectbluefin/unknown"), images));
        // An image without a listing is not named by an empty value.
        Assert.Null(MigrateLinkResolution.Resolve(new MigrateRequest(""), [images[0] with { Listing = "" }]));
    }

    private const string Digest = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    private const string Dakota = "ghcr.io/projectbluefin/dakota:stable";
    private const string Bluefin = "ghcr.io/ublue-os/bluefin:stable";

    private static IReadOnlyList<ConfigurationImage> Images() => new[]
    {
        new ConfigurationImage("bluefin", "Bluefin", Bluefin, "green", true, "", false, "", false),
        new ConfigurationImage("dakota", "Dakota", Dakota, "experimental", true, "", false, "", false),
    };

    [Fact]
    public void EntryIdsAndImageReferencesResolve()
    {
        Assert.Equal((Images()[1], Dakota), MigrateLinkResolution.Resolve(new MigrateRequest("dakota"), Images()));
        Assert.Equal((Images()[1], Dakota), MigrateLinkResolution.Resolve(new MigrateRequest(Dakota), Images()));
    }

    [Fact]
    public void ADigestNeverReplacesTheCatalogueReference()
    {
        // The install follows the catalogue's tag, so the system keeps its updates.
        Assert.Null(MigrateLinkResolution.Resolve(new MigrateRequest("ghcr.io/projectbluefin/dakota@" + Digest), Images()));
        Assert.Null(MigrateLinkResolution.Resolve(new MigrateRequest("ghcr.io/projectbluefin/dakota:anything@" + Digest), Images()));
    }

    [Theory]
    [InlineData("ohio")]
    [InlineData("ghcr.io/tuna-os/ohio:stable")]
    [InlineData("ghcr.io/evil/dakota:stable")]
    [InlineData("ghcr.io/projectbluefin/other:stable")]
    [InlineData("ghcr.io/projectbluefin/dakota:other")]
    public void ReferencesThatNameNoOfferedImageAreRefused(string image)
    {
        Assert.Null(MigrateLinkResolution.Resolve(new MigrateRequest(image), Images()));
    }

    [Theory]
    [InlineData("ghcr.io/projectbluefin/dakota:stable")]
    [InlineData("ghcr.io/projectbluefin/dakota@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")]
    [InlineData("ghcr.io:443/projectbluefin/dakota:stable")]
    public void OciReferencesHaveAHostAPathAndATagOrDigest(string reference)
    {
        Assert.NotNull(MigrateLinkResolution.OciParts(reference));
    }

    [Theory]
    [InlineData("ghcr.io/projectbluefin/dakota")]
    [InlineData("ghcr.io")]
    [InlineData("dakota")]
    [InlineData("ghcr.io/projectbluefin/dakota:")]
    [InlineData("ghcr.io/projectbluefin/dakota@sha256:xyz")]
    public void OciReferencesWithoutATagOrDigestAreNotReferences(string reference)
    {
        Assert.Null(MigrateLinkResolution.OciParts(reference));
    }
}
