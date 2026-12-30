using Wootc.Shell.Core;
using Xunit;

namespace Wootc.Shell.Tests;

// A listed system that cannot move onto this PC (#945): the page says why
// and offers the USB stick instead.
public sealed class BlockedSystemTests
{
    private const string Blocked = "ghcr.io/example/blocked:stable";
    private const string Reason = "Fixture refusal.";

    private static ConsumerConfiguration Model(bool admitted = false, bool untested = false)
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(new ConfigurationCatalogue(1, "wootc", "embedded", new string('a', 64),
            new[] { new ConfigurationImage("blocked", "Blocked", Blocked, untested ? "experimental" : "green", admitted, admitted ? "" : Reason, false, "", false, Experimental: untested) },
            "alpha", false, new ConfigurationDefaults(40, "none", "auto", false, false),
            new[] { new ConfigurationStorage("volume", "C", "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "0123456789abcdef", 100L << 30, 100, false) }));
        return model;
    }

    [Fact]
    public void ABlockedSystemSaysWhyOffersTheStickAndCannotContinue()
    {
        var model = Model();
        Assert.Null(MigrateFlow.StickImageRef(model));
        Assert.True(model.SelectImage("blocked"));
        Assert.Equal(Reason, MigrateFlow.SystemProblem(model));
        Assert.Equal(Blocked, MigrateFlow.StickImageRef(model));
    }

    [Theory]
    [InlineData(true, false)]
    // An untested system is opted into with the switch, not sent to a stick.
    [InlineData(false, true)]
    public void AnAdmittedOrUntestedSystemOffersNoStick(bool admitted, bool untested)
    {
        var model = Model(admitted, untested);
        Assert.True(model.SelectImage("blocked"));
        Assert.Null(MigrateFlow.StickImageRef(model));
    }
}
