namespace Wootc.Shell.Core;

// One access-control entry of the status file's DACL, reduced to what the
// check needs.
public sealed record StatusAce(string Sid, bool Allow, bool Known, int Mask, bool InheritOnly);

// The shell's twin of the engine's validateStateDescriptor for
// logon-status.json: the route is only trusted when the opened file is owned
// by SYSTEM, Administrators or TrustedInstaller and no one else may change it.
// Anything unclear fails closed, which means "no route".
public static class LogonStatusProtection
{
    private const string System = "S-1-5-18";
    private const string Administrators = "S-1-5-32-544";
    private const string TrustedInstaller = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464";
    private const string CreatorOwner = "S-1-3-0";

    // GENERIC_ALL, GENERIC_WRITE, WRITE_DAC, WRITE_OWNER, DELETE, FILE_DELETE_CHILD,
    // FILE_WRITE_DATA, FILE_APPEND_DATA, FILE_WRITE_EA, FILE_WRITE_ATTRIBUTES.
    public const int MutationMask = 0x10000000 | 0x40000000 | 0x40000 | 0x80000 | 0x10000 | 0x40 | 0x2 | 0x4 | 0x10 | 0x100;

    private static bool Trusted(string sid) => sid is System or Administrators or TrustedInstaller;

    public static bool IsProtected(string? ownerSid, IReadOnlyList<StatusAce>? dacl)
    {
        if (ownerSid is null || !Trusted(ownerSid)) return false;
        if (dacl is null) return false; // a missing DACL allows everyone
        foreach (var ace in dacl)
        {
            if (!ace.Known) return false;
            if (!ace.Allow) continue;
            if (ace.InheritOnly && ace.Sid == CreatorOwner) continue;
            if ((ace.Mask & MutationMask) != 0 && !Trusted(ace.Sid)) return false;
        }
        return true;
    }
}
