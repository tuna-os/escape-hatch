using System.Text.Json;
using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

// The engine's recorded install:progress streams
// (app/native_install_progress_test.go) replayed through the progress view.
public sealed class InstallProgressTests
{
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS" };

    internal static IReadOnlyList<ProgressEvent> Replay(string name) =>
        File.ReadAllLines(Path.Combine(AppContext.BaseDirectory, "Fixtures", "install-progress", name))
            .Select(line => JsonDocument.Parse(line).RootElement)
            .Select(frame =>
            {
                Assert.Equal("install:progress", frame.GetProperty("method").GetString());
                return frame.GetProperty("params").Deserialize<ProgressEvent>()!;
            }).ToArray();

    // The success stream starts every installer step in catalogue order.
    internal static StepDefinition[] Catalogue() =>
        Replay("success.ndjson").Where(update => !string.IsNullOrEmpty(update.PhaseId))
            .Select(update => new StepDefinition { Id = update.PhaseId!, Owner = "installer", Label = update.PhaseId! })
            .Append(new StepDefinition { Id = "fisherman", Owner = "deployer", Label = "Installing your Linux system..." })
            .ToArray();

    private static InstallProgress Run(string name, Func<ProgressEvent, bool>? stop = null)
    {
        var progress = new InstallProgress(Catalogue());
        foreach (var update in Replay(name))
        {
            progress.Apply(update);
            if (stop?.Invoke(update) == true) break;
        }
        return progress;
    }

    [Fact]
    public void TheCatalogueHasOnlyInstallerSteps()
    {
        var progress = new InstallProgress(Catalogue());
        Assert.Equal(17, progress.Steps.Count);
        Assert.DoesNotContain(progress.Steps, step => step.Id == "fisherman");
        Assert.Equal("Starting…", progress.StepLabel);
        Assert.All(progress.Steps, step => Assert.Equal(InstallStepState.Pending, step.State));
        Assert.Throws<InvalidDataException>(() => new InstallProgress(Array.Empty<StepDefinition>()));
    }

    [Fact]
    public void HardwareWarningsRemainVisibleAfterLaterStepsAndCompletion()
    {
        var progress = new InstallProgress(Catalogue());
        const string warning = "Hardware compatibility WARNING — Wi-Fi: coverage is unknown";
        progress.Apply(new ProgressEvent { Step = "Checking your PC", Message = warning });
        progress.Apply(new ProgressEvent { Step = "Checking your PC", Message = warning });
        progress.Apply(new ProgressEvent { Step = "Saving settings", Message = "Continuing", Percent = 80 });
        Assert.Equal(warning, Assert.Single(progress.HardwareWarnings));
        Assert.Contains(warning, InstallProgressText.Notes(progress, "D", Brand));
        progress.Apply(new ProgressEvent { Message = "Ready", Percent = 100, Done = true });
        Assert.Equal(warning, Assert.Single(progress.HardwareWarnings));
    }

    [Fact]
    public void ASuccessfulRunMarksEarlierStepsDoneAndEndsDone()
    {
        var atBitLocker = Run("success.ndjson", update => update.PhaseId == InstallProgress.BitLockerStep);
        Assert.Equal(InstallProgress.BitLockerStep, atBitLocker.Step);
        Assert.Equal(InstallStepState.Active, atBitLocker.Steps.Single(step => step.Id == InstallProgress.BitLockerStep).State);
        Assert.All(atBitLocker.Steps.TakeWhile(step => step.Id != InstallProgress.BitLockerStep), step => Assert.Equal(InstallStepState.Done, step.State));
        Assert.True(atBitLocker.PastArm);
        var notes = InstallProgressText.Notes(atBitLocker, "D", Brand);
        Assert.Equal(new[]
        {
            "A copy of your recovery key is stored at D:\\wootc\\install, readable only by administrators, until Linux first starts. Linux then moves it into its own disk and seals it to this PC, so it can reach your files on every boot. Deleting your Linux data when you uninstall Fixture Installer erases it.",
            InstallProgressText.Calm(true, Brand),
        }, notes);
        // A standard-account install stages no key, so it claims no copy.
        Assert.Equal(new[] { InstallProgressText.Calm(true, Brand) }, InstallProgressText.Notes(atBitLocker, "D", Brand, keyStaged: false));
        var finished = Run("success.ndjson");
        Assert.True(finished.Done);
        Assert.Null(finished.Error);
        Assert.Equal(100, finished.Percent);
    }

    private static readonly string[] AnyCalm = { InstallProgressText.Calm(false, Brand), InstallProgressText.Calm(true, Brand) };

