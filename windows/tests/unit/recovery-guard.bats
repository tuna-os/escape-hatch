#!/usr/bin/env bats
# recovery-guard.bats — unit tests for the recovery guard contract and tasks (§2)

DEPLOY_SH="payload/deployer/deploy.sh"
SETUP_PS1="tests/e2e/setup-wootc.ps1"
INSTALLER_ESP="app/installer_esp.go"
INSTALLER_WIN="app/installer_windows.go"
RECOVERY_GO="app/recovery.go"
E2E="tests/e2e/run-e2e.sh"

@test "deploy.sh contains state writes for deploying, deployed, and failed" {
    grep -q 'write_deployer_started' "$DEPLOY_SH"
    grep -q 'write_ntfs_state "deploying"' "$DEPLOY_SH"
    grep -q 'write_ntfs_state "deployed"' "$DEPLOY_SH"
    grep -q 'write_ntfs_state "failed"' "$DEPLOY_SH"
}

@test "deploy.sh contains fault injection hooks" {
    grep -q 'check_fault_injection "scratch-setup"' "$DEPLOY_SH"
    grep -q 'check_fault_injection "fisherman"' "$DEPLOY_SH"
    grep -q 'check_fault_injection "verify-complete"' "$DEPLOY_SH"
}

@test "setup-wootc.ps1 registers scheduled tasks and writes armed.json" {
    grep -q 'armed.json' "$SETUP_PS1"
    grep -q 'wootc-recovery' "$SETUP_PS1"
    grep -q 'wootc-recovery-prompt' "$SETUP_PS1"
}

@test "app writes armed.json and registers recovery tasks in configureBCD" {
    grep -q 'writeArmedJSON' "$INSTALLER_ESP"
    grep -q 'registerRecoveryTasks' "$INSTALLER_ESP"
}

@test "app unregisters recovery tasks on disarm and uninstall" {
    grep -q 'unregisterRecoveryTasks' "$INSTALLER_ESP"
    grep -q 'unregisterRecoveryTasks' "$INSTALLER_WIN"
}

@test "uninstall_check asserts recovery scheduled tasks are unregistered" {
    grep -q 'recovery scheduled tasks unregistered' "$E2E"
}

@test "decision table covers all five verdicts" {
    grep -q 'VerdictNeverBooted' "$RECOVERY_GO"
    grep -q 'VerdictInterrupted' "$RECOVERY_GO"
    grep -q 'VerdictFailed' "$RECOVERY_GO"
    grep -q 'VerdictDeployed' "$RECOVERY_GO"
    grep -q 'VerdictHealthy' "$RECOVERY_GO"
}

@test "the script-mode fixture writes armed.json without a byte-order mark (#223)" {
    # Windows PowerShell 5.1 puts a BOM in front with -Encoding UTF8, and Go's
    # encoding/json rejects it. Only the source shows this: PowerShell 7 writes
    # no BOM, so running the line there would pass either way.
    local writes
    writes=$(grep -v '^[[:space:]]*#' "$SETUP_PS1" | grep -E 'armed\.json|\$armedJson')
    run grep -Ei 'Set-Content|Add-Content|Out-File|>[[:space:]]*"' <<<"$writes"
    [ "$status" -ne 0 ]
    grep -Eq '\[System\.IO\.File\]::WriteAllText\("\$installDir\\armed\.json", *\$armedJson, *\(New-Object System\.Text\.UTF8Encoding \$false\)\)' <<<"$writes"
}
