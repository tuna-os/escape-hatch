using System.Runtime.InteropServices;
using System.Security.Principal;
using Wootc.Shell.Core;

namespace Wootc.Shell.Native;

// The kind of account this process runs in, from its own token.
public static class WindowsAccountProbe
{
    private const string Administrators = "S-1-5-32-544";

    public static WindowsAccount Current()
    {
        try
        {
            using var identity = WindowsIdentity.GetCurrent();
            return Classify(identity);
        }
        // An unreadable token is treated as an administrator's: the app then
        // behaves exactly as before this change.
        catch (Exception) { return WindowsAccount.Administrator; }
    }

    internal static WindowsAccount Classify(WindowsIdentity identity)
    {
        if (!GetTokenInformation(identity.AccessToken.DangerousGetHandle(), 18 /* TokenElevationType */, out int elevationType, 4, out uint size) || size != 4)
            return WindowsAccount.Administrator;
        // Groups lists enabled and deny-only groups; IsInRole sees enabled ones.
        bool administrators = identity.Groups?.Any(group => group.Value == Administrators) == true ||
            new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator) ||
            HasDenyOnlyAdministrators(identity);
        return WindowsAccountText.Classify(elevationType, administrators);
    }

    // WindowsIdentity.Groups omits deny-only groups, so read them directly.
    private static bool HasDenyOnlyAdministrators(WindowsIdentity identity)
    {
        nint token = identity.AccessToken.DangerousGetHandle();
        GetTokenInformationBuffer(token, 2 /* TokenGroups */, 0, 0, out uint needed);
        if (needed == 0) return true; // unreadable: not a standard account
        nint buffer = Marshal.AllocHGlobal((int)needed);
        try
        {
            if (!GetTokenInformationBuffer(token, 2, buffer, needed, out _)) return true;
            int count = Marshal.ReadInt32(buffer);
            int offset = IntPtr.Size; // TOKEN_GROUPS: DWORD GroupCount, padded, then SID_AND_ATTRIBUTES[]
            for (int index = 0; index < count; index++)
            {
                nint entry = buffer + offset + index * (IntPtr.Size * 2);
                var sid = new SecurityIdentifier(Marshal.ReadIntPtr(entry));
                if (sid.Value == Administrators) return true;
            }
            return false;
        }
        finally { Marshal.FreeHGlobal(buffer); }
    }

    [DllImport("advapi32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetTokenInformation(nint token, int informationClass, out int information, uint length, out uint returnedLength);
    [DllImport("advapi32.dll", EntryPoint = "GetTokenInformation", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetTokenInformationBuffer(nint token, int informationClass, nint information, uint length, out uint returnedLength);
}
