using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Wootc.Shell.Gallery;
using Xunit;

namespace Wootc.Shell.Tests;

// The screen gallery's fixture engine: each scene reaches its screen from
// recorded engine answers, nothing that would change a PC can run, and no
// shipped build contains it.
public sealed class GalleryEngineTests
{
    private static readonly string Fixtures = Path.Combine(AppContext.BaseDirectory, "Fixtures");
    private static readonly Branding Brand = new() { ProductName = "wootc", Name = "TunaOS" };

    private static async Task<GallerySessionView> Open(string scene, bool install = false)
    {
        var connector = new GalleryConnector(Fixtures, scene, TimeSpan.FromMilliseconds(1), TimeSpan.FromMilliseconds(1));
        var attempt = await connector.ConnectAsync(new ConnectRequest(Guid.NewGuid().ToString("N"), install), CancellationToken.None);
        Assert.Equal(ConnectionOutcome.Connected, attempt.Outcome);
        Assert.Equal(GalleryConnector.BrandId, connector.AuthenticatedBrandId);
        return new(connector, attempt.Session!);
    }

    private sealed record GallerySessionView(GalleryConnector Connector, IEngineSession Session);

    [Theory]
    [InlineData(GalleryScenes.Fresh, StartupRoute.Assessment)]
    [InlineData(GalleryScenes.Interrupted, StartupRoute.Interrupted)]
    [InlineData(GalleryScenes.Manage, StartupRoute.Manage)]
    [InlineData(GalleryScenes.Recovery, StartupRoute.Recovery)]
    [InlineData(GalleryScenes.InstallFailed, StartupRoute.Assessment)]
    public async Task EachSceneReachesItsScreenThroughTheStartupController(string scene, StartupRoute route)
    {
        var controller = new StartupController(Brand, new GalleryConnector(Fixtures, scene));
        await controller.RequestPermissionAsync();
        Assert.Equal(ConnectionState.Ready, controller.Connection);
        Assert.Equal(route, controller.Route);
        await controller.DisposeAsync();
    }

    // Fills in the form from the recorded configuration, confirms the install
    // and waits until the gate reaches the end state.
    private static async Task<InstallGate> InstallUntil(GallerySessionView opened, InstallGateState end)
    {
        var snapshot = await ((IConfigurationEngineSession)opened.Session).ReadConfigurationAsync(CancellationToken.None);
        var form = new ConsumerConfiguration(snapshot.BrandId);
        form.ApplyCatalogue(ConfigurationProjection.ToCatalogue(snapshot));
        form.SelectImage(form.Images.First(image => image.Admitted).Id);
        form.SelectStorage(snapshot.Storage[0].Id);
        form.Username = "gallery_user"; form.Password = form.PasswordConfirmation = "public gallery password";
        form.Hostname = "gallery-pc"; form.DiskSizeGb = 20; form.Encryption = "none";
        var (imageRef, drive) = form.PendingInstallSpace!.Value;
        form.ApplyInstallSpace(await ((IConfigurationEngineSession)opened.Session).ReadInstallSpaceAsync(imageRef, drive, CancellationToken.None));
        Assert.Equal("", form.FormProblem);
        var gate = new InstallGate(opened.Connector, snapshot.BrandId);
        await gate.PrepareAsync(form.CreateDraft());
        Assert.True(gate.CanInstall, gate.Reason);
        var ended = new TaskCompletionSource();
        gate.Changed += () => { if (gate.State == end) ended.TrySetResult(); };
        await gate.ConfirmAsync(snapshot.Steps);
        await ended.Task.WaitAsync(TimeSpan.FromSeconds(10));
        return gate;
    }

    // The screen gallery shows the "switch and keep" choice (#948), so that
    // a CI screenshot of the page can exist.
    [Fact]
    public async Task TheGalleryOffersTheSwitchKeepChoice()
    {
        var opened = await Open(GalleryScenes.Fresh, install: false);
        var snapshot = await ((IConfigurationEngineSession)opened.Session).ReadConfigurationAsync(CancellationToken.None);
        Assert.True(ConfigurationProjection.ToCatalogue(snapshot).SwitchKeepOffered);
    }

    [Fact]
    public async Task TheRecordedConfigurationMakesACompletePlanAndAnInstallOnlyReplaysItsStream()
    {
        var gate = await InstallUntil(await Open(GalleryScenes.Fresh, install: true), InstallGateState.Finished);
        Assert.True(gate.Progress!.Done);
        await Assert.ThrowsAsync<InvalidOperationException>(() => gate.RebootAsync());
        Assert.Equal(InstallGateState.Finished, gate.State);
    }

