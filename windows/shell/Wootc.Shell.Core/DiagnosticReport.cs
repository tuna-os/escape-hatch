using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using Wootc.Shell.Core.MediaWriter;
using Wootc.Shell.Engine;

namespace Wootc.Shell.Core;

// Where and on what the app runs. Current() reads this computer; a test gives
// its own values. User and Computer are learned by Scrub (null = read them
// from this computer). Known holds other names to remove wherever they
// appear, such as the Linux account and computer name the person chose.
public sealed record DiagnosticEnvironment(string AppVersion, string OsVersion, string Architecture, string? User = null, string? Computer = null, IReadOnlyList<string?>? Known = null)
{
    public static DiagnosticEnvironment Current(params string?[] known) => new(
        System.Reflection.Assembly.GetEntryAssembly()?.GetName().Version?.ToString(3) ?? "unknown",
        System.Environment.OSVersion.Version.ToString(3),
        RuntimeInformation.OSArchitecture.ToString(),
        Known: known);
}

// The diagnostic report (#1136): one text that the person previews, saves and
// attaches to a public GitHub issue. Nothing is sent from here and no UI is
// used. The whole text is scrubbed, with the rules of the repair bundle
// (windows/app/bundle_scrub.go) and of the Linux report
// (linux/tunaos_media_writer/diagnostics.py). When in doubt it removes too much.
public sealed record DiagnosticReport(string Text)
{
    public const string FileName = "escape-hatch-report.txt";
    public const string Redacted = "<redacted>";
    public const string NotRun = "not-run";

    public const string ModeMove = "move";
    public const string ModeMaintenance = "maintenance";
    public const string ModeWriteUsb = "write-usb";

    private const int DetailLimit = 60;

    // The report of an install that stopped.
    public static DiagnosticReport ForInstall(DiagnosticEnvironment env, InstallGate gate, Branding brand, ConfigurationImage? image = null)
    {
        ArgumentNullException.ThrowIfNull(env);
        ArgumentNullException.ThrowIfNull(gate);
        ArgumentNullException.ThrowIfNull(brand);
        var progress = gate.Progress;
        var grant = gate.Grant;
        var lines = Head(env, ModeMove);
        lines.Add($"System: {BrandIdentity.SystemName(brand, image)}");
        lines.Add($"Install state: {gate.State}");
        lines.Add($"Step reached: {(progress is null ? NotRun : Or(progress.LastStepLabel, progress.StepLabel))}");
        lines.Add($"Phase id: {(progress is null ? NotRun : Or(progress.Step, "none"))}");
        lines.Add($"Progress: {(progress is null ? NotRun : $"{progress.Percent:0}%")}");
        lines.Add($"Preflight: {(grant is null ? (gate.State == InstallGateState.Refused ? "refused" : NotRun) : "passed")}");
        lines.Add($"Preflight reason: {Or(gate.Reason, "none")}");
        if (grant is not null)
        {
            lines.Add($"Grant storage drive: {Or(grant.StorageDrive, "none")}");
            lines.Add($"Grant disk size GB: {grant.DiskSizeGB}");
            lines.Add($"Grant encryption: {Or(grant.Encryption, "none")}");
            lines.Add($"Grant BitLocker on: {Yes(grant.BitLockerOn)}");
            lines.Add($"Grant fast startup on: {Yes(grant.FastStartupOn)}");
            lines.Add($"Grant replace Windows: {Yes(grant.ReplaceWindows)}");
            lines.Add($"Grant switch and keep: {Yes(grant.SwitchKeep)}");
            lines.Add($"Grant Secure Boot warning: {Yes(grant.SecureBootChainWarning.Length != 0)}");
        }
        lines.Add($"Error: {Or(progress?.Error, "none")}");
        lines.Add($"Host changes: {(progress is null ? NotRun : Join(progress.HostChanges))}");
        var details = new List<string>();
        if (progress is not null)
        {
            details.AddRange(progress.HardwareWarnings);
            details.AddRange(progress.Warnings);
            if (progress.Message.Length != 0) details.Add(progress.Message);
        }
        if (grant is not null) details.AddRange(grant.GraphicsWarnings);
        return Build(env, lines, details);
    }

