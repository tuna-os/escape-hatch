using System.Security.AccessControl;
using System.Security.Principal;
using Wootc.Shell.Native;
using Xunit;

namespace Wootc.Shell.NativeTests;

public sealed class ProtectedLogonStatusTests
{
    [Fact]
    public void AStatusThatAnOrdinaryAccountCanChangeIsNotRead()
    {
        string path = Path.GetTempFileName();
        try
        {
            File.WriteAllText(path, "{}");
            var file = new FileInfo(path);
            var security = file.GetAccessControl();
            security.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(WellKnownSidType.BuiltinUsersSid, null), FileSystemRights.Write, AccessControlType.Allow));
            file.SetAccessControl(security);
            Assert.Null(ProtectedLogonStatus.Read(path));
        }
        finally { File.Delete(path); }
    }
}
