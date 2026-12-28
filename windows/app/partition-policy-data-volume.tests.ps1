param(
    [string]$HelperPath = (Join-Path $PSScriptRoot 'partition-policy.ps1'),
    [string]$VolumePath = (Join-Path $PSScriptRoot 'partition-policy-data-volume.ps1')
)
# Mocked storage controls for the new data volume (#616). Every storage and
# BitLocker cmdlet below is a mock; no disk, partition or file changes.
$ErrorActionPreference='Stop'
. $HelperPath
. $VolumePath

function Reset-Fixture {
    $script:source=[pscustomobject]@{Guid='{33333333-3333-3333-3333-333333333333}';DiskNumber=0;PartitionNumber=3;DriveLetter='C';IsBoot=$true;Offset=[uint64]16MB;Size=[uint64]200GB}
    $script:disk=[pscustomobject]@{Guid='{22222222-2222-2222-2222-222222222222}';Number=0;PartitionStyle='GPT'}
    $script:created=$null
    $script:sizeMin=[uint64]60GB; $script:sizeMax=[uint64]200GB
    $script:calls=@(); $script:bitLocker='On'; $script:fail=''; $script:partialResize=$false
}
# Record the call, then fail when the case asks for it.
function Add-Call { param($Name) $script:calls += $Name; if ($script:fail -eq $Name) { throw "Mock $Name failure" } }
function Get-Partition { param($DriveLetter,$DiskNumber,$PartitionNumber,$ErrorAction)
    if ($DriveLetter -eq 'C') { $script:source.PSObject.Copy(); return }
    if ($DriveLetter -eq 'F' -or $PartitionNumber -eq 4) { $script:created; return }
    $script:source.PSObject.Copy()
    if ($null -ne $script:created) { $script:created }
}
function Get-Disk { param($Number,$ErrorAction) $script:disk }
function Get-PartitionSupportedSize { param($InputObject,$DriveLetter,$ErrorAction)
    Add-Call 'supported'
    [pscustomobject]@{SizeMin=$script:sizeMin;SizeMax=$script:sizeMax}
}
function Resize-Partition { param($InputObject,$DriveLetter,$Size,$ErrorAction)
    if ($script:partialResize) { $script:source.Size=[uint64]$Size }
    Add-Call 'resize'
    $script:source.Size=[uint64]$Size
}
function New-Partition { param($DiskNumber,[switch]$UseMaximumSize,[switch]$AssignDriveLetter,$ErrorAction)
    Add-Call 'new'
    $script:created=[pscustomobject]@{Guid='{11111111-1111-1111-1111-111111111111}';DiskNumber=0;PartitionNumber=4;DriveLetter='F';GptType='{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}';Type='Basic';IsBoot=$false;IsSystem=$false;IsHidden=$false;IsOffline=$false;IsReadOnly=$false;Size=[uint64](200GB - $script:source.Size)}
    $script:created
}
function Format-Volume { param($Partition,$FileSystem,$NewFileSystemLabel,[switch]$Confirm,$ErrorAction) Add-Call 'format' }
function Get-Volume { param($DriveLetter,$ErrorAction) [pscustomobject]@{FileSystemLabel='wootc-data';FileSystemType='NTFS';Size=$script:created.Size} }
function New-Object { param($TypeName,$ErrorAction)
    $acl=[pscustomobject]@{}
    $acl | Add-Member -MemberType ScriptMethod -Name SetSecurityDescriptorSddlForm -Value { param($Sddl) } -PassThru
}
function Set-Acl { param($LiteralPath,$AclObject,$ErrorAction) Add-Call 'acl' }
function Get-BitLockerVolume { param($MountPoint,$ErrorAction) [pscustomobject]@{ProtectionStatus=$script:bitLocker} }
function Suspend-BitLocker { param($MountPoint,$RebootCount,$ErrorAction) if ($RebootCount -ne 1) { throw 'Suspension must last one restart' }; $script:bitLocker='Off'; Add-Call 'suspend' }
function Resume-BitLocker { param($MountPoint,$ErrorAction) Add-Call 'resume'; $script:bitLocker='On' }