    // #614: a failed run shows the error and what is true after it, never the
    // note of a running install as well.
    [Theory]
    [InlineData("failure-before-changes.ndjson")]
    [InlineData("failure-before-arm.ndjson")]
    [InlineData("failure-at-arm.ndjson")]
    [InlineData("failure-after-arm.ndjson")]
    [InlineData("failure-at-finish.ndjson")]
    public void AFailureDropsTheNoteOfARunningInstall(string stream)
    {
        var progress = Run(stream);
        Assert.False(progress.Done);
        Assert.Equal("public synthetic step failure", progress.Error);
        var notes = InstallProgressText.Notes(progress, "", Brand);
        Assert.Equal(InstallProgressText.ErrorLine(progress.Error!), notes[0]);
        Assert.Equal(2, notes.Count);
        Assert.DoesNotContain(notes, note => AnyCalm.Contains(note));
    }

    // "Nothing outside the installation folder was changed" shows only when
    // the engine reported no change to this PC.
    [Theory]
    [InlineData("failure-before-changes.ndjson", true)]
    [InlineData("failure-before-arm.ndjson", false)]
    [InlineData("failure-at-arm.ndjson", false)]
    [InlineData("failure-after-arm.ndjson", false)]
    [InlineData("failure-at-finish.ndjson", false)]
    public void OnlyAFailureBeforeAnyChangeSaysNothingChanged(string stream, bool nothingChanged)
    {
        var progress = Run(stream);
        Assert.Equal(nothingChanged, InstallProgressText.Notes(progress, "", Brand).Contains(InstallProgressText.NothingOutsideChanged));
    }

    // Each change alone ends the claim, whatever step the failure is in.
    [Theory]
    [InlineData("Checking your PC", "disk")]
    [InlineData("Preparing Windows", "power")]
    [InlineData("Making room for Linux", "disk")]
    [InlineData("Getting Linux prepared", "startup-files")]
    [InlineData("Making Linux bootable on your machine", "startup-entry")]
    [InlineData("Finishing up", "apps-entry")]
    [InlineData("Getting Linux prepared", "a change from a newer engine")]
    public void EachReportedChangeEndsTheClaimThatNothingChanged(string step, string change)
    {
        Assert.Contains(InstallProgressText.NothingOutsideChanged, FailedAt(step));
        Assert.DoesNotContain(InstallProgressText.NothingOutsideChanged, FailedAt(step, change));
    }

    private static IReadOnlyList<string> FailedAt(string step, params string[] changes)
    {
        var progress = new InstallProgress(Catalogue());
        progress.Apply(new ProgressEvent { Step = step, PhaseId = step });
        foreach (string change in changes) progress.Apply(new ProgressEvent { Step = step, PhaseId = step, HostChanges = [change] });
        progress.Apply(new ProgressEvent { Step = "error", Error = "failed" });
        return InstallProgressText.Notes(progress, "", Brand);
    }

    // The disk or the startup files can be half changed, and nobody observed
    // the files after that. Only the power settings and the entry in the
    // list of apps leave them alone for sure.
    [Theory]
    [InlineData(true, "power")]
    [InlineData(true, "apps-entry", "power")]
    [InlineData(false, "disk")]
    [InlineData(false, "apps-entry", "power", "disk")]
    [InlineData(false, "startup-files")]
    [InlineData(false, "startup-entry")]
    [InlineData(false, "a change from a newer engine")]
    public void NoTextClaimsUnharmedFilesAfterAChangeThatMayBePartial(bool claimed, params string[] changes) =>
        Assert.Equal(claimed, FailedAt("Downloading Linux", changes).Any(note => note.Contains(InstallProgressText.FilesUnharmed) || note.Contains(InstallProgressText.NothingOutsideChanged)));

    // Each change has words of its own, and a failure names exactly the
    // changes that the engine reported.
    [Fact]
    public void AFailureNamesEveryReportedChange()
    {
        string[] changes = ["disk", "power", "startup-files", "startup-entry", "apps-entry", "a change from a newer engine"];
        Assert.Equal(changes.Length, changes.Select(change => FailedAt("Finishing up", change)[1]).Distinct().Count());
        Assert.Equal(new[] { "apps-entry", "power", "startup-files", "startup-entry" }, Run("failure-at-arm.ndjson").HostChanges);
        Assert.False(Run("failure-at-arm.ndjson").PastArm);
        foreach (string stream in new[] { "failure-before-arm.ndjson", "failure-at-arm.ndjson", "failure-at-finish.ndjson" })
        {
            var progress = Run(stream);
            string calm = InstallProgressText.Notes(progress, "", Brand)[1];
            Assert.Equal(changes.Where(progress.HostChanges.Contains), changes.Where(change => calm.Contains(InstallProgressText.ChangeLabel(change))));
        }
    }

