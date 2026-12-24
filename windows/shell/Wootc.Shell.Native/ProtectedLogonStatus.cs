using System.Security.AccessControl;
using Wootc.Shell.Core;

namespace Wootc.Shell.Native;

// Reads install\logon-status.json without elevation, and only a file that
// SYSTEM or Administrators wrote (LogonStatusProtection).
public static class ProtectedLogonStatus
{
    public static IEnumerable<string> CandidatePaths() => LogonStatusRoute.CandidatePaths(
        DriveInfo.GetDrives().Where(drive => drive.DriveType == DriveType.Fixed).Select(drive => drive.RootDirectory.FullName));

    // The text of the file, or null when it is not protected or too large.
    public static string? Read(string path)
    {
        // Shared for deletion: the startup task replaces this file.
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        // The raw descriptor of the open handle, so the checked file is the read one.
        // An entry that is not a plain allow or deny entry is Known = false.
        var raw = new RawSecurityDescriptor(stream.GetAccessControl().GetSecurityDescriptorBinaryForm(), 0);
        List<StatusAce>? dacl = raw.DiscretionaryAcl is null ? null : [];
        foreach (GenericAce entry in raw.DiscretionaryAcl ?? new RawAcl(2, 0))
        {
            if (entry is CommonAce ace && ace.AceType is AceType.AccessAllowed or AceType.AccessDenied)
                dacl!.Add(new StatusAce(ace.SecurityIdentifier.Value, ace.AceType == AceType.AccessAllowed, true, ace.AccessMask, ace.AceFlags.HasFlag(AceFlags.InheritOnly)));
            else dacl!.Add(new StatusAce("", false, false, 0, false));
        }
        if (!LogonStatusProtection.IsProtected(raw.Owner?.Value, dacl)) return null;
        if (stream.Length > LogonStatusRoute.MaxBytes) return null;
        using var reader = new StreamReader(stream);
        return reader.ReadToEnd();
    }
}