function New-Volume { @(New-WootcDataPartition -ShrinkBytes 40GB)[-1] | ConvertFrom-Json }
function Assert-Calls { param([string]$Expected,[string]$Name)
    if (($script:calls -join ',') -ne $Expected) { throw "${Name}: calls were $($script:calls -join ','), not $Expected" }
    Write-Output "PASS $Name"
}

# 1. Creation: C: gives exactly the requested space.
Reset-Fixture
$result = New-Volume
if ($result.rolledBack -or $result.letter -ne 'F' -or $result.receipt.partitionGuid -ne '11111111-1111-1111-1111-111111111111') { throw 'Valid creation did not return its receipt' }
if ($script:source.Size -ne 160GB) { throw 'C: was not shrunk by the requested size' }
Assert-Calls 'supported,suspend,resize,new,format,acl' 'creation checks the minimum, then suspends BitLocker, then shrinks'
Reset-Fixture
$script:sizeMax = [uint64]300GB
New-Volume | Out-Null
if ($script:source.Size -ne 160GB) { throw 'The shrink did not start from the size of C:' }
Write-Output 'PASS free space after C: does not change the shrink'

# 2. A refusal before the shrink changes nothing and says so.
Reset-Fixture
$script:sizeMin = [uint64]190GB
$result = New-Volume
if (-not $result.rolledBack -or -not $result.error -or $null -ne $result.receipt -or $script:bitLocker -ne 'On') { throw 'A blocked shrink was not reported as unchanged' }
Assert-Calls 'supported' 'a blocked shrink does not touch BitLocker or the disk'
Reset-Fixture
$script:source.Size = [uint64]30GB; $script:sizeMin = [uint64]0
if (-not (New-Volume).rolledBack) { throw 'A C: smaller than the request was not refused' }
Assert-Calls 'supported' 'a C: smaller than the request is refused'
Reset-Fixture
$script:disk.PartitionStyle = 'MBR'
if (-not (New-Volume).rolledBack) { throw 'A disk that is not GPT was not refused' }
Assert-Calls '' 'a disk that is not GPT is refused'

# 3. A shrink that failed without a change resumes the suspended BitLocker.
Reset-Fixture
$script:fail = 'resize'
$result = New-Volume
if (-not $result.rolledBack -or $result.error -notmatch 'Mock resize failure' -or $script:bitLocker -ne 'On') { throw 'A failed shrink without a change was not undone' }
Assert-Calls 'supported,suspend,resize,resume' 'a failed shrink without a change resumes BitLocker'
Reset-Fixture
$script:fail = 'suspend'
if (-not (New-Volume).rolledBack -or $script:bitLocker -ne 'On') { throw 'A failed suspension was not undone' }
Assert-Calls 'supported,suspend,resume' 'a failed suspension does not shrink'
Reset-Fixture
$script:fail = 'resize'; $script:bitLocker = 'Off'
if (-not (New-Volume).rolledBack) { throw 'A failed shrink without BitLocker was not undone' }
Assert-Calls 'supported,resize' 'BitLocker that this call did not suspend is not resumed'
Reset-Fixture
$script:fail = 'resize'
function Resume-BitLocker { param($MountPoint,$ErrorAction) throw 'Mock resume failure' }
$result = New-Volume
if (-not $result.rolledBack -or $result.error -notmatch 'Mock resize failure' -or $result.error -notmatch 'Mock resume failure') { throw 'A failed resume was not reported beside the first failure' }
Write-Output 'PASS a failed resume is reported'

# 4. Once C: changed, a failure throws, so the caller keeps its pending marker.
foreach ($case in @('new','format','acl','partial')) {
    Reset-Fixture
    if ($case -eq 'partial') { $script:fail='resize'; $script:partialResize=$true } else { $script:fail=$case }
    $failed=$false
    try { New-Volume | Out-Null } catch { $failed=$true }
    if (-not $failed) { throw "A failure after the shrink was reported as unchanged: $case" }
    Write-Output "PASS failure after the shrink throws: $case"
}
