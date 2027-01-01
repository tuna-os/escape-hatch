using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

public sealed record RestartGuideSection(string Id, string Heading, string Text);

public sealed record RestartGuideView(string Title, IReadOnlyList<RestartGuideSection> Sections);

// What the done screen says before Restart now. The facts are the deployer's:
// the install restart is a one-time boot entry; after it, the deployer arms
// one Linux start on a real PC (deploy.sh rearm_bootnext), but not in an
// observed run or with a MOK enrollment queued, so either system can come
// next; the first boot can hold Linux across its own restarts
// (wootc-boot-hold); the Linux startup menu has a Windows entry. With
// "switch and keep", Linux becomes the default after its first good start
// (MigrateFlow.WayBack). The blue screen has its own guide (MokGuide).
public static class RestartGuide
{
    public static RestartGuideView For(Branding brand, bool switchKeep = false) => new(
        "What happens when you restart",
        [
            new("RestartSee", "What you will see",
                "Your PC starts the installer by itself. A full screen shows the installation. Keep the PC plugged in and do not turn it off. " +
                "After the installation, the PC restarts again, into Linux or into Windows."),
            new("RestartWindows", "How to go back to Windows",
                (switchKeep
                    ? $"After its first good start, {brand.Name} is your default system. To use Windows, restart the PC and choose Windows in the startup menu or in your PC's boot menu. "
                    : "Windows stays your default system, so restart the PC. If a startup menu appears, choose Windows; it waits only a few seconds. ") +
                "During the first setup, Linux can restart and start Linux again."),
            new("RestartMissing", "If Linux does not appear",
                $"If Windows starts, open {brand.ProductName} and follow what it shows. " +
                "If the PC stops on a black or frozen screen, turn it off and on again. " +
                "If Windows does not start, open your PC's boot menu and choose Windows Boot Manager."),
        ]);
}