    // The engine's failure event carries percent 0. The bar stays where the
    // install stopped.
    [Theory]
    [InlineData("failure-before-changes.ndjson")]
    [InlineData("failure-before-arm.ndjson")]
    [InlineData("failure-at-arm.ndjson")]
    [InlineData("failure-after-arm.ndjson")]
    [InlineData("failure-at-finish.ndjson")]
    public void AFailureKeepsThePercentOfTheStepThatStopped(string stream)
    {
        double reached = Replay(stream).Last(update => string.IsNullOrEmpty(update.Error)).Percent;
        Assert.True(reached > 0);
        Assert.Equal(reached, Run(stream).Percent);
    }

    [Fact]
    public void AFailureNamesTheStepThatStopped()
    {
        var progress = Run("failure-before-arm.ndjson");
        Assert.Equal("Downloading Linux", progress.LastStepLabel);
        Assert.Contains("Downloading Linux", InstallProgressText.FailedStep(progress));
        Assert.Equal(InstallStepState.Error, progress.Steps.Single(step => step.Id == "Downloading Linux").State);
        Assert.NotEqual(InstallProgressText.Title(Brand), InstallProgressText.FailedTitle(Brand));
        Assert.Contains(Brand.Name, InstallProgressText.FailedTitle(Brand));
        // A failure before the first step has no step to name.
        var early = new InstallProgress(Catalogue());
        early.Apply(new ProgressEvent { Step = "error", Error = "failed" });
        Assert.Equal("", early.LastStepLabel);
        Assert.False(string.IsNullOrWhiteSpace(InstallProgressText.FailedStep(early)));
    }

    // The step list marks the step that failed, and only that one, where a
    // person can see it: a completed step must not look the same.
    [Theory]
    [InlineData("failure-before-changes.ndjson", 1)]
    [InlineData("failure-before-arm.ndjson", 1)]
    [InlineData("failure-at-arm.ndjson", 1)]
    [InlineData("failure-after-arm.ndjson", 1)]
    [InlineData("failure-at-finish.ndjson", 1)]
    [InlineData("success.ndjson", 0)]
    public void OnlyTheFailedStepIsMarkedInTheStepList(string stream, int failed)
    {
        var steps = Run(stream).Steps;
        Assert.All(steps, step => Assert.Contains(step.Label, InstallProgressText.StepLine(step)));
        var marked = steps.Where(step => InstallProgressText.StepLine(step) != step.Label).ToArray();
        Assert.Equal(failed, marked.Length);
        Assert.All(marked, step => Assert.Equal(InstallStepState.Error, step.State));
    }

    // A cancel that did not finish fails without an error event: the reason
    // shows, with no claim about what the engine did.
    [Fact]
    public void AFailureWithoutAnErrorEventShowsOnlyItsReason()
    {
        var progress = Run("success.ndjson", update => update.PhaseId == "Downloading Linux");
        Assert.Equal(new[] { InstallProgressText.ErrorLine("reason") }, InstallProgressText.Notes(progress, "", Brand, failure: "reason"));
    }

    [Fact]
    public void HardwareWarningsPersistAfterThePipelineAdvances()
    {
        var progress = new InstallProgress(Catalogue());
        progress.Apply(new ProgressEvent
        {
            Step = "Downloading your Linux system",
            Warnings = ["NVIDIA will use nouveau after restart."]
        });
        progress.Apply(new ProgressEvent { Step = "Preparing the startup menu" });
        Assert.Contains("Hardware compatibility warning: NVIDIA will use nouveau after restart.",
            InstallProgressText.Notes(progress, "", Brand));
    }

    [Fact]
    public void PercentIsBoundedAndADoneRunIgnoresLaterEvents()
    {
        var progress = new InstallProgress(Catalogue());
        progress.Apply(new ProgressEvent { Step = "Checking your PC", PhaseId = "Checking your PC", Percent = 250 });
        Assert.Equal(100, progress.Percent);
        progress.Apply(new ProgressEvent { Step = "Checking your PC", Percent = double.NaN });
        Assert.Equal(100, progress.Percent);
        progress.Apply(new ProgressEvent { Step = "done", Percent = 100, Done = true });
        progress.Apply(new ProgressEvent { Step = "error", Error = "late" });
        Assert.True(progress.Done);
        Assert.Null(progress.Error);
    }
}
