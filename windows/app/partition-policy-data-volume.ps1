# Embedded policy for the new, unencrypted data volume of a BitLocker install
# (SPEC 3.5). It needs the helpers of partition-policy.ps1 loaded first.
# The last output line is JSON. rolledBack=true means that C: was observed with
# its size from before, so the caller may clear its pending marker. A failure
# after C: changed throws, so the caller keeps the marker for inspection.
function New-WootcDataPartition {
    param([uint64]$ShrinkBytes)
    $ErrorActionPreference = 'Stop'
    $suspended = $false
    $resized = $false
    $sizeBefore = [uint64]0
    $sourceGuid = ''
    try {
        $sources = @(Get-Partition -DriveLetter C -ErrorAction Stop)
        if ($sources.Count -ne 1 -or $sources[0].IsBoot -ne $true) { throw 'Windows source partition is missing or ambiguous' }
        $c = $sources[0]
        $sourceGuid = Convert-WootcPartitionGuid $c.Guid
        $disks = @(Get-Disk -Number $c.DiskNumber -ErrorAction Stop)
        if ($disks.Count -ne 1 -or $disks[0].PartitionStyle -ne 'GPT') { throw 'Windows source GPT disk is missing or ambiguous' }
        $diskGuid = Convert-WootcPartitionGuid $disks[0].Guid
        $sizeBefore = [uint64]$c.Size
        # Files that Windows cannot move often keep SizeMin high. Check it
        # before anything changes, BitLocker included (#616).
        $supported = Get-PartitionSupportedSize -InputObject $c -ErrorAction Stop
        if ($sizeBefore -le $ShrinkBytes -or ($sizeBefore - $ShrinkBytes) -lt [uint64]$supported.SizeMin) { throw 'Windows cannot give enough space on drive C: for Linux. Free up space on drive C:, or choose a smaller Linux disk.' }
        $target = $sizeBefore - $ShrinkBytes
        $bl = Get-BitLockerVolume -MountPoint 'C:' -ErrorAction SilentlyContinue
        if ($bl -and $bl.ProtectionStatus -eq 'On') {
            $suspended = $true
            Suspend-BitLocker -MountPoint 'C:' -RebootCount 1 -ErrorAction Stop | Out-Null
        }
        Resize-Partition -InputObject $c -Size $target -ErrorAction Stop
        $resized = $true
        $np = New-Partition -DiskNumber $c.DiskNumber -UseMaximumSize -AssignDriveLetter -ErrorAction Stop
        $createdGuid = Convert-WootcPartitionGuid $np.Guid
        Format-Volume -Partition $np -FileSystem NTFS -NewFileSystemLabel 'wootc-data' -Confirm:$false -ErrorAction Stop | Out-Null
        $np = Get-Partition -DiskNumber $c.DiskNumber -PartitionNumber $np.PartitionNumber -ErrorAction Stop
        if ((Convert-WootcPartitionGuid $np.Guid) -ne $createdGuid) { throw 'Created partition identity changed during formatting' }
        if ((Convert-WootcPartitionGuid $c.Guid) -ne $sourceGuid) { throw 'Original Windows source identity changed' }
        # This is the new, dedicated volume only. Prevent DELETE_CHILD on its root
        # from bypassing the protected ACL on the installer directory below it.
        $volumeRoot = "$($np.DriveLetter):" + [IO.Path]::DirectorySeparatorChar
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $acl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
        Set-Acl -LiteralPath $volumeRoot -AclObject $acl -ErrorAction Stop
        $receipt = New-WootcPartitionCreationReceipt -CreatedPartition $np -SourcePartition $c -SourceDiskGuid $diskGuid
        [pscustomobject]@{rolledBack=$false; error=''; letter=[string]$np.DriveLetter; receipt=$receipt} | ConvertTo-Json -Compress
    } catch {
        $failure = [string]$_
        if ($resized) { throw "Drive C: was already made smaller: $failure" }
        if ($sizeBefore -gt 0) {
            # The shrink was not confirmed: prove that C: still has its size.
            $unchanged = @(Get-Partition -DriveLetter C -ErrorAction Stop)
            if ($unchanged.Count -ne 1 -or (Convert-WootcPartitionGuid $unchanged[0].Guid) -ne $sourceGuid -or [uint64]$unchanged[0].Size -ne $sizeBefore) { throw "Windows size changed without a confirmed shrink after: $failure" }
        }
        if ($suspended) {
            try { Resume-BitLocker -MountPoint 'C:' -ErrorAction Stop | Out-Null }
            catch { $failure += " BitLocker protection of drive C: stays paused until the next restart: $_" }
        }
        [pscustomobject]@{rolledBack=$true; error=$failure; letter=''; receipt=$null} | ConvertTo-Json -Compress
    }
}
