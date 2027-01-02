using System.Text.Json.Nodes;
using Wootc.Shell.Core;
using Wootc.Shell.Engine;
using Xunit;

namespace Wootc.Shell.Tests;

public sealed class PreflightResultTests
{
    private static readonly Branding Brand = new() { ProductName = "Fixture Installer", Name = "Fixture OS", InstallVerb = "Switch" };
    private static readonly BackupAnswer Waived = new(BackupState.Waived);
    private static readonly BackupAnswer Confirmed = new(BackupState.Confirmed, "D: drive", Opened: true);

    private static JsonObject Schema()
    {
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir is not null; dir = dir.Parent)
        {
            string path = Path.Combine(dir.FullName, "catalog", "schema", "preflight.v1.schema.json");
            if (File.Exists(path)) return JsonNode.Parse(File.ReadAllText(path))!.AsObject();
        }
        throw new FileNotFoundException("preflight.v1.schema.json");
    }

    private static JsonObject Check(JsonObject result, string id) =>
        result["checks"]!.AsArray().OfType<JsonObject>().Single(check => (string?)check["id"] == id);

    private static string Status(JsonObject result, string id) => (string)Check(result, id)["status"]!;

    [Fact]
    public void TheResultHasTheKeysAndCheckIdsOfTheSchema()
    {
        var schema = Schema();
        var result = PreflightResult.Build(Brand, new NativeInstallGrant(), false, Waived);
        foreach (var key in schema["required"]!.AsArray()) Assert.True(result.ContainsKey((string)key!), (string)key!);
        Assert.Equal(1, (int)result["schemaVersion"]!);
        Assert.Equal("windows", (string)result["platform"]!);
        var known = schema["$defs"]!["check"]!["properties"]!["id"]!["enum"]!.AsArray().Select(id => (string)id!).ToList();
        var ids = result["checks"]!.AsArray().Select(check => (string)check!["id"]!).ToList();
        Assert.All(ids, id => Assert.Contains(id, known));
        Assert.Equal(ids.Count, ids.Distinct().Count());
        foreach (string id in PreflightResult.RequiredChecks) Assert.Contains(id, ids);
        foreach (var key in schema["properties"]!["summary"]!["required"]!.AsArray()) Assert.True(result["summary"]!.AsObject().ContainsKey((string)key!));
    }

    [Fact]
    public void EveryCheckHasTheFieldsItsStatusNeeds()
    {
        foreach (var grant in new NativeInstallGrant?[] { null, new(), new() { BitLockerOn = true, FastStartupOn = true } })
        foreach (var check in PreflightResult.Build(Brand, grant, false, Waived)["checks"]!.AsArray().OfType<JsonObject>())
        {
            string status = (string)check["status"]!;
            Assert.Contains(status, new[] { "pass", "warn", "block", "unknown" });
            if (status != "pass") Assert.False(string.IsNullOrWhiteSpace((string?)check["reason"]));
            if (status is "block" or "unknown")
            {
                Assert.Contains((string?)check["alternative"]!["action"], new[] { "usb-try", "stop" });
                Assert.False(string.IsNullOrWhiteSpace((string?)check["alternative"]!["text"]));
            }
        }
    }

    [Fact]
    public void WithNoGrantEveryCheckIsUnknownAndTheVerdictIsBlocked()
    {
        var result = PreflightResult.Build(Brand, null, false, Confirmed);
        Assert.All(result["checks"]!.AsArray(), check => Assert.Equal("unknown", (string?)check!["status"]));
        Assert.Equal("blocked", (string)result["verdict"]!);
    }

    [Fact]
    public void BitLockerOnWarnsAndOffPassesWhereTheShellCanRead()
    {
        var on = PreflightResult.Build(Brand, new NativeInstallGrant { BitLockerOn = true }, false, Waived);
        Assert.Equal("warn", Status(on, "encryption"));
        var closed = PreflightResult.Build(Brand, new NativeInstallGrant { BitLockerOn = true, WindowsDriveClosed = "Fixture closed drive." }, false, Waived);
        Assert.Equal("Fixture closed drive.", (string?)Check(closed, "encryption")["reason"]);
        var off = PreflightResult.Build(Brand, new NativeInstallGrant(), false, Waived);
        Assert.Equal("pass", Status(off, "encryption"));
        Assert.Equal("pass", Status(off, "system-state"));
        foreach (string id in new[] { "esp-space", "disk-space", "architecture", "ram", "network", "wifi" })
            Assert.Equal("unknown", Status(off, id));
    }

    [Fact]
    public void TheGrantsWarningsAreReported()
    {
        var grant = new NativeInstallGrant { SecureBootChainWarning = "fixture chain", GraphicsWarnings = new() { "fixture gpu" }, FastStartupOn = true };
        var result = PreflightResult.Build(Brand, grant, false, Waived);
        Assert.Equal("warn", Status(result, "secure-boot"));
        Assert.Equal("fixture chain", (string?)Check(result, "secure-boot")["reason"]);
        Assert.Equal("warn", Status(result, "gpu"));
        Assert.Equal("warn", Status(result, "system-state"));
        var quiet = PreflightResult.Build(Brand, new NativeInstallGrant(), false, Waived);
        Assert.Equal("unknown", Status(quiet, "secure-boot"));
        Assert.Equal("unknown", Status(quiet, "gpu"));
        Assert.False((bool)Check(quiet, "gpu")["acknowledged"]!);
        Assert.Equal("warn", Status(PreflightResult.Build(Brand, new NativeInstallGrant { ProfileWarnings = new() { "fixture profile" } }, false, Waived), "system-state"));
    }

    [Theory]
    [InlineData(BackupState.NotAnswered, "not-answered")]
    [InlineData(BackupState.Confirmed, "confirmed")]
    [InlineData(BackupState.Waived, "waived")]
    public void TheBackupAnswerIsCopiedIn(BackupState state, string expected)
    {
        var result = PreflightResult.Build(Brand, new NativeInstallGrant(), false, new BackupAnswer(state, "D: drive", true));
        Assert.Equal(expected, (string?)result["backup"]!["state"]);
    }

    [Fact]
    public void ThePresentReadingsAreBlockedBecauseSomeChecksAreUnknown()
    {
        foreach (var backup in new[] { new BackupAnswer(BackupState.NotAnswered), Waived, Confirmed })
            Assert.Equal("blocked", (string)PreflightResult.Build(Brand, new NativeInstallGrant(), false, backup)["verdict"]!);
    }

    private static JsonArray Checks(string status, bool? acknowledged = null) => new(PreflightResult.RequiredChecks.Select(id =>
        (JsonNode)new JsonObject { ["id"] = id, ["status"] = id is "wifi" or "gpu" ? status : "pass", ["acknowledged"] = acknowledged }).ToArray());

    [Fact]
    public void TheVerdictIsReadyOnlyWhenNothingBlocksAndTheBackupIsAnswered()
    {
        var waived = Waived.ToPreflight();
        Assert.Equal("ready", PreflightResult.Verdict(Checks("pass"), waived));
        Assert.Equal("ready", PreflightResult.Verdict(Checks("warn"), waived));
        Assert.Equal("blocked", PreflightResult.Verdict(Checks("block"), waived));
        Assert.Equal("blocked", PreflightResult.Verdict(Checks("unknown"), waived));
        Assert.Equal("blocked", PreflightResult.Verdict(Checks("unknown", false), waived));
        Assert.Equal("ready", PreflightResult.Verdict(Checks("unknown", true), waived));
        Assert.Equal("blocked", PreflightResult.Verdict(Checks("pass"), new BackupAnswer(BackupState.NotAnswered).ToPreflight()));
        var other = Checks("pass");
        other[0]!["status"] = "unknown";
        other[0]!["acknowledged"] = true;
        Assert.Equal("blocked", PreflightResult.Verdict(other, waived));
    }

    [Fact]
    public void TheSummaryHasEveryPartTheSchemaNeeds()
    {
        var summary = PreflightResult.Build(Brand, new NativeInstallGrant { SwitchKeep = true }, true, Waived)["summary"]!.AsObject();
        foreach (string key in new[] { "willChange", "kept", "goBack" })
        {
            Assert.NotEmpty(summary[key]!.AsArray());
            Assert.All(summary[key]!.AsArray(), line => Assert.False(string.IsNullOrWhiteSpace((string?)line)));
        }
        Assert.False(string.IsNullOrWhiteSpace((string?)summary["powerLoss"]));
    }

    [Fact]
    public void TheSharedSummaryFollowsTheInstallKind()
    {
        var plain = PreflightSummary.For(Brand, new NativeInstallGrant(), false);
        var volume = PreflightSummary.For(Brand, new NativeInstallGrant(), true);
        var replace = PreflightSummary.For(Brand, new NativeInstallGrant { ReplaceWindows = true }, false);
        var keep = PreflightSummary.For(Brand, new NativeInstallGrant { SwitchKeep = true }, false);
        foreach (var summary in new[] { plain, volume, replace, keep })
            Assert.All(new[] { summary.WillChange, summary.Kept, summary.GoBack, summary.PowerLoss }, part => Assert.False(string.IsNullOrWhiteSpace(part)));
        Assert.Equal(InstallDisclosure.DataSafety(Brand, true, false), replace.WillChange);
        Assert.Equal(InstallDisclosure.DataSafety(Brand, false, true), volume.WillChange);
        Assert.Equal(volume.Kept, replace.Kept);
        Assert.NotEqual(plain.Kept, volume.Kept);
        Assert.Equal(MigrateFlow.WayBack(Brand, true), keep.GoBack);
        Assert.NotEqual(plain.GoBack, keep.GoBack);
        Assert.Equal(PreflightResult.PowerLoss, plain.PowerLoss);
    }

    [Fact]
    public void TheResultSummaryIsTheSharedSummary()
    {
        var grant = new NativeInstallGrant { ReplaceWindows = true };
        var written = PreflightResult.Build(Brand, grant, false, Waived)["summary"]!.AsObject();
        var shared = PreflightSummary.For(Brand, grant, false);
        Assert.Equal(shared.Kept, (string?)written["kept"]![0]);
        Assert.Equal(shared.GoBack, (string?)written["goBack"]![0]);
        Assert.Equal(shared.PowerLoss, (string?)written["powerLoss"]);
    }

    [Fact]
    public void TheResultIsWrittenAsPreflightJson()
    {
        string folder = Path.Combine(Path.GetTempPath(), "preflight-test-" + Guid.NewGuid().ToString("N"), "Escape Hatch");
        try
        {
            var result = PreflightResult.Build(Brand, new NativeInstallGrant(), false, Waived);
            Assert.True(PreflightResult.TryWrite(folder, result, _ => Assert.Fail("no failure expected")));
            var read = JsonNode.Parse(File.ReadAllText(Path.Combine(folder, PreflightResult.FileName)))!.AsObject();
            Assert.Equal((string)result["verdict"]!, (string)read["verdict"]!);
            Assert.Equal("windows", (string)read["platform"]!);
        }
        finally { Directory.Delete(Path.GetDirectoryName(folder)!, true); }
    }

    [Fact]
    public void AFolderThatCannotBeWrittenIsReportedAndDoesNotThrow()
    {
        string file = Path.GetTempFileName();
        try
        {
            Exception? seen = null;
            // A file stands where the folder should be.
            Assert.False(PreflightResult.TryWrite(Path.Combine(file, "Escape Hatch"), new JsonObject(), exception => seen = exception));
            Assert.NotNull(seen);
        }
        finally { File.Delete(file); }
    }
}