    // The report of a stopped installation or a failed action, found at startup.
    public static DiagnosticReport ForMaintenance(DiagnosticEnvironment env, StartupRoute route, StartupSnapshot? snapshot, MaintenanceGate? gate, Branding brand)
    {
        ArgumentNullException.ThrowIfNull(env);
        ArgumentNullException.ThrowIfNull(brand);
        var lines = Head(env, ModeMaintenance);
        var run = snapshot?.LastRun;
        var verdict = snapshot?.Recovery;
        var summary = snapshot?.InstallRecovery;
        string stepId = Or(verdict?.PhaseId, Or(run?.PhaseId, Or(run?.Phase, Or(summary?.StoppedAtStep, ""))));
        lines.Add($"Route: {route}");
        lines.Add($"System: {BrandIdentity.SystemName(brand, null)}");
        lines.Add($"Step reached: {(stepId.Length == 0 ? NotRun : Or(StepLabels.Find(stepId), stepId))}");
        lines.Add($"Phase id: {Or(stepId, "none")}");
        lines.Add($"Last run state: {Or(run?.State, NotRun)}");
        lines.Add($"Last run error: {Or(run?.Error, "none")}");
        lines.Add($"Install started: {(snapshot is null ? NotRun : Yes(snapshot.Status.Running || snapshot.Status.Done || snapshot.Status.Existing))}");
        lines.Add($"Recovery verdict: {Or(verdict?.Verdict, NotRun)}");
        lines.Add($"Recovery class: {Or(summary?.Class, NotRun)}");
        lines.Add($"Recovery cause: {Or(summary?.Cause, "none")}");
        lines.Add($"Action: {Or(gate?.LastAction, "none")}");
        lines.Add($"Action state: {(gate is null ? NotRun : gate.State.ToString())}");
        lines.Add($"Action reason: {Or(gate?.Reason, "none")}");
        var boot = gate?.Boot;
        lines.Add($"Boot check: {(boot is null ? NotRun : boot.BootState)}");
        if (boot is not null)
        {
            lines.Add($"Boot ownership: {Or(boot.Ownership, "none")}");
            lines.Add($"Boot recommended: {Or(boot.Recommended, "none")}");
        }
        var details = new List<string>();
        if (snapshot?.Status.Error is { Length: > 0 } status) details.Add(status);
        if (verdict is not null)
        {
            if (verdict.Message.Length != 0) details.Add(verdict.Message);
            if (!string.IsNullOrEmpty(verdict.Details)) details.Add(verdict.Details);
            if (verdict.LogTail is not null) details.AddRange(verdict.LogTail);
        }
        if (boot is not null)
        {
            if (boot.Findings is not null) details.AddRange(boot.Findings);
            if (boot.Refusals is not null) details.AddRange(boot.Refusals);
        }
        return Build(env, lines, details);
    }

    // The report of a USB writer that could not read its catalog or write the stick.
    public static DiagnosticReport ForWriter(DiagnosticEnvironment env, MediaWriterFlow flow)
    {
        ArgumentNullException.ThrowIfNull(env);
        ArgumentNullException.ThrowIfNull(flow);
        var lines = Head(env, ModeWriteUsb);
        var outcome = flow.Outcome;
        lines.Add($"Screen: {flow.Screen}");
        lines.Add($"Stage: {flow.Stage}");
        lines.Add($"Phase: {Or(flow.Phase, "none")}");
        lines.Add($"Image: {WriterImageLine(flow.SelectedImage)}");
        lines.Add($"Outcome: {(outcome is null ? NotRun : outcome.Kind.ToString())}");
        lines.Add($"Error kind: {Or(outcome?.ErrorKind, "none")}");
        lines.Add($"Exit code: {(outcome?.ExitCode is { } code ? code.ToString() : "none")}");
        lines.Add($"Error: {Or(outcome?.Message, "none")}");
        lines.Add($"Catalog problem: {Or(flow.Problem, "none")}");
        // The helper's error, its log and the app's own messages name the
        // image that the person typed, so Scrub must learn its names.
        var own = OwnImageNames(flow);
        return Build(own.Count == 0 ? env : env with { Known = [.. env.Known ?? [], .. own] }, lines, flow.Details);
    }

