using System.Reflection;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text.Json;
using Wootc.Shell.Native;
using Xunit;

namespace Wootc.Shell.NativeTests;

public sealed class PackageTests
{
    private const string StorePackage = @"C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa";
    private const string OtherPackage = @"C:\Program Files\wootc Native\tunaos\bundle";

    // The same cases as app/native_package_store_test.go: the engine and the
    // shell must agree about every folder.
    [Theory]
    [InlineData(StorePackage, "C:", true)]
    [InlineData(@"c:\PROGRAM FILES\windowsapps\escapehatch.escapehatch_0.0.1.0_x64__FJYGZ19JRDJSA", "C:", true)]
    [InlineData(@"D:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "D:", true)]
    [InlineData(@"D:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "C:", false)]
    [InlineData(@"\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "", false)]
    [InlineData(StorePackage + @"\Assets", "C:", false)]
    [InlineData(@"C:\Program Files\WindowsApps\x\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "C:", false)]
    [InlineData(@"C:\Program Files\WindowsApps", "C:", false)]
    [InlineData(@"C:\ProgramData\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "C:", false)]
    [InlineData(@"C:\Program Files\WindowsApps2\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "C:", false)]
    [InlineData(@"C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__aaaaaaaaaaaaa", "C:", false)]
    [InlineData(@"C:\Program Files\WindowsApps\Other.App_0.0.1.0_x64__fjygz19jrdjsa", "C:", false)]
    [InlineData(@"C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch__fjygz19jrdjsa", "C:", false)]
    [InlineData("C:\\Program File\u017f\\WindowsApps\\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa", "C:", false)]
    public void StorePackageDirectoryIsExact(string directory, string drive, bool expected) =>
        Assert.Equal(expected, ProtectedPackage.IsStorePackageDirectory(directory, drive));

    [Fact]
    public void StoreOwnedFilesAreAcceptedOnlyInTheStorePackage()
    {
        foreach (string name in new[] { "AppxManifest.xml", "AppxBlockMap.xml", "AppxSignature.p7x", "[Content_Types].xml", "AppxMetadata/CodeIntegrity.cat" })
        {
            Assert.True(ProtectedPackage.MayBeUnrecorded(StorePackage, "C:", name), name);
            Assert.False(ProtectedPackage.MayBeUnrecorded(OtherPackage, "C:", name), name);
        }
        foreach (string name in new[] { "foreign.dll", "appxmanifest.xml", "Assets/AppxManifest.xml", "AppxMetadata/other.cat", "CodeIntegrity.cat", "" })
        {
            Assert.False(ProtectedPackage.MayBeUnrecorded(StorePackage, "C:", name), name);
            Assert.False(ProtectedPackage.MayBeUnrecorded(OtherPackage, "C:", name), name);
        }
    }

    [Theory]
    [InlineData(@"C:\", false)]
    [InlineData(@"C:\Program Files", false)]
    [InlineData(@"C:\Program Files\WindowsApps", true)]
    [InlineData(StorePackage, true)]
    [InlineData(StorePackage + @"\Assets", true)]
    [InlineData(StorePackage + "2", false)]
    [InlineData(@"C:\Program Files\WindowsApps\Other.App_1_x64__a", false)]
    [InlineData(@"C:\wootc", false)]
    public void ConditionalRulesAreJudgedOnlyFromWindowsAppsDown(string path, bool expected)
    {
        Assert.Equal(expected, ProtectedPackage.JudgesConditionalRules(StorePackage, path, "C:"));
        Assert.False(ProtectedPackage.JudgesConditionalRules(OtherPackage, path, "C:"));
    }

    // A conditional allow rule counts as if its condition were always true.
    [Theory]
    [InlineData("(XA;;0x1200a9;;;BU;(WIN://SYSAPPID Contains \"ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA\"))", true)]
    [InlineData("(XA;;FA;;;BA;(WIN://SYSAPPID Contains \"ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA\"))", true)]
    [InlineData("(XA;;FW;;;BU;(WIN://SYSAPPID Contains \"ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA\"))", false)]
    [InlineData("(XA;;SD;;;BU;(WIN://SYSAPPID Contains \"ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA\"))", false)]
    [InlineData("(XA;OICIIO;FW;;;BU;(WIN://SYSAPPID Contains \"ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA\"))", false)]
    [InlineData("(XD;;FW;;;BU;(WIN://SYSAPPID Contains \"ESCAPEHATCH.ESCAPEHATCH_FJYGZ19JRDJSA\"))", false)]
    [InlineData("(OA;;0x1200a9;00000000-0000-0000-0000-000000000001;;BU)", false)]
    public void ConditionalRulesAreAcceptedOnlyReadOnlyAndOnlyForTheStorePackage(string rule, bool accepted)
    {
        var descriptor = new RawSecurityDescriptor("O:SYD:P(A;;FA;;;SY)(A;;FA;;;BA)" + rule);
        void Judge(bool conditional) => ProtectedPackage.InspectRules(descriptor, ancestor: false, conditional);
        if (accepted) Judge(conditional: true);
        else Assert.Throws<InvalidDataException>(() => Judge(conditional: true));
        Assert.Throws<InvalidDataException>(() => Judge(conditional: false));
    }

    [Fact]
    public void ActualProtectedPackageRequiresMatchingManagedBytesAndAccessRules()
    {
        string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "wootc-native-dotnet-test-" + Guid.NewGuid().ToString("N"));
        var security = new DirectorySecurity();
        security.SetAccessRuleProtection(true, false);
        security.SetOwner(new SecurityIdentifier("S-1-5-32-544"));
        foreach (string sid in new[] { "S-1-5-18", "S-1-5-32-544" })
            security.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(sid), FileSystemRights.FullControl, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
        security.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier("S-1-5-32-545"), FileSystemRights.ReadAndExecute, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
        Assert.False(Directory.Exists(root));
        new DirectoryInfo(root).Create(security);
        try
        {
            var metadata = typeof(NativeEngineConnector).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>().ToDictionary(a => a.Key, a => a.Value);
            var manifest = new PackageManifest { SchemaVersion = 1, ProtocolVersion = 1, BuildId = metadata["NativeBuildId"]!, BrandId = metadata["NativeBrandId"]! };
            Assert.True(ProtectedPackage.LowerHex(manifest.BuildId, 40));
            foreach (string relative in new[] { "wootc-engine.exe", "Wootc.Shell.exe", "Wootc.Shell.dll", "Wootc.Shell.pri", "Branding/brand.json" })
            {
                string path = Path.Combine(root, relative.Replace('/', Path.DirectorySeparatorChar));
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                File.WriteAllText(path, "Public synthetic package " + relative);
                manifest.Files.Add(relative, Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path))).ToLowerInvariant());
            }
            void WriteManifest() => File.WriteAllBytes(Path.Combine(root, "native-package.json"), JsonSerializer.SerializeToUtf8Bytes(manifest));
            WriteManifest();
            Assert.Equal(manifest.BuildId, ProtectedPackage.Read(root).Manifest.BuildId);
            string assembly = Path.Combine(root, "Wootc.Shell.dll");
            byte[] original = File.ReadAllBytes(assembly);
            File.WriteAllText(assembly, "Other managed build");
            Assert.Throws<InvalidDataException>(() => ProtectedPackage.Read(root));
            File.WriteAllBytes(assembly, original);
            string foreign = Path.Combine(root, "foreign.dll");
            File.WriteAllText(foreign, "Unrecorded dependency");
            Assert.Throws<InvalidDataException>(() => ProtectedPackage.Read(root));
            File.Delete(foreign);
            foreach (string owned in ProtectedPackage.StoreOwnedFiles)
            {
                // The files Windows adds to an MSIX are foreign in any other folder.
                string path = Path.Combine(root, owned.Replace('/', Path.DirectorySeparatorChar));
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                File.WriteAllText(path, "Store");
                Assert.Throws<InvalidDataException>(() => ProtectedPackage.Read(root));
                File.Delete(path);
            }
            Assert.Equal(manifest.BuildId, ProtectedPackage.Read(root).Manifest.BuildId);
            manifest.Files.Add("../outside", new string('a', 64)); WriteManifest();
            Assert.Throws<InvalidDataException>(() => ProtectedPackage.Read(root));
            manifest.Files.Remove("../outside"); WriteManifest();
            Assert.Equal(manifest.BuildId, ProtectedPackage.Read(root).Manifest.BuildId);
            var writable = new FileInfo(assembly).GetAccessControl();
            writable.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier("S-1-5-32-545"), FileSystemRights.Write, AccessControlType.Allow));
            new FileInfo(assembly).SetAccessControl(writable);
            Assert.Throws<InvalidDataException>(() => ProtectedPackage.Read(root));
            Assert.Equal(original, File.ReadAllBytes(assembly)); // Refusal does not repair/delete the artifact.
        }
        finally { Directory.Delete(root, recursive: true); }
    }
}
