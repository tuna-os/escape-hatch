using System.Text.Json;
using System.Text.Json.Nodes;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// The preflight result of the Windows app (catalog/schema/preflight.v1.schema.json,
// docs/adr/0003). Report only: nothing in the app reads the verdict. A check
// that the shell cannot read is "unknown", never "pass".
public static class PreflightResult
{
    public const string FileName = "preflight.json";

    public const string PowerLoss =
        "Do not turn the PC off while the installation screen shows. If the power is lost, restart the PC. " +
        "If Linux does not start, Windows stays in the boot menu: choose Windows Boot Manager, then follow the saved recovery steps.";

    private const string Unreadable = "The app cannot read this before the install starts.";
    private const string UnreadableAlternative = "Try it from a USB stick first, which changes nothing on this PC.";
    private const string NoGrant = "The install engine gave no answer about this PC yet.";

    // Every check of a "ready" result, in the order of the schema.
    public static readonly IReadOnlyList<string> RequiredChecks = new[]
    {
        "esp-space", "disk-space", "encryption", "secure-boot", "architecture", "ram", "network", "wifi", "gpu",
    };

    private static JsonObject Check(string id, string status, string? reason = null, string? alternativeAction = null, string? alternativeText = null, bool? acknowledged = null)
    {
        var check = new JsonObject { ["id"] = id, ["status"] = status };
        if (reason is not null) check["reason"] = reason;
        if (alternativeAction is not null) check["alternative"] = new JsonObject { ["action"] = alternativeAction, ["text"] = alternativeText };
        if (acknowledged is { } flag) check["acknowledged"] = flag;
        return check;
    }

    private static JsonObject Unknown(string id, string reason, bool? acknowledged = null) =>
        Check(id, "unknown", reason, "usb-try", UnreadableAlternative, acknowledged);

    public static JsonObject Build(Branding brand, NativeInstallGrant? grant, bool newVolume, BackupAnswer backup)
    {
        var checks = new JsonArray();
        foreach (string id in RequiredChecks)
        {
            if (grant is null || id is not ("encryption" or "secure-boot" or "gpu")) { checks.Add(Unknown(id, grant is null ? NoGrant : Unreadable)); continue; }
            checks.Add(id switch
            {
                "encryption" when grant.BitLockerOn =>
                    Check(id, "warn", string.IsNullOrEmpty(grant.WindowsDriveClosed) ? InstallDisclosure.BitLockerRecoveryKey : grant.WindowsDriveClosed),
                "encryption" => Check(id, "pass"),
                "secure-boot" when grant.SecureBootChainWarning.Length != 0 => Check(id, "warn", grant.SecureBootChainWarning),
                "secure-boot" => Unknown(id, "The install engine did not report whether Secure Boot was checked."),
                _ when grant.GraphicsWarnings.Count != 0 => Check(id, "warn", string.Join(" ", grant.GraphicsWarnings)),
                _ => Unknown(id, "The install engine reported no graphics card result.", acknowledged: false),
            });
        }
        if (grant is not null)
        {
            bool state = grant.FastStartupOn || grant.ProfileWarnings.Count != 0;
            var reasons = new List<string>();
            if (grant.FastStartupOn) reasons.Add(InstallDisclosure.FastStartup(brand));
            reasons.AddRange(grant.ProfileWarnings);
            checks.Add(state ? Check("system-state", "warn", string.Join(" ", reasons)) : Check("system-state", "pass"));
        }

        var backupObject = backup.ToPreflight();

        bool replace = grant?.ReplaceWindows == true;
        return new JsonObject
        {
            ["schemaVersion"] = 1,
            ["platform"] = "windows",
            ["checks"] = checks,
            ["backup"] = backupObject,
            ["summary"] = new JsonObject
            {
                ["willChange"] = new JsonArray(InstallDisclosure.DataSafety(brand, replace, newVolume)),
                ["kept"] = new JsonArray(InstallProgressText.Calm(false, brand)),
                ["goBack"] = new JsonArray(MigrateFlow.WayBack(brand, grant?.SwitchKeep == true)),
                ["powerLoss"] = PowerLoss,
            },
            ["verdict"] = Verdict(checks, backupObject),
        };
    }

    // "blocked" for a block, an unknown check (a Wi-Fi or GPU one only when the
    // person acknowledged it) or no backup answer.
    public static string Verdict(JsonArray checks, JsonObject backup) =>
        (string?)backup["state"] == "not-answered" || checks.OfType<JsonObject>().Any(check =>
            (string?)check["status"] is "block" || (string?)check["status"] is "unknown" &&
            !((string?)check["id"] is "wifi" or "gpu" && (bool?)check["acknowledged"] == true))
            ? "blocked" : "ready";

    // A failure to write is reported to failed and never stops the install.
    public static bool TryWrite(string folder, JsonObject result, Action<Exception> failed)
    {
        try
        {
            Directory.CreateDirectory(folder);
            File.WriteAllText(Path.Combine(folder, FileName), result.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
            return true;
        }
        catch (Exception exception)
        {
            failed(exception);
            return false;
        }
    }
}
