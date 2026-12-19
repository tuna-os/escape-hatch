namespace Wootc.Shell.Core;

// The kind of Windows account the app runs in. On many family PCs the
// person who uses the PC has a standard account and whoever set it up has an
// administrator account. A standard account cannot say Yes to administrator
// permission: Windows asks for an administrator's password instead.
public enum WindowsAccount { Administrator, Standard }

public static class WindowsAccountText
{
    public const string AdministratorPassword = "Windows will ask for the password of an administrator on this PC (the person who set it up).";
    public const string ContinueNeedsAdministrator = "Continue needs administrator permission. " + AdministratorPassword;
    public const string PasswordNotGiven = "Windows did not get an administrator's password. Choose Try again when an administrator of this PC can type it.";
    public const string WhatMovesForAStandardAccount = "Your files move to Linux. Your Windows look, signed-in apps and cloud drive settings are not copied from a standard account.";

    // TOKEN_ELEVATION_TYPE of the app's own token: 1 default (not split),
    // 2 full (elevated), 3 limited (an administrator's filtered token).
    // Only an unsplit token without the Administrators group, in any form,
    // is a standard account. The engine applies the same rule to the shell.
    public static WindowsAccount Classify(int elevationType, bool administratorsInToken) =>
        elevationType == 1 && !administratorsInToken ? WindowsAccount.Standard : WindowsAccount.Administrator;

    // A standard account sees what Windows will ask before the prompt, and
    // starts the read itself. The E2E drive mode always reads at once.
    public static bool ReadsWhenOpened(WindowsAccount account, bool driveMode) =>
        driveMode || account == WindowsAccount.Administrator;

    public static string Declined(WindowsAccount account) => account == WindowsAccount.Standard
        ? PasswordNotGiven
        : "Administrator permission was declined. You can retry.";
}