    [Fact]
    public async Task TheFailedInstallSceneStopsWithItsHostChangesAndBackLeavesIt()
    {
        var gate = await InstallUntil(await Open(GalleryScenes.InstallFailed, install: true), InstallGateState.Failed);
        Assert.True(gate.CanLeaveFailure);
        Assert.NotEmpty(gate.Progress!.HostChanges);
        await gate.LeaveFailureAsync();
        Assert.Equal(InstallGateState.Idle, gate.State);
        Assert.Null(gate.Progress);
    }

    // The engine's status agrees with the last event of the stream.
    [Theory]
    [InlineData(GalleryScenes.Fresh)]
    [InlineData(GalleryScenes.InstallFailed)]
    public async Task TheInstallStatusReportsTheRecordedEnd(string scene)
    {
        var session = (IInstallEngineSession)(await Open(scene, install: true)).Session;
        var ended = new TaskCompletionSource<ProgressEvent>();
        session.ProgressReceived += update => { if (update.Done || !string.IsNullOrEmpty(update.Error)) ended.TrySetResult(update); };
        await session.ConfirmInstallAsync(new NativeInstallGrant(), CancellationToken.None);
        var last = await ended.Task.WaitAsync(TimeSpan.FromSeconds(10));
        var status = await session.GetInstallStatusAsync(CancellationToken.None);
        Assert.False(status.Running);
        Assert.Equal(last.Done, status.Done);
        Assert.Equal(last.Error ?? "", status.Error ?? "");
        Assert.Equal(scene == GalleryScenes.InstallFailed, !string.IsNullOrEmpty(status.Error));
    }

    [Fact]
    public async Task NothingThatChangesAPCRuns()
    {
        var session = (await Open(GalleryScenes.Manage, install: true)).Session;
        var maintenance = (IMaintenanceEngineSession)session;
        Assert.True((await maintenance.ReadUninstallInfoAsync(CancellationToken.None)).Found);
        Assert.True((await maintenance.InspectBootAsync(CancellationToken.None)).CanRepairBoot);
        var grant = await maintenance.PrepareMaintenanceAsync(new NativeMaintenancePlan { Action = MaintenanceActions.Uninstall, DeleteRootDisk = true }, CancellationToken.None);
        Assert.True(grant.DeleteRootDisk);
        await Assert.ThrowsAsync<InvalidOperationException>(() => maintenance.ConfirmMaintenanceAsync(grant, CancellationToken.None));
        var vm = (IVMEngineSession)session;
        Assert.Equal("stopped", (await vm.ReadVMStatusAsync(CancellationToken.None)).Phase);
        await Assert.ThrowsAsync<InvalidOperationException>(() => vm.PrepareVMActionAsync(new NativeVMPlan { Action = VMActions.Boot }, CancellationToken.None));
        await Assert.ThrowsAsync<InvalidOperationException>(() => vm.ConfirmVMActionAsync(new NativeVMGrant(), CancellationToken.None));
        var install = (IInstallEngineSession)session;
        await Assert.ThrowsAsync<InvalidOperationException>(() => install.CancelInstallAsync(CancellationToken.None));
        await Assert.ThrowsAsync<InvalidOperationException>(() => install.RebootAsync(CancellationToken.None));
        Assert.Throws<ArgumentException>(() => new GalleryConnector(Fixtures, "real-engine"));
    }


    // The gallery's USB write goes to the end without a file or a disk.
    [Fact]
    public async Task TheRecordedUsbWriteFinishesAndWritesNoImage()
    {
        string cache = Path.Combine(Path.GetTempPath(), Path.GetRandomFileName());
        try
        {
            var writer = new MediaWriterFlow(new GalleryMediaHelper(TimeSpan.FromMilliseconds(1)), cache, "linux/amd64");
            await writer.LoadAsync();
            Assert.Equal(2, writer.Drives.Count);
            writer.SelectDrive(writer.Drives[0].Id);
            Assert.True(writer.OffersLeave);
            writer.Continue();
            Assert.False(writer.OffersLeave);
            await writer.WriteAsync();
            Assert.True(writer.OffersLeave);
            Assert.Equal(WriterScreen.Done, writer.Screen);
            Assert.Empty(Directory.GetFiles(cache));
        }
        finally { if (Directory.Exists(cache)) Directory.Delete(cache, true); }
    }
}
