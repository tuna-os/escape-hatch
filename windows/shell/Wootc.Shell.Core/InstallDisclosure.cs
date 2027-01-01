using System.Text.Json.Nodes;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// The answer to the backup question, as in the preflight result
// (catalog/schema/preflight.v1.schema.json, docs/adr/0003). A copy is
// recommended and never required.
public enum BackupState { NotAnswered, Confirmed, Waived }

// Where is the person's own word for the place of the copy. Opened is their
// statement that they opened a file from it.
public sealed record BackupAnswer(BackupState State, string Where = "", bool Opened = false)
{
    public const string Warning =
        "If the install goes wrong, this PC may not start, and you could lose the files on it. " +
        "A backup is highly recommended, but not required.";
    public static readonly IReadOnlyList<string> Checklist = new[]
    {
        "1. Copy what you cannot replace: documents, pictures, music, videos and other work, also in Downloads and on the desktop.",
        "2. Put the copy on another drive or another device, not on this PC's own disk.",
        "3. Open one file from the copy, not the original.",
    };
    public const string HaveChoice = "I have a copy";
    public const string WhereQuestion = "Where is the copy?";
    public const string OpenedStatement = "I opened a file from the copy";
    public const string WaiveChoice = "Continue without a backup";
    public const string Consequence = "If the install goes wrong, files that exist only on this PC may be lost for good.";

    public bool Answered => State == BackupState.Waived ||
        State == BackupState.Confirmed && !string.IsNullOrWhiteSpace(Where) && Opened;

    // The `backup` object of the preflight result. An incomplete copy is not
    // an answer.
    public JsonObject ToPreflight()
    {
        if (!Answered) return new() { ["state"] = "not-answered" };
        if (State == BackupState.Waived) return new() { ["state"] = "waived", ["consequence"] = Consequence };
        return new()
        {
            ["state"] = "confirmed",
            ["what"] = new JsonArray("Documents, pictures and other personal files"),
            ["where"] = Where.Trim(),
            ["verification"] = "The person says they opened a file from the copy.",
        };
    }
}

// The confirmation uses the legacy launchpad's own words
// (the removed Wails screens, #346), with its HTML emphasis removed.
public sealed record InstallDisclosure(string Heading, IReadOnlyList<string> Lines, string Action, string Cancel)
{
    // The box the person ticks before the confirm button works. Null when
    // the grant gives no recovery key warning.
    public string? RecoveryKeyConfirmation { get; init; }

    public bool CanConfirm(bool recoveryKeySaved, BackupAnswer backup) =>
        backup.Answered && (RecoveryKeyConfirmation is null || recoveryKeySaved);

    public static string InstallVerb(Branding brand) => string.IsNullOrWhiteSpace(brand.InstallVerb) ? "Install" : brand.InstallVerb;

    // The confirm button of the dialog and of the review page.
    public static string ActionLabel(Branding brand) => $"Restart and {InstallVerb(brand).ToLowerInvariant()}";

    // "Replace Windows" and a new drive both shrink C: and make partitions
    // (makeLinuxRoom, makeNewLinuxVolume). Neither deletes Windows or files.
    public static string DataSafety(Branding brand, bool replaceWindows = false, bool newVolume = false)
    {
        if (!replaceWindows && !newVolume)
            return $"Try Linux alongside Windows — no repartitioning, nothing deleted, and fully undoable. Pick a look, set a password, and {brand.ProductName} does the rest.";
        string made = (replaceWindows, newVolume) switch
        {
            (true, true) => "a new drive for Linux, and new partitions to use when you replace Windows",
            (true, false) => "new partitions to use when you replace Windows",
            _ => "a new drive for Linux",
        };
        return $"This choice changes the partitions of this PC. {brand.ProductName} makes drive C: smaller and makes {made}. " +
            "This step does not delete Windows or your files." +
            (replaceWindows ? " Linux removes Windows only later, if you choose that." : "");
    }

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
    // The grant does not say whether the plan makes a new drive; the caller
    // reads that from the drive the person chose.
    public static InstallDisclosure For(Branding brand, NativeInstallGrant grant, bool newVolume = false)
    {
        var lines = new List<string> { DataSafety(brand, grant.ReplaceWindows, newVolume) };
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
