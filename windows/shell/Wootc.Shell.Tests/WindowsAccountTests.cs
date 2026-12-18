using Wootc.Shell.Core;
using Xunit;

namespace Wootc.Shell.Tests;

// a standard account installs with an administrator's password.
public sealed class WindowsAccountTests
{
    private const string StorageId = "observed-volume-identity";

    [Theory]
    [InlineData(1, false, WindowsAccount.Standard)]       // standard account
    [InlineData(3, false, WindowsAccount.Administrator)]  // administrator, filtered token
    [InlineData(2, true, WindowsAccount.Administrator)]   // administrator, elevated
    [InlineData(1, true, WindowsAccount.Administrator)]   // administrator, UAC off
    [InlineData(0, false, WindowsAccount.Administrator)]  // unknown: as before this change
    public void OnlyAnUnsplitTokenWithoutAdministratorsIsAStandardAccount(int elevationType, bool administrators, WindowsAccount expected) =>
        Assert.Equal(expected, WindowsAccountText.Classify(elevationType, administrators));

    [Fact]
    public void AStandardAccountReadsTheExplanationBeforeWindowsAsks()
    {
        Assert.False(WindowsAccountText.ReadsWhenOpened(WindowsAccount.Standard, driveMode: false));
        Assert.True(WindowsAccountText.ReadsWhenOpened(WindowsAccount.Standard, driveMode: true));
        Assert.True(WindowsAccountText.ReadsWhenOpened(WindowsAccount.Administrator, driveMode: false));
    }

    [Fact]
    public void TheStatusPageNamesTheAdministratorsPasswordOnlyForAStandardAccount()
    {
        foreach (var state in new[] { ConnectionState.Offline, ConnectionState.RequestingPermission })
        {
            var standard = MigrateFlow.Status(state, null, false, WindowsAccount.Standard);
            var administrator = MigrateFlow.Status(state, null, false);
            Assert.Contains(WindowsAccountText.AdministratorPassword, standard.Body);
            Assert.DoesNotContain(WindowsAccountText.AdministratorPassword, administrator.Body);
            // Same action and state: only the words differ.
            Assert.Equal((administrator.Retry, administrator.RetryLabel, administrator.Busy), (standard.Retry, standard.RetryLabel, standard.Busy));
        }
        var declined = MigrateFlow.Status(ConnectionState.PermissionDeclined, null, false, WindowsAccount.Standard);
        Assert.Equal(WindowsAccountText.PasswordNotGiven, declined.Body);
        Assert.Equal(MigrateRetry.Connect, declined.Retry);
        // The connector's own reason still wins.
        Assert.Equal("engine reason", MigrateFlow.Status(ConnectionState.PermissionDeclined, "engine reason", false, WindowsAccount.Standard).Body);
        Assert.Equal(WindowsAccountText.PasswordNotGiven, WindowsAccountText.Declined(WindowsAccount.Standard));
        Assert.NotEqual(WindowsAccountText.Declined(WindowsAccount.Administrator), WindowsAccountText.Declined(WindowsAccount.Standard));
    }

    [Fact]
    public void TheReviewDoesNotPromiseTheWindowsLookToAStandardAccount()
    {
        var model = new ConsumerConfiguration("wootc");
        model.ApplyCatalogue(new(1, "wootc", "embedded", new string('a', 64),
            new ConfigurationImage[] { new("a", "A", "ghcr.io/fixture/a:latest", "green", true, "", false, "", false, "GNOME", "Fixture base") }, "alpha", false,
            new ConfigurationDefaults(40, "none", "auto", false, false),
            new[] { new ConfigurationStorage(StorageId, "D", "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "0123456789abcdef", 128L << 30, 100) },
            Array.Empty<ConfigurationApp>()));
        Assert.True(model.SelectImage("a"));
        Assert.True(model.SelectStorage(StorageId));
        model.Username = "maria";
        model.WindowsLook = true;
        var administrator = MigrateFlow.Review(model);
        var standard = MigrateFlow.Review(model, WindowsAccount.Standard);
        Assert.Contains(WindowsAccountText.WhatMovesForAStandardAccount, standard);
        Assert.DoesNotContain(WindowsAccountText.WhatMovesForAStandardAccount, administrator);
        // Exactly the look line is replaced; every other line stays.
        Assert.Equal(administrator.Count, standard.Count);
        Assert.Single(administrator.Except(standard));
    }
}
