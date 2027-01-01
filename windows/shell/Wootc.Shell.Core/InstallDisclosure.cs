using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// The confirmation uses the legacy launchpad's own words
// (the removed Wails screens, #346), with its HTML emphasis removed.
public sealed record InstallDisclosure(string Heading, IReadOnlyList<string> Lines, string Action, string Cancel)
{
    // The box the person ticks before the confirm button works. Null when
    // the grant gives no recovery key warning.
    public string? RecoveryKeyConfirmation { get; init; }

    public bool CanConfirm(bool recoveryKeySaved) => RecoveryKeyConfirmation is null || recoveryKeySaved;

    public static string InstallVerb(Branding brand) => string.IsNullOrWhiteSpace(brand.InstallVerb) ? "Install" : brand.InstallVerb;

    // The confirm button of the dialog and of the review page.
    public static string ActionLabel(Branding brand) => $"Restart and {InstallVerb(brand).ToLowerInvariant()}";

    public static string DataSafety(Branding brand) =>
        $"Try Linux alongside Windows — no repartitioning, nothing deleted, and fully undoable. Pick a look, set a password, and {brand.ProductName} does the rest.";

    public const string BitLockerRecoveryKey =
        "⚠ Before you continue: Make sure you have your BitLocker recovery key. " +
        "Your PC uses BitLocker to protect drive C:. If the migration encounters trouble, " +
        "you need that key to get back into Windows. You can find it at " +
        "Control Panel → BitLocker Drive Encryption → Back up recovery key, " +
        "or in your Microsoft account under Devices.";

    public static string FastStartup(Branding brand) =>
        "Windows Fast Startup keeps the disk half-asleep between boots, which would " +
        $"corrupt files shared with Linux. {brand.ProductName} turns it off during setup — startup may look " +
        "slightly different afterwards, and everything else is unaffected.";

    public const string SecureBootChainPrefix = "⚠ One check we could not make: ";

    // The engine's grant decides which disclosures apply; the shell does not
    // re-derive BitLocker, Fast Startup or Secure Boot facts on its own.
    public static InstallDisclosure For(Branding brand, NativeInstallGrant grant)
    {
        var lines = new List<string> { DataSafety(brand) };
        if (grant.SecureBootChainWarning.Length != 0) lines.Add(SecureBootChainPrefix + grant.SecureBootChainWarning);
        lines.AddRange(grant.GraphicsWarnings);
        bool keyWarning = grant.BitLockerOn && grant.BitLockerRecoveryKeyWarning;
        if (keyWarning) lines.Add(BitLockerRecoveryKey);
        // A standard-account install on a BitLocker C: gives Linux no key;
        // the sentence is the engine's, from its own record of the account.
        if (!string.IsNullOrEmpty(grant.WindowsDriveClosed)) lines.Add(grant.WindowsDriveClosed);
        if (grant.FastStartupOn) lines.Add(FastStartup(brand));
        lines.AddRange(grant.ProfileWarnings);
        foreach (var account in grant.ProfileAccounts)
            lines.Add($"Windows profile {account.WindowsDir} → Linux account {account.LinuxUser}.");
        return new($"{InstallVerb(brand)} {brand.Name}", lines, ActionLabel(brand), "Cancel")
        {
            RecoveryKeyConfirmation = keyWarning ? "I have saved my BitLocker recovery key" : null,
        };
    }
}
