using Wootc.Shell.Core;
using Xunit;

namespace Wootc.Shell.Tests;

// "Show untested systems" (#313): untested systems stay hidden and unpickable
// until the person turns the switch on, and the plan then says so.
public sealed class ShowExperimentalTests
{
    private const string StorageId = "observed-volume-identity";
    private const string Tested = "ghcr.io/tuna-os/yellowfin:gnome";
    private const string Untested = "ghcr.io/projectbluefin/dakota:stable";
    private const string Reason = "Not offered until the person opts in.";

    private static ConfigurationCatalogue Catalogue(bool untestedMarked = true) => new(1, "wootc", "embedded", new string('a', 64),
        new[]
        {
            new ConfigurationImage("yellowfin", "Yellowfin GNOME", Tested, "green", true, "", false, "", false),
            new ConfigurationImage("dakota", "Dakota", Untested, "experimental", false, Reason, false, "", false, Experimental: untestedMarked),
        }, "alpha", false,
        new ConfigurationDefaults(40, "none", "auto", false, false), new[] { new ConfigurationStorage(StorageId, "F",
            "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "0123456789abcdef", 128L * 1024 * 1024 * 1024, 100) });

    private static ConsumerConfiguration Filled(ConfigurationCatalogue catalogue)
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(catalogue);
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "linux_user";
        model.Password = model.PasswordConfirmation = "public fixture password";
        model.ApplyInstallSpace(new(Tested, "F", ConsumerConfiguration.MinimumInstallReserveGb, "registry"));
        model.ApplyInstallSpace(new(Untested, "F", ConsumerConfiguration.MinimumInstallReserveGb, "registry"));
        return model;
    }

    // "Not tested" is the only name a person sees for such a system (#941).
    [Fact]
    public void NoTextCallsAnUntestedSystemExperimental()
    {
        var model = Filled(Catalogue());
        model.ShowExperimental = true;
        var image = model.OfferedImages.Single(item => item.Id == "dakota");
        Assert.True(model.SelectImage(image.Id));
        var texts = new[] { MigrateFlow.StatusLabel(image), MigrateFlow.ImageName(image), MigrateFlow.ShowExperimental,
            MigrateFlow.ExperimentalWarningTitle, MigrateFlow.ExperimentalWarning, MigrateFlow.ExperimentalNote }
            .Concat(MigrateFlow.Review(model));
        Assert.All(texts, text => Assert.DoesNotContain("experimental", text, StringComparison.OrdinalIgnoreCase));
    }

    [Fact]
    public void UntestedSystemsAreHiddenAndRefusedUntilTheSwitchIsOn()
    {
        var model = Filled(Catalogue());
        Assert.True(model.HasExperimental);
        Assert.False(model.ShowExperimental);
        Assert.Equal(new[] { "yellowfin" }, model.OfferedImages.Select(image => image.Id));
        Assert.True(model.SelectImage("dakota"));
        Assert.NotEqual("", model.FormProblem);
        Assert.NotEqual("", MigrateFlow.SystemProblem(model));
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());

        model.ShowExperimental = true;
        Assert.Equal(new[] { "yellowfin", "dakota" }, model.OfferedImages.Select(image => image.Id));
        Assert.True(model.SelectImage("dakota"));
        Assert.Equal("", model.FormProblem);
        var draft = model.CreateDraft();
        Assert.Equal(Untested, draft.ImageRef);
        Assert.True(draft.AllowExperimental);
        Assert.Contains(MigrateFlow.Review(model), line => line.Contains("install test", StringComparison.Ordinal));
    }

    [Fact]
    public void ATestedSystemNeverOptsIn()
    {
        var model = Filled(Catalogue());
        model.ShowExperimental = true;
        Assert.True(model.SelectImage("yellowfin"));
        Assert.False(model.CreateDraft().AllowExperimental);
    }

    [Fact]
    public void TurningTheSwitchOffLetsGoOfAnUntestedChoice()
    {
        var model = Filled(Catalogue());
        model.ShowExperimental = true;
        Assert.True(model.SelectImage("dakota"));
        model.ShowExperimental = false;
        Assert.Null(model.SelectedImage);
        Assert.Throws<InvalidOperationException>(() => model.CreateDraft());
    }

    [Fact]
    public void AnImageRefusedForAnotherReasonStaysRefused()
    {
        var model = Filled(Catalogue(untestedMarked: false));
        Assert.False(model.HasExperimental);
        model.ShowExperimental = true;
        Assert.True(model.SelectImage("dakota"));
        Assert.Equal(Reason, model.FormProblem);
    }

    [Fact]
    public void AnExperimentalMarkOnATestedOrAdmittedImageIsRefused()
    {
        var admitted = Catalogue() with { Images = new[] { new ConfigurationImage("dakota", "Dakota", Untested, "experimental", true, "", false, "", false, Experimental: true) } };
        Assert.Throws<InvalidDataException>(() => new ConsumerConfiguration("wootc").ApplyCatalogue(admitted));
        var green = Catalogue() with { Images = new[] { new ConfigurationImage("yellowfin", "Yellowfin GNOME", Tested, "green", false, Reason, false, "", false, Experimental: true) } };
        Assert.Throws<InvalidDataException>(() => new ConsumerConfiguration("wootc").ApplyCatalogue(green));
    }
}
