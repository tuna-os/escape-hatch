using System.Security.AccessControl;
using System.Security.Principal;
using Wootc.Shell.Native;
using Xunit;

namespace Wootc.Shell.NativeTests;

public sealed class ProtectedLogonStatusTests
{
    private const string Person = "S-1-5-21-1004336348-1177238915-682003330-1001";
    // logonStatusSDDL in app/standard_account.go: the descriptor the engine writes.
    private const string EngineDescriptor = "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;" + Person + ")";
    private const string Status = """{"schemaVersion":1,"verdict":"deployed","canContinue":true}""";

    // One file and one difference between the two reads: only the person's write
    // entry can be the reason for the refusal.
    [ElevatedFact]
    public void TheEnginesStatusIsReadAndOneThatThePersonCanChangeIsNot()
    {
        string path = Path.GetTempFileName();
        try
        {
            File.WriteAllText(path, Status);
            SetDescriptor(path, EngineDescriptor);
            Assert.Equal(Status, ProtectedLogonStatus.Read(path));
            SetDescriptor(path, EngineDescriptor + "(A;;FW;;;" + Person + ")");
            Assert.Null(ProtectedLogonStatus.Read(path));
        }
        finally { File.Delete(path); }
    }

    private static void SetDescriptor(string path, string sddl)
    {
        var security = new FileSecurity();
        security.SetSecurityDescriptorSddlForm(sddl, AccessControlSections.Owner | AccessControlSections.Access);
        new FileInfo(path).SetAccessControl(security);
    }

    // Skips visibly where the test cannot make Administrators the owner of a file.
    private sealed class ElevatedFactAttribute : FactAttribute
    {
        public ElevatedFactAttribute()
        {
            using var identity = WindowsIdentity.GetCurrent();
            if (!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
                Skip = "Setting Administrators as the owner of a file needs an elevated test.";
        }
    }
}
