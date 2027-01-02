using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// The four-part plain-language summary (docs/adr/0003): the install
// confirmation shows it and PreflightResult writes it, from the same texts.
public sealed record PreflightSummary(string WillChange, string Kept, string GoBack, string PowerLoss)
{
    private const string KeptWhenPartitionsChange = "Windows and your files stay on this PC.";

    public static PreflightSummary For(Branding brand, NativeInstallGrant? grant, bool newVolume)
    {
        bool replace = grant?.ReplaceWindows == true;
        return new PreflightSummary(
            InstallDisclosure.DataSafety(brand, replace, newVolume),
            replace || newVolume ? KeptWhenPartitionsChange : InstallProgressText.Calm(false, brand),
            MigrateFlow.WayBack(brand, grant?.SwitchKeep == true),
            PreflightResult.PowerLoss);
    }
}
