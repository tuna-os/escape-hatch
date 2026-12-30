using Wootc.Shell.Core.MediaWriter;
using Xunit;

namespace Wootc.Shell.Tests;

// The cases of linux/tests/test_custom_image.py: both apps take and refuse the
// same typed image and signer.
public sealed class CustomImageTests
{
    private const string Image = "ghcr.io/fake/own-os";
    private const string Signer = "fake/own-os";
    private const string Digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    public static TheoryData<string> BadImages => new(
        "", "own-os", "fake/own-os", "ghcr.io/own-os", "docker.io/fake/own-os", "ghcr.io.example/fake/own-os",
        "https://ghcr.io/fake/own-os", "docker://ghcr.io/fake/own-os", "-ghcr.io/fake/own-os", "--out=x",
        "ghcr.io/fake/own-os ", " ghcr.io/fake/own-os", "ghcr.io/fake/own os", "ghcr.io/fake/own-os\n",
        "ghcr.io/fake/own-os:", "ghcr.io/fake/own-os:-x", "ghcr.io/Fake/own-os", "ghcr.io/fake/../own-os",
        "ghcr.io/fake//own-os", "ghcr.io/fake/own-os@" + Digest, "ghcr.io/fake/own-os:latest@" + Digest,
        "ghcr.io/fake/own-os:" + new string('t', 129));

    public static TheoryData<string> BadSigners => new(
        "", "fake", "fake/", "/own-os", "-fake/own-os", "--key/x", "fake/own-os ", "fake/own os", "fake/own-os\n",
        "fake/own-os/x", "fake/..", "fa--ke/own-os", "fake/own-os@", "fake/own-os@-x", "fake/own-os@a..b",
        "fake/own-os@a/b", "fake/own-os@main.lock", "https://github.com/fake/own-os",
        "fake/own-os@main:cosign.pub"); // a key signer stays command line only

    [Theory]
    [InlineData(Image)]
    [InlineData(Image + ":latest")]
    [InlineData("quay.io/fake/own-os:v1.0_x")]
    [InlineData("ghcr.io/a/b/c.d-e:X")]
    public void AGoodImageIsTaken(string image) => Assert.True(CustomImage.IsValidImage(image));

    [Theory]
    [InlineData(Signer)]
    [InlineData("Fake/Own.OS_x")]
    [InlineData("fake/own-os@testing")]
    [InlineData("fake/own-os@v1.x")]
    public void AGoodSignerIsTaken(string signer) => Assert.True(CustomImage.IsValidSigner(signer));

    [Theory]
    [MemberData(nameof(BadImages))]
    public void AMalformedImageIsRefused(string image)
    {
        Assert.False(CustomImage.IsValidImage(image));
        Assert.Equal("", CustomImage.DefaultSigner(image));
    }

    [Theory]
    [MemberData(nameof(BadSigners))]
    public void AMalformedSignerIsRefused(string signer) => Assert.False(CustomImage.IsValidSigner(signer));

    [Theory]
    [InlineData(Image, Signer)]
    [InlineData(Image + ":v1", Signer)]
    [InlineData("quay.io/fake/own-os", "")]
    [InlineData("ghcr.io/fake/images/own-os", "")]
    [InlineData("ghcr.io/fa_ke/own-os", "")] // not a GitHub owner name
    public void OnlyAGhcrImageNamesItsDefaultSigner(string image, string signer) =>
        Assert.Equal(signer, CustomImage.DefaultSigner(image));

    [Fact]
    public void TheFullReferenceAlwaysHasATag()
    {
        Assert.Equal(Image + ":latest", CustomImage.FullReference(Image));
        Assert.Equal(Image + ":v1", CustomImage.FullReference(Image + ":v1"));
    }

    private static HelperSignature Signature(string image = Image + ":latest", string signedBy = Signer,
        string method = "keyless", string digest = Digest) => new(image, signedBy, method, "", digest);

    [Theory]
    [InlineData(Image, Signer)]
    [InlineData(Image, "Fake/Own-OS")] // GitHub names have no case
    [InlineData(Image, Signer + "@testing")]
    public void ASignatureThatAnswersTheQuestionPasses(string image, string signer) =>
        Assert.True(CustomImage.Accepts(Signature(), image, signer));

    [Fact]
    public void ASignatureThatDoesNotAnswerTheQuestionIsRefused()
    {
        HelperSignature?[] wrong =
        [
            null,
            Signature(image: "ghcr.io/fake/other-os:latest"),
            Signature(image: Image + ":v1"),
            Signature(signedBy: "someone/else"), // the wrong signer
            Signature(signedBy: ""),
            Signature(method: "key"),
            Signature(digest: ""),
        ];
        Assert.All(wrong, signature => Assert.False(CustomImage.Accepts(signature, Image, Signer)));
    }
}
