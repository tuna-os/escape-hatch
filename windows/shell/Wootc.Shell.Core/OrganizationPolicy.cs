using Wootc.Shell.Engine;
using System.Text.Json;
using System.Text.RegularExpressions;
using Wootc.Shell.Core.MediaWriter;

namespace Wootc.Shell.Core;

// Where the machine policy is read from. Windows reads the registry key
// HKLM\SOFTWARE\Policies\<policyKey>; tests read a dictionary. The shell reads
// it only to present choices; the engine enforces the same policy on its own.
public interface IPolicySource
{
    // A value of the policy key ("" subkey) or of one of its subkeys, as the
    // registry returns it (REG_DWORD int, REG_SZ string); null when absent.
    object? Value(string subkey, string name);
    // Every value of a subkey, in any order; empty when the subkey is absent.
    IReadOnlyList<object> Values(string subkey);
}

// The machine policy the shell presents. Absent values, and values of the
// wrong type, leave that policy unset, as the engine's reader does.
public sealed partial record OrganizationPolicy(bool DisableMigrate, bool DisableWriteMedia, IReadOnlyList<string> AllowedImages,
    string DefaultImage, int? DiskSizeGb, bool ManagedInstall)
{
    public const string DefaultPolicyKey = "wootc";
    public const string AllowedImagesKey = "AllowedImages";
    public const string ManagedInstallKey = "ManagedInstall";
    // The engine's root-disk range; a fixed size outside it is ignored.
    public const int MinimumDiskSizeGb = 20;
    public const int MaximumDiskSizeGb = 2048;

    public static readonly OrganizationPolicy None = new(false, false, Array.Empty<string>(), "", null, false);

    // Any policy is set: the window shows that an organization manages it.
    public bool IsManaged => DisableMigrate || DisableWriteMedia || AllowedImages.Count != 0 ||
        DefaultImage.Length != 0 || DiskSizeGb is not null || ManagedInstall;

    public static string RegistryPath(string policyKey) => $@"SOFTWARE\Policies\{policyKey}";

    public static OrganizationPolicy Read(IPolicySource source)
    {
        // Any nonzero REG_DWORD turns a switch on.
        bool Switch(string subkey, string name) => source.Value(subkey, name) is int value && value != 0;
        string Text(string name) => source.Value("", name) is string value ? value.Trim() : "";
        var allowed = source.Values(AllowedImagesKey).OfType<string>().Select(value => value.Trim())
            .Where(value => value.Length != 0).Distinct(StringComparer.Ordinal).ToArray();
        int? diskSize = source.Value("", "DiskSizeGB") is int size && size is >= MinimumDiskSizeGb and <= MaximumDiskSizeGb ? size : null;
        return new(Switch("", "DisableMigrate"), Switch("", "DisableWriteMedia"), Array.AsReadOnly(allowed),
            Text("DefaultImage"), diskSize, Switch(ManagedInstallKey, "Enabled"));
    }

    // The policy key of the bundled brand.json: its "policyKey", or "wootc"
    // when the brand names none. A malformed key is a broken brand.
    public static string PolicyKey(string brandJson)
    {
        using var document = JsonDocument.Parse(brandJson);
        if (!document.RootElement.TryGetProperty("policyKey", out var property) || property.ValueKind == JsonValueKind.Null)
            return DefaultPolicyKey;
        string key = property.ValueKind == JsonValueKind.String ? property.GetString()! : throw new InvalidDataException("Brand policyKey is not a string");
        if (key.Length == 0) return DefaultPolicyKey;
        if (!PolicyKeyPattern().IsMatch(key)) throw new InvalidDataException("Brand policyKey is not a registry key path under SOFTWARE\\Policies");
        return key;
    }

    [GeneratedRegex(@"\A[A-Za-z0-9._-]+(\\[A-Za-z0-9._-]+)*\z")]
    private static partial Regex PolicyKeyPattern();
}

public enum ShellMode { Migrate, Write, TurnedOff }

// Which modes the window offers, which one it opens on, and the launch link
// it may open. Each action answers to its own policy: DisableWriteMedia
// refuses a build link (and a malformed one, which has no action to name),
// DisableMigrate refuses a migrate link. A refused link selects nothing.
public sealed record ModeDecision(bool MigrateAvailable, bool WriteAvailable, ShellMode Initial, LaunchParse? Launch, string LinkRefusal)
{
    public static ModeDecision Decide(OrganizationPolicy policy, LaunchParse? launch)
    {
        bool migrate = !policy.DisableMigrate, write = !policy.DisableWriteMedia;
        // A migrate link answers to DisableMigrate; anything else answers to
        // DisableWriteMedia, as before.
        bool refused = launch is not null && (launch.Migrate is not null ? !migrate : !write);
        string refusal = refused ? PolicyText.LinkRefused : "";
        if (refused) launch = null;
        var initial = !migrate && !write ? ShellMode.TurnedOff
            : launch?.Migrate is not null ? ShellMode.Migrate
            : !migrate || launch?.Request is not null ? ShellMode.Write
            : ShellMode.Migrate;
        return new(migrate, write, initial, launch, refusal);
    }
}

// What a limited choice of systems leaves out. Each is "" when allowed, else
// the message that refuses a link to such a system. AllowedImages limits both.
// Bootables is the list and its links: a brand with its own catalog has none.
// Systems is the other systems, which the list does not have: a brand that
// hides the custom image field has none.
public sealed record ChoiceRefusals(string Bootables, string Systems)
{
    public static ChoiceRefusals For(OrganizationPolicy policy, Branding brand)
    {
        bool limited = policy.AllowedImages.Count != 0;
        return new(limited || !BrandIdentity.IsVendorNeutral(brand) ? PolicyText.BootablesRefused : "",
            limited || brand.HideCustomImage ? PolicyText.BootablesRefused : "");
    }
}

public static class PolicyText
{
    public const string TurnedOff = "Turned off by your organization.";
    public const string Managed = "Managed by your organization.";
    public const string LinkRefused = "This link cannot be opened. " + TurnedOff;
    // A Bootables link names a system that neither TunaOS nor the
    // organization chose, so it is refused where the choice is limited.
    public const string BootablesRefused = "This link cannot be opened. This app offers only the systems that your organization or the app's publisher chose.";

    public static string AppTurnedOff(string productName) =>
        $"Your organization turned off {productName} on this PC. Ask your IT team for help.";

    public static string FixedDiskSize(int sizeGb) => $"Your organization set the Linux disk size to {sizeGb} GB.";

    public static string FixedDiskSizeTooLarge(string drive, long freeGb, string keptFree, int sizeGb) =>
        $"{drive}: has {freeGb} GB free, and {keptFree} has to stay free beside the Linux disk. Your organization set {sizeGb} GB for Linux, so free up space first.";
}