    // The names in the images that the person typed (Use Your Own Image) and
    // the repositories that they named as the signer: each whole, and each
    // part of the path. A registry path is not a secret to Scrub. The images
    // of the signed catalog and Bootables are not the person's.
    private static List<string> OwnImageNames(MediaWriterFlow flow)
    {
        var names = new List<string>();
        IEnumerable<WriterImage?> candidates = flow.Images;
        foreach (var image in candidates.Append(flow.SelectedImage))
        {
            if (image is not { Bootables: { Typed: true } typed }) continue;
            string reference = typed.Image;
            names.Add(reference);
            names.Add(image.Label);
            // Without the tag or the digest, as a message may name it.
            int cut = reference.IndexOfAny(['@', ':']);
            string untagged = cut > 0 ? reference[..cut] : reference;
            names.Add(untagged);
            int slash = untagged.IndexOf('/');
            if (slash >= 0) names.Add(untagged[(slash + 1)..]);
            names.AddRange(Parts(untagged));
            string repository = CustomImage.SignerRepository(typed.Signer);
            names.Add(typed.Signer);
            names.Add(repository);
            names.Add(typed.SignedBy);
            names.AddRange(Parts(repository));
            int at = typed.Signer.IndexOf('@');
            // The branch is a name of the person's too, unless it is the usual one.
            if (at >= 0 && typed.Signer[(at + 1)..] is { Length: > 2 } branch && branch is not ("main" or "master")) names.Add(branch);
        }
        return names.Where(name => !string.IsNullOrWhiteSpace(name)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
    }

    // A path part of three characters or more: a shorter one would take the
    // same letters out of every word of the report.
    private static IEnumerable<string> Parts(string path) => path.Split('/').Where(part => part.Length > 2);

    // An own image is named by the person, so its name never goes in the report.
    private static string WriterImageLine(WriterImage? image) =>
        image is null ? NotRun
        : image.Target.Edition == "custom" || image.TargetId.StartsWith("image:", StringComparison.Ordinal) ? "own image (name not shown)"
        : Or(image.Label, NotRun);

    private static List<string> Head(DiagnosticEnvironment env, string mode) =>
    [
        "Escape Hatch diagnostic report",
        $"Version: {env.AppVersion}",
        $"Windows: {env.OsVersion} {env.Architecture}",
        $"Mode: {mode}",
    ];

    private static DiagnosticReport Build(DiagnosticEnvironment env, List<string> lines, IEnumerable<string> details)
    {
        var text = new StringBuilder(string.Join("\n", lines)).Append("\n\n--- Details ---\n");
        foreach (string line in details.Where(line => line.Length != 0).TakeLast(DetailLimit)) text.Append(line).Append('\n');
        return new DiagnosticReport(Scrub(text.ToString(), env.User, env.Computer, env.Known));
    }

    private static string Or(string? value, string fallback) => string.IsNullOrEmpty(value) ? fallback : value;
    private static string Yes(bool value) => value ? "yes" : "no";
    private static string Join(IReadOnlyList<string> values) => values.Count == 0 ? "none" : string.Join("; ", values);

    // Names whose value is removed, in text and in JSON. A secret or account
    // value may hold spaces. A host name is one word.
    private const string SecretWords =
        @"(?:password|passwd|passphrase|pwd|psk|secret|token|api[_-]?key|private[_-]?key|access[_-]?key|" +
        @"authorization|key ?material|key content|recovery[ _-]?(?:key|password)|personsid|ssid(?: name| \d+)?|all user profile|" +
        @"cookie|sess(?:ion)?[_-]?id|(?<![a-z])sid|" +
        @"(?<![a-z])(?:serial(?:[ _-]?number)?|wwn|ident)s?)" +
        @"(?:[_-]?(?:hash|access[_-]?key|key|id|value))*";
    private const string AccountWords = @"(?:user[ _-]?name|full[ _-]?name)";
    private const string HostWords = @"(?:host|computer)[ _-]?name";
    // What stands between a name and its value, also in escaped JSON.
    private const string ValueSep = @"(?:\\*[""'])?[ \t]*[:=][ \t]*";

    private const RegexOptions Options = RegexOptions.CultureInvariant;

    // Replaced in this order: key blocks before anything can change their
    // markers, a Bearer value before "Authorization:". An unquoted value can
    // hold any character, so the rest of the line goes.
    private static readonly (Regex Pattern, string With)[] Rules =
    [
        (new Regex(@"(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\z)", Options), Redacted),
        (new Regex(@"(?is)(<keyMaterial>).*?(</keyMaterial>|\z)", Options), "${1}" + Redacted + "${2}"),
        (new Regex(@"\b(bearer|basic) +[A-Za-z0-9._~+/=-]{8,}", Options | RegexOptions.IgnoreCase), "${1} " + Redacted),
        (new Regex(@"\$(?:1|2[abxy]?|5|6|7|y|gy|argon2(?:id|i|d))\$[^\s""':]+", Options), Redacted),
        (new Regex(@"\b\d{6}(?:-\d{6}){7}\b", Options), Redacted),
        (new Regex(@"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)", Options), Redacted),
        // The userinfo first: a password may hold ? # / or @, and the rules
        // for the query and the fragment would stop at it and leave a prefix.
        // It runs to the last @ of the word, so it may take too much, never too little.
        // Its marker holds < and >, so the next two rules must let a URL hold them.
        (new Regex(@"(://)\S+@", Options), "${1}" + Redacted + "@"),
        (new Regex(@"(?i)(\b[a-z][a-z0-9+.-]*://[^\s?#""']*)\?[^\s""'<>]*", Options), "${1}?" + Redacted),
        (new Regex(@"(?i)(\b[a-z][a-z0-9+.-]*://[^\s#""']*)#[^\s""'<>]*", Options), "${1}#" + Redacted),
        (new Regex(@"(?im)((?:^|[^\w-])--?[\w-]*(?:password|passwd|passphrase|secret|token|api-?key|private-key|access-key|psk)[ \t]+)[^\r\n]+", Options), "${1}" + Redacted),
        // The helper's device-changed error: identity "<serial>" != "<serial>".
        (new Regex(@"(?i)(\bidentity\s+)[^\r\n]+", Options), "${1}" + Redacted),
        (new Regex(@"(?i)((?:" + SecretWords + "|" + AccountWords + ")" + ValueSep + @")[^\r\n]+", Options), "${1}" + Redacted),
        (new Regex(@"\bS-1-(?:5-21|12-1)(?:-\d+)+", Options), Redacted),
        (new Regex(@"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b", Options), Redacted),
        (new Regex(@"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b", Options), Redacted),
        (new Regex(@"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.]*\d)", Options), Redacted),
        (new Regex(@"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.]*\d)", Options), Redacted),
        (new Regex(@"(?<![\w:])(?:(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}|(?:[0-9A-Fa-f]{1,4}:){1,6}:(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,5})?|::[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,5})(?![\w:])", Options), Redacted),
    ];

    // The lines of the deployer and the app that carry a name (the nameRules of
    // app/bundle_scrub.go). Group 2 is the name: removed there, and learned so
    // that it goes everywhere, with each word of it (a full name goes by its
    // parts). RedactOnly is for a line that also names system accounts, which
    // are not learned. Case matters for the deployer's lines: systemd-sysusers
    // writes "Creating user" for its own.
    private static readonly (Regex Pattern, bool RedactOnly)[] NameRules =
    [
        (new Regex(@"(?i)(account full name from windows: )([^\r\n]+)", Options), false),
        (new Regex(@"(creating user |no passwd entry for |the image has no wheel group; |new user: name=)([^\s,'<]+)", Options), false),
        (new Regex(@"(Hostname set to <)([^<>\r\n]+)", Options), false),
        (new Regex(@"(?i)(" + HostWords + ValueSep + @"(?:\\*[""'])?)([^\s""'\\,;<>]+)", Options), false),
        (new Regex(@"(?i)(" + AccountWords + ValueSep + @"(?:\\*[""'])?)([^""\\\r\n<>]+)", Options), false),
        // Quoted names. A single quote ends one only before a non-letter, so O'Brien stays whole.
        (new Regex(@"(?i)(\b(?:windows profile|linux account(?: name for)?|linux user|computer name) \\*')([^\r\n<]+?)\\*'(?:[^\p{L}\p{N}]|$)", Options), false),
        (new Regex(@"(?i)(\b(?:windows profile|linux account(?: name for)?|linux user|computer name) \\*"")([^""\r\n<]+?)\\*""", Options), false),
        (new Regex(@"(?i)(\b(?:user|account) \\*')([^\r\n<]+?)\\*'(?:[^\p{L}\p{N}]|$)", Options), true),
    ];

    private static readonly Regex Email = new(@"[\p{L}\p{N}_.%+'-]+@[\p{L}\p{N}.-]+\.\p{L}{2,}", Options);
    // getty@tty1.service is a systemd unit, not an address.
    private static readonly Regex Unit = new(@"\.(?:service|socket|target|timer|mount|device|slice|scope|path|swap)$", Options);
    // The folder after Users or home is an account name; a name can hold spaces.
    private static readonly Regex ProfilePath = new(@"(?i)([\\/]+(?:users|home)[\\/]+)([^\\/""<>|:*?\r\n\t]+)", Options);

    private static readonly HashSet<string> CommonNames = new(StringComparer.Ordinal)
    {
        "tunaos", "root", "system", "public", "default", "all users", "localhost", "winuser", Redacted,
    };

    // Removes secrets and personal data. user and computer are the names to
    // learn; when both are null the ones of this computer are used. known are
    // more names to remove wherever they appear.
    public static string Scrub(string text, string? user = null, string? computer = null, IEnumerable<string?>? known = null)
    {
        ArgumentNullException.ThrowIfNull(text);
        // A NUL would hide text from the rules and end a preview early.
        text = text.Replace("\0", "");
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        // The names of this computer are not the caller's choice: "root" stays readable.
        bool explicitNames = user is not null || computer is not null;
        if (!explicitNames)
        {
            user = System.Environment.UserName;
            computer = System.Environment.MachineName;
        }
        // A name the caller supplies may be one character long (a valid Linux user name).
        Learn(names, user, explicitNames);
        Learn(names, AccountPart(user), explicitNames);
        Learn(names, SanitizeUsername(user), explicitNames);
        Learn(names, computer, explicitNames);
        Learn(names, SanitizeHostname(computer), explicitNames);
        if (known is not null)
            foreach (string? name in known) Learn(names, name, supplied: true);
        foreach (var (pattern, redactOnly) in NameRules)
            if (!redactOnly)
                foreach (Match match in pattern.Matches(text))
                    Learn(names, match.Groups[2].Value);
        foreach (Match match in ProfilePath.Matches(text))
        {
            // The name stops at a slash, a quote or any other character a name cannot hold.
            Learn(names, match.Groups[2].Value);
        }

        foreach (var (pattern, with) in Rules) text = pattern.Replace(text, with);
        text = Email.Replace(text, match => Unit.IsMatch(match.Value) ? match.Value : Redacted);
        foreach (var (pattern, _) in NameRules) text = pattern.Replace(text, RedactName);
        text = ProfilePath.Replace(text, "${1}" + Redacted);
        if (names.Count == 0) return text;
        // Longest first: a full name goes before its parts.
        string alternatives = string.Join("|", names.OrderByDescending(name => name.Length).ThenBy(name => name, StringComparer.Ordinal).Select(Regex.Escape));
        var namePattern = new Regex(@"(?i)(^|[^\p{L}\p{N}])(?:" + alternatives + @")($|[^\p{L}\p{N}])", Options | RegexOptions.Multiline);
        // Twice: two matches that share a separator overlap.
        for (int pass = 0; pass < 2; pass++) text = namePattern.Replace(text, "${1}" + Redacted + "${2}");
        return text;
    }

    // Keeps what surrounds the name (group 2) and removes the name.
    private static string RedactName(Match match)
    {
        int start = match.Groups[2].Index - match.Index;
        return match.Value[..start] + Redacted + match.Value[(start + match.Groups[2].Length)..];
    }

    // The account part of a Windows user name: after the last \ or /, and
    // before the first @ unless that is the first character.
    private static string? AccountPart(string? name)
    {
        if (name is null) return null;
        name = name.Trim();
        int slash = name.LastIndexOfAny(['\\', '/']);
        if (slash >= 0) name = name[(slash + 1)..];
        int at = name.IndexOf('@');
        return at > 0 ? name[..at] : name;
    }

    // The Linux form of a Windows name, as the installer derives it
    // (sanitizeUsername and sanitizeHostname of app/app.go). The deployer logs this form.
    private static string? SanitizeUsername(string? name)
    {
        if (name is null) return null;
        string text = Collapse(AccountPart(name)!, keepUnderscore: true).Trim('-').TrimStart('0', '1', '2', '3', '4', '5', '6', '7', '8', '9', '-');
        return text.Length > 32 ? text[..32].Trim('-') : text;
    }

    private static string? SanitizeHostname(string? name)
    {
        if (name is null) return null;
        string text = Collapse(name.Trim(), keepUnderscore: false).Trim('-');
        return text.Length > 63 ? text[..63].Trim('-') : text;
    }

    // Lower case a-z and 0-9; separators become one hyphen, never a leading one.
    // Underscore is kept for a user name and is a separator in a host name.
    private static string Collapse(string name, bool keepUnderscore)
    {
        var text = new StringBuilder();
        foreach (char c in name.ToLowerInvariant())
        {
            if (c is >= 'a' and <= 'z' or >= '0' and <= '9' || (keepUnderscore && c == '_')) text.Append(c);
            else if ((c is '-' or ' ' or '.' || (!keepUnderscore && c == '_')) && text.Length != 0 && text[text.Length - 1] != '-') text.Append('-');
        }
        return text.ToString();
    }

    // Punctuation that ends a name in running text is not part of it.
    private static readonly char[] NameEdge = [' ', '\t', '\r', '\n', '"', '\'', '.', ',', ';', ':', '!', '?', '(', ')', '[', ']', '{', '}'];

    // A supplied name is the caller's own: it may be one character long or a
    // common word such as "default", a valid Linux user name. A name found in
    // log text must be two characters and not a common word.
    private static void Learn(HashSet<string> known, string? name, bool supplied = false)
    {
        if (name is null) return;
        name = name.Trim(NameEdge);
        if (name.Length < (supplied ? 1 : 2) || name == Redacted || (!supplied && CommonNames.Contains(name.ToLowerInvariant()))) return;
        known.Add(name);
        // A full name also goes by its parts.
        foreach (string word in name.Split(' ', StringSplitOptions.RemoveEmptyEntries))
        {
            string part = word.Trim(NameEdge);
            if (part.Length > 2 && part != name && !CommonNames.Contains(part.ToLowerInvariant())) known.Add(part);
        }
    }
}
