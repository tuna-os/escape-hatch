#!/usr/bin/env python3
"""Guards for lost CI verdicts (#363) and workflow input injection (#373/#282).

Uses the workflows' literal blocks so the Bash tests execute shipped code.
No YAML dependency is needed by the fast tier; actionlint validates YAML.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
# The monorepo keeps this project's workflows at its root, as windows-<name>.yml.
WORKFLOWS = ROOT.parent / '.github/workflows'


def block(source, header):
    """Read an indented block after an exact header, failing if absent."""
    lines = source.splitlines()
    for i, line in enumerate(lines):
        if line.strip() != header:
            continue
        indent = len(line) - len(line.lstrip())
        body = []
        for following in lines[i + 1:]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        return textwrap.dedent('\n'.join(body))
    raise AssertionError(f'missing block: {header}')


class WorkflowSafety(unittest.TestCase):
    def test_main_runs_do_not_share_a_cancellable_group(self):
        # A false cancel-in-progress alone still drops pending runs in a
        # shared group. Non-PR runs must also have distinct group keys.
        for name in ('windows-ci.yml',):
            with self.subTest(workflow=name):
                concurrency = block((WORKFLOWS / name).read_text(), 'concurrency:')
                # A fixed prefix, not ${{ github.workflow }}: pr.yml calls this
                # workflow, and a called workflow in its caller's group is
                # cancelled as a deadlock.
                self.assertIn('windows-ci-${{ github.event_name }}', concurrency)
                self.assertNotIn('github.workflow', concurrency)
                self.assertIn("${{ github.event.pull_request.number || (github.event_name == 'schedule' && github.ref) || github.run_id }}", concurrency)
                self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", concurrency)

    def test_a_queued_anticheat_dispatch_has_its_own_kvm_group(self):
        # GitHub keeps one pending run per group, so a shared group drops the
        # queued dispatch (#782). Only the walkthrough lane publishes Pages.
        source = (WORKFLOWS / 'windows-e2e-kvm.yml').read_text()
        concurrency = block(source, 'concurrency:')
        self.assertIn(
            "group: ${{ inputs.lane == 'walkthrough' && 'e2e-kvm-pages' "
            "|| format('e2e-kvm-{0}', github.run_id) }}", concurrency)
        self.assertIn('cancel-in-progress: false', concurrency)
        # A job-level group would override this split for e2e or deploy-pages.
        self.assertEqual(source.count('concurrency:'), 1)

    def test_the_vm_runtime_lane_checks_the_real_archive_and_keeps_the_seed(self):
        # The only producer of wootc-vm-runtime.zip (#953). A skipped Go test
        # passes, and the seed must never leave the job.
        source = (WORKFLOWS / 'windows-vm-runtime.yml').read_text()
        build = block(block(source, 'jobs:'), 'build:')
        self.assertIn('WOOTC_TEST_RUNTIME_ARCHIVE', build)
        self.assertIn('WOOTC_TEST_RUNTIME_PUBLIC_KEY', build)
        self.assertIn("grep -q -- '--- PASS: TestRealArchive'", build)
        uploaded = block(build.split('actions/upload-artifact@')[1], 'path: |')
        self.assertIn('wootc-vm-runtime.zip', uploaded)
        self.assertNotIn('seed', uploaded)
        self.assertNotIn('secrets.', source)
        self.assertNotIn(': write', source)
        pr = (WORKFLOWS / 'pr.yml').read_text()
        self.assertIn('uses: $/.github/workflows/windows-vm-runtime.yml', pr)
        self.assertIn('- windows-vm-runtime\n', block(block(pr, 'jobs:'), 'required-checks:'))
        self.assertIn("- 'windows/payload/builder/**'",
                      block(block(pr, 'filters: |'), 'windows-vm-runtime:'))

    def test_the_vm_runtime_lane_probes_the_bundle_on_windows(self):
        # #953: TCG must pass on a hosted Windows runner. WHPX is only recorded.
        source = (WORKFLOWS / 'windows-vm-runtime.yml').read_text()
        probe = block(block(source, 'jobs:'), 'windows-probe:')
        self.assertIn('needs: build', probe)
        self.assertIn('runs-on: windows-latest', probe)
        self.assertEqual(block(probe, 'permissions:').strip(), 'contents: read')
        self.assertIn('persist-credentials: false', probe)
        self.assertIn('actions/download-artifact@', probe)
        self.assertIn('WOOTC_TEST_RUNTIME_INSTALL_DIR', probe)
        self.assertIn("-run '^TestVMExecutionProbeRealQEMU$'", probe)
        self.assertIn("-run '^TestVMExecutionProbeRealQEMUWHPX$'", probe)
        # A skipped test also passes.
        for test in ('TestRealArchive', 'TestVMExecutionProbeRealQEMU', 'TestVMExecutionProbeRealQEMUWHPX'):
            self.assertIn(f"'--- PASS: {test} '", probe)
        self.assertNotIn('continue-on-error', probe)
        self.assertNotIn('Enable-WindowsOptionalFeature', probe)
        self.assertIn('retention-days: 14', probe)
        filters = block(block((WORKFLOWS / 'pr.yml').read_text(), 'filters: |'), 'windows-vm-runtime:')
        self.assertIn("- 'windows/app/vm_probe*.go'", filters)

    def test_the_vm_runtime_lane_prepares_a_disk_with_the_real_helper(self):
        # #953: the guest outcome is report-only, but a skipped test fails.
        source = (WORKFLOWS / 'windows-vm-runtime.yml').read_text()
        job = block(block(source, 'jobs:'), 'windows-prepare:')
        self.assertIn('needs: build', job)
        self.assertIn('runs-on: windows-latest', job)
        self.assertRegex(job, r'timeout-minutes: \d+')
        self.assertEqual(block(job, 'permissions:').strip(), 'contents: read')
        self.assertIn('persist-credentials: false', job)
        self.assertIn("-run '^TestVMPrepareRealHelperWHPX$'", job)
        for test in ('TestRealArchive', 'TestVMPrepareRealHelperWHPX'):
            self.assertIn(f"'--- PASS: {test} '", job)
        self.assertNotIn('continue-on-error', job)
        self.assertNotIn('Enable-WindowsOptionalFeature', job)
        upload = job.split('actions/upload-artifact@')[1]
        self.assertIn('retention-days: 14', upload)
        # Logs, the boot pictures and the receipt only: never a disk or the account input.
        paths = block(upload, 'path: |').splitlines()
        self.assertTrue(paths)
        for path in paths:
            self.assertTrue(path.endswith(('.log', '-boot-*.png', 'vm-prepare-receipt.json')), path)
            # upload-artifact fails when the paths do not share a root.
            self.assertTrue(path.strip().startswith('${{ runner.temp }}/'), path)
        # The boot of the prepared disk: its pictures and QEMU stderr are kept,
        # and the test timeout leaves time for it inside the job timeout.
        for suffix in ('-boot-*.png', '-boot-error.log', '-serial.log'):
            self.assertTrue(any(path.endswith(suffix) for path in paths), suffix)
        test_minutes = int(re.search(r'-timeout (\d+)m', job).group(1))
        self.assertGreaterEqual(test_minutes, 60 + 10 + 5)
        self.assertGreater(int(re.search(r'timeout-minutes: (\d+)', job).group(1)), test_minutes + 15)
        filters = block(block((WORKFLOWS / 'pr.yml').read_text(), 'filters: |'), 'windows-vm-runtime:')
        for path in ('vm_prepare*_test.go', 'vm_windows.go', 'vm_builder_result.go',
                     'vm_account.go', 'vm_image_windows.go', 'vm_storage_profile.go',
                     'vm_job_windows.go', 'vm_environment_windows.go', 'vm_contract.go',
                     'vm_lifecycle.go', 'vm_space.go', 'vm_runtime.go', 'vm_resources.go',
                     'vm_managed_windows.go', 'vm_process.go', 'vm_qmp.go', 'vm_lock_windows.go',
                     'vault_windows.go', 'winexec_windows.go',
                     'artifact_manifest.go', 'internal/artifactauth/**', 'go.mod', 'go.sum'):
            self.assertIn(f"- 'windows/app/{path}'", filters)

    def test_write_permissions_are_scoped_to_publishing_and_retry(self):
        allowed = {'windows-release.yml': {'publish:'},
                   'windows-e2e-gui.yml': {'publish:'},
                   'windows-soak-ledger.yml': {'record:', 'rerun-infra-failures:'}}
        for name in ('windows-ci.yml', *allowed):
            source = (WORKFLOWS / name).read_text()
            with self.subTest(workflow=name):
                self.assertNotIn(': write', block(source, 'permissions:'))
                jobs = block(source, 'jobs:')
                for job in re.findall(r'^([\w-]+:)$', jobs, re.M):
                    if job not in allowed.get(name, set()):
                        self.assertNotIn(': write', block(jobs, job))

    def test_free_form_inputs_never_become_shell_source(self):
        sensitive = re.compile(r'\$\{\{[^}]*\b(?:inputs\.(?:image|tag|release_tag|fault_inject)|'
                               r'github\.event\.release\.tag_name|steps\.chan\.outputs\.tag)\b[^}]*\}\}')
        for name in ('windows-release.yml', 'windows-winget-publish.yml', 'windows-e2e-hosted.yml', 'windows-e2e-gui.yml'):
            source = (WORKFLOWS / name).read_text()
            # Isolate every literal run block; env/with expressions are data.
            for number, chunk in enumerate(re.split(r'(?m)^\s+run: [|>][-+]?\s*\n', source)[1:]):
                lines = chunk.splitlines()
                indent = len(lines[0]) - len(lines[0].lstrip())
                script = []
                for line in lines:
                    if line.strip() and len(line) - len(line.lstrip()) < indent:
                        break
                    script.append(line)
                with self.subTest(workflow=name, script=number):
                    self.assertIsNone(sensitive.search('\n'.join(script)))

    def resolve_tag(self, tag, ref_type='branch'):
        source = (WORKFLOWS / 'windows-release.yml').read_text()
        step = block(source, '- name: Resolve channel + tag')
        self.assertIn('REQUESTED_TAG: ${{ inputs.release_tag }}', step)
        script = block(step, 'run: |')
        # Emulate only GitHub's fixed event fields; dispatch input arrives
        # through the environment, exactly as it does on the runner.
        script = script.replace('${{ github.event_name }}', 'workflow_dispatch')
        script = script.replace('${{ github.event.workflow_run.head_sha }}', '')
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output'
            output.touch()
            env = {**os.environ, 'REQUESTED_TAG': tag, 'GITHUB_REF_TYPE': ref_type,
                   'GITHUB_REF_NAME': tag if ref_type == 'tag' else 'main',
                   'GITHUB_SHA': 'abcdef0123456789', 'GITHUB_OUTPUT': str(output)}
            result = subprocess.run(['bash', '-eu', '-c', script], env=env,
                                    cwd=tmp, capture_output=True, text=True)
            self.assertFalse((Path(tmp) / 'injected').exists())
            return result.returncode, output.read_text()

    def test_release_tags_preserve_supported_channels(self):
        for tag in ('v1.2.3', '1.2.3', 'v1.2.3-rc.1'):
            for ref_type in ('branch', 'tag'):
                with self.subTest(tag=tag, ref_type=ref_type):
                    rc, output = self.resolve_tag(tag, ref_type)
                    self.assertEqual(rc, 0)
                    self.assertIn(f'tag={tag}\n', output)
                    self.assertIn('prerelease=false\n', output)
        rc, output = self.resolve_tag('')
        self.assertEqual(rc, 0)
        self.assertIn('tag=manual-v', output)
        self.assertIn('prerelease=true\n', output)

    def test_release_tags_reject_code_and_output_injection(self):
        for tag in ('v1.2.3"; touch injected; #', '$(touch injected)',
                    'v1.2.3\nprerelease=true', 'v1.2.3/../../other', 'v1.2.3 extra'):
            for ref_type in ('branch', 'tag'):
                with self.subTest(tag=tag, ref_type=ref_type):
                    rc, output = self.resolve_tag(tag, ref_type)
                    self.assertNotEqual(rc, 0)
                    self.assertEqual(output, '')

    def test_winget_tag_is_data_and_validated_before_download(self):
        source = (WORKFLOWS / 'windows-winget-publish.yml').read_text()
        step = block(source, '- name: Render manifests from the release')
        self.assertIn('RELEASE_TAG: ${{', step)
        script = block(step, 'run: |')
        self.assertIn('$tag = $env:RELEASE_TAG', script)
        self.assertIn('$tag -cnotmatch', script)
        self.assertLess(script.index('$tag -cnotmatch'), script.index('Invoke-WebRequest'))

    def test_renovate_presets_are_unique(self):
        presets = json.loads((ROOT / 'renovate.json').read_text())['extends']
        self.assertEqual(len(presets), len(set(presets)))

    def test_winget_submission_uses_a_verified_tool_in_a_separate_job(self):
        source = (WORKFLOWS / 'windows-winget-publish.yml').read_text()
        jobs = block(source, 'jobs:')
        render = block(jobs, 'render:')
        submit = block(jobs, 'submit:')
        self.assertNotIn('secrets.', render)
        self.assertIn('needs: render', submit)
        prepare = block(submit, '- name: Prepare verified wingetcreate')
        self.assertIn('Install-VerifiedWingetCreate -Destination $env:RUNNER_TEMP', prepare)
        self.assertNotIn('secrets.', prepare)
        send = block(submit, '- name: Submit to winget-pkgs')
        self.assertIn('WINGET_CREATE_GITHUB_TOKEN: ${{ secrets.WINGET_TOKEN }}', send)
        self.assertIn('& $env:WINGETCREATE_EXE submit', send)
        self.assertNotIn('--token', send)
        self.assertNotIn('Invoke-WebRequest', send)
        self.assertLess(submit.index('- name: Prepare verified wingetcreate'),
                        submit.index('- name: Submit to winget-pkgs'))

    def test_unsigned_msix_is_removed_before_release_assets_are_checked(self):
        source = (WORKFLOWS / 'release.yml').read_text()
        keep = block(source, '- name: keep the unsigned MSIX out of the release')
        run = keep.split('run:', 1)[1].strip()
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / 'dist'
            dist.mkdir()
            (dist / 'EscapeHatch.msix').write_text('x')
            (dist / 'other.msi').write_text('x')
            subprocess.run(['bash', '-euo', 'pipefail', '-c', run], cwd=tmp, check=True)
            self.assertFalse((dist / 'EscapeHatch.msix').exists())
            self.assertTrue((dist / 'other.msi').exists())
        check = block(source, '- name: check assets and write SHA256SUMS')
        self.assertNotIn('EscapeHatch.msix', check)
        self.assertLess(source.index('- name: keep the unsigned MSIX out of the release'),
                        source.index('- name: check assets and write SHA256SUMS'))

    def show_phase2_verdict(self, record, image='ghcr.io/projectbluefin/dakota:stable', run_id='run1',
                            safe_logs='success'):
        """Run the shipped step; return its stdout, outputs and record path."""
        source = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        script = block(block(source, '- name: Show Phase-2 bootc verdict'), 'run: |')
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / 'evidence'
            evidence.mkdir()
            path = evidence / 'phase2-bootc.txt'
            if run_id:
                (evidence / 'run-e2e.current').write_text(f'run_id={run_id}\n')
                path = evidence / run_id / 'phase2-bootc.txt'
                path.parent.mkdir()
            if record is not None:
                path.write_text(record)
            output = Path(tmp) / 'output'
            output.touch()
            env = {**os.environ, 'E2E_IMAGE': image, 'SAFE_LOGS': safe_logs, 'GITHUB_OUTPUT': str(output),
                   'GITHUB_STEP_SUMMARY': str(Path(tmp) / 'summary')}
            result = subprocess.run(['bash', '-e', '-c', script.replace('/tmp/evidence', str(evidence))],
                                    env=env, cwd=tmp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs = dict(line.split('=', 1) for line in output.read_text().splitlines())
            return result.stdout, outputs, str(path)

    def phase2_annotation(self, *lines, **kwargs):
        """Return the fields of the one annotation the step prints for a Dakota record."""
        stdout, _, _ = self.show_phase2_verdict('\n'.join((*lines, '')), **kwargs)
        commands = [x for x in stdout.splitlines() if x.lstrip().startswith('::')]
        self.assertEqual(len(commands), 1, stdout)
        return commands[0].split('::', 2)[2].split(';')

    def show_anticheat(self, record, set_kargs=None):
        """Run the shipped step; return its exit status, stdout and summary."""
        source = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        script = block(block(source, '- name: Show EAC readiness'), 'run: |')
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / 'evidence'
            (evidence / 'run1').mkdir(parents=True)
            (evidence / 'run-e2e.current').write_text('run_id=run1\n')
            if record is not None:
                (evidence / 'run1/anticheat.txt').write_text(record)
            if set_kargs is not None:
                (evidence / 'run1/anticheat-set-kargs.txt').write_text(set_kargs)
            summary = Path(tmp) / 'summary'
            summary.touch()
            env = {**os.environ, 'GITHUB_OUTPUT': str(Path(tmp) / 'output'),
                   'GITHUB_STEP_SUMMARY': str(summary)}
            result = subprocess.run(['bash', '-e', '-c', script.replace('/tmp/evidence', str(evidence))],
                                    env=env, cwd=tmp, capture_output=True, text=True)
            return result.returncode, result.stdout, summary.read_text()

    def test_anticheat_names_each_failed_requirement(self):
        status, stdout, summary = self.show_anticheat(
            '::error::from the guest\n[FAIL] TPM 2.0\nanticheat_failed=TPM 2.0: 100% missing\n'
            'anticheat_failed=Kexec disabled\nanticheat_verdict=requirements_failed\n')
        self.assertEqual(status, 0)
        commands = [x for x in stdout.splitlines() if x.startswith('::warning title=EAC v2 requirement failed::')]
        self.assertNotIn('from the guest', stdout)
        self.assertEqual([x.split('::', 2)[2] for x in commands], ['TPM 2.0: 100%25 missing', 'Kexec disabled'])
        self.assertIn('[FAIL] TPM 2.0', summary)

    def test_anticheat_without_a_result_fails_the_job(self):
        for record in (None, '', 'ujust_exit=1\nanticheat_verdict=not_observed\n'):
            with self.subTest(record=record):
                self.assertNotEqual(self.show_anticheat(record)[0], 0)
        self.assertEqual(self.show_anticheat('anticheat_verdict=all_passed\n')[0], 0)

    def test_anticheat_without_a_result_names_the_reason(self):
        status, stdout, _ = self.show_anticheat(
            'reason=phase2-agent-silent\nanticheat_verdict=not_observed\n')
        self.assertNotEqual(status, 0)
        self.assertIn('phase2-agent-silent', stdout)
        self.assertEqual(len([x for x in stdout.splitlines() if x.startswith('::error ')]), 1)

    def anticheat_state(self, record):
        """Return the text of the one guest state notice, or None."""
        stdout = self.show_anticheat(record)[1]
        found = [x.split('::', 2)[2] for x in stdout.splitlines() if x.startswith('::notice title=EAC v2 guest state::')]
        self.assertLessEqual(len(found), 1, stdout)
        return found[0] if found else None

    def test_anticheat_state_is_one_notice_for_every_verdict(self):
        state = ('cmdline=quiet lockdown=integrity\nlockdown=none [integrity] confidentiality\n'
                 'sb_state=SecureBoot enabled 100%\nefi_secureboot=1\n--- ujust check-anticheat ---\n'
                 'efi_secureboot=0\nlockdown=from the recipe\n')
        for verdict in ('all_passed', 'requirements_failed', 'not_observed'):
            with self.subTest(verdict=verdict):
                self.assertEqual(
                    self.anticheat_state(state + f'anticheat_verdict={verdict}\n'),
                    'efi_secureboot=1; sb_state=SecureBoot enabled 100%25; '
                    'lockdown=none [integrity] confidentiality; cmdline has lockdown=integrity: yes')

    def test_anticheat_state_matches_the_exact_kernel_argument(self):
        for cmdline, answer in (('lockdown=integrity', 'yes'), ('quiet', 'no'), ('a lockdown=integrity,x', 'no'),
                                ('xlockdown=integrity b', 'no'), ('unreadable', 'unreadable'), ('', 'unreadable')):
            with self.subTest(cmdline=cmdline):
                text = self.anticheat_state(f'cmdline={cmdline}\nanticheat_verdict=all_passed\n')
                self.assertTrue(text.endswith(f'lockdown=integrity: {answer}'), text)

    def test_anticheat_state_that_is_missing_is_unreadable(self):
        self.assertEqual(self.anticheat_state('reason=phase2-agent-silent\nanticheat_verdict=not_observed\n'),
                         'efi_secureboot=unreadable; sb_state=unreadable; lockdown=unreadable; '
                         'cmdline has lockdown=integrity: unreadable')
        self.assertIsNone(self.anticheat_state(None))

    def test_set_kargs_verdict_is_annotated_and_never_changes_the_step_result(self):
        passed = 'anticheat_verdict=all_passed\n'
        for record, level, text in (
                ('set_kargs_verdict=lockdown_on\n', 'notice', 'lockdown_on'),
                ('set_kargs_verdict=karg_lost\n', 'warning', 'karg_lost'),
                ('set_kargs_verdict=karg_ignored\n', 'warning', 'karg_ignored'),
                ('reason=windows-answered\nset_kargs_verdict=not_observed\n', 'warning', 'windows-answered'),
                ('reason=karg-not-in-deployment\nset_kargs_verdict=not_observed\n', 'warning', 'karg-not-in-deployment'),
                ('set_kargs_verdict=lockdown_on\ncut off', 'warning', 'not_observed'),
                (None, 'warning', 'not_observed')):
            with self.subTest(record=record):
                status, stdout, summary = self.show_anticheat(passed, record)
                self.assertEqual(status, 0)
                found = [x for x in stdout.splitlines() if ' title=EAC v2 set-kargs::' in x]
                self.assertEqual(len(found), 1, stdout)
                self.assertTrue(found[0].startswith(f'::{level} '), found)
                self.assertIn(text, found[0])
                if record:
                    self.assertIn('    ' + record.splitlines()[0], summary)
        # A failed first check still reports it.
        status, stdout, _ = self.show_anticheat(None, 'set_kargs_verdict=lockdown_on\n')
        self.assertNotEqual(status, 0)
        self.assertIn('::notice title=EAC v2 set-kargs::', stdout)

    def test_the_eac_artifact_holds_both_records(self):
        step = block((WORKFLOWS / 'windows-e2e-hosted.yml').read_text(), '- name: Upload EAC readiness')
        for name in ('anticheat.txt', 'anticheat-set-kargs.txt'):
            self.assertIn(f'/tmp/evidence/*/{name}', step)

    def show_silent_agent(self, record):
        """Run the shipped step; return its stdout and summary."""
        source = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        script = block(block(source, '- name: Show why the Phase-2 guest agent was silent'), 'run: |')
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / 'evidence'
            (evidence / 'run1').mkdir(parents=True)
            (evidence / 'run-e2e.current').write_text('run_id=run1\n')
            if record is not None:
                (evidence / 'run1/phase2-agent-silent.txt').write_bytes(record)
            summary = Path(tmp) / 'summary'
            summary.touch()
            result = subprocess.run(
                ['bash', '-eo', 'pipefail', '-c', script.replace('/tmp/evidence', str(evidence))],
                env={**os.environ, 'GITHUB_STEP_SUMMARY': str(summary)}, cwd=tmp, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.decode(), summary.read_text()

    def test_a_silent_phase2_agent_is_one_escaped_annotation(self):
        stdout, summary = self.show_silent_agent(b'agent_state=silent\r\n::warning::100% from the guest\n')
        self.assertEqual(stdout, '::error title=Phase 2 guest agent silent::'
                                 'agent_state=silent%0D%0A::warning::100%25 from the guest\n')
        self.assertIn('    ::warning::100% from the guest', summary)

    def test_a_long_silent_record_is_cut_without_splitting_an_escape(self):
        stdout, summary = self.show_silent_agent(b'%' * 5000 + b'\n')
        text = stdout.rstrip('\n').split('::', 2)[2]
        self.assertEqual(text, '%25' * 3000)
        self.assertIn('%' * 5000, summary)

    def test_no_silent_record_prints_nothing(self):
        self.assertEqual(self.show_silent_agent(None), ('', ''))

    def test_the_silent_record_is_read_only_after_sanitizing(self):
        source = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        name = '- name: Show why the Phase-2 guest agent was silent'
        step = block(source, name)
        self.assertIn("if: always() && steps.safe_logs.outcome == 'success'", step)
        self.assertGreater(source.index(name), source.index('id: safe_logs'))
        self.assertNotIn('tests/e2e/storage', step)

    def test_the_kvm_workflow_checks_anticheat_on_a_gui_installed_bazzite(self):
        job = block((WORKFLOWS / 'windows-e2e-kvm.yml').read_text(), 'bazzite-anticheat:')
        for line in ('uses: $/.github/workflows/windows-e2e-hosted.yml',
                     'image: ghcr.io/ublue-os/bazzite:stable', 'gui_install: true', 'anticheat_check: true',
                     'contents: read', 'packages: read', 'actions: read'):
            self.assertIn(line, job)
        self.assertNotIn(': write', job)

    def e2e_qemu_arguments(self, **env):
        """The ARGUMENTS that compose.yml gives QEMU, after run-e2e.sh's own choice."""
        harness = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        start = harness.index('export WOOTC_E2E_VIOMMU=')
        choice = harness[start:harness.index('\nfi\n', start) + 4]
        compose = (ROOT / 'tests/e2e/compose.yml').read_text()
        arguments = ' '.join(block(compose, 'ARGUMENTS: >-').split())
        result = subprocess.run(
            ['bash', '-euc', choice + 'exec bash -uc "$1"', '-', f'printf %s "{arguments}"'],
            env={'PATH': os.environ['PATH'], **env}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def test_only_the_anticheat_lane_has_a_virtual_iommu(self):
        plain = self.e2e_qemu_arguments()
        self.assertIn('virtserialport,chardev=qga0,name=org.qemu.guest_agent.0', plain)
        self.assertNotIn('iommu', ' '.join(plain))
        # Neither the off switch nor a stray setting adds one.
        self.assertEqual(self.e2e_qemu_arguments(WOOTC_E2E_ANTICHEAT='0', WOOTC_E2E_VIOMMU='-device x-iommu'), plain)
        # Last, so that the other devices keep their PCI slots. virtio-iommu:
        # Bazzite's kernel leaves intel-iommu off without intel_iommu=on.
        self.assertEqual(self.e2e_qemu_arguments(WOOTC_E2E_ANTICHEAT='1'),
                         [*plain, '-device', 'virtio-iommu-pci,bus=pcie.0'])

        hosted = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        self.assertIn("WOOTC_E2E_ANTICHEAT: ${{ inputs.anticheat_check && '1' || '0' }}", hosted)
        self.assertIn('anticheat_check: { type: boolean, default: false }', hosted)
        lanes = [(path.name, name) for path in sorted(WORKFLOWS.glob('*.yml'))
                 for source in [path.read_text()] if '\njobs:' in source
                 for jobs in [block(source, 'jobs:')]
                 for name in re.findall(r'^([\w-]+:)', jobs, re.M)
                 if re.search(r'^ +anticheat_check: (?!false\b)', block(jobs, name), re.M)]
        self.assertEqual(lanes, [('windows-e2e-kvm.yml', 'bazzite-anticheat:')])

    def test_every_hosted_e2e_caller_grants_the_same_read_scopes(self):
        # A job's own permissions block replaces the workflow's, so a scope it
        # does not list is lost, and the called workflow cannot add it back.
        callers = []
        for path in sorted(WORKFLOWS.glob('*.yml')):
            source = path.read_text()
            head, _, _ = source.partition('\njobs:')
            jobs = block(source, 'jobs:')
            for name in re.findall(r'^([\w-]+:)', jobs, re.M):
                job = block(jobs, name)
                if not re.search(r'^uses: \S*/windows-e2e-hosted\.yml', job, re.M):
                    continue
                callers.append((path.name, name))
                own = re.search(r'^permissions:', job, re.M)
                granted = dict(re.findall(r'^([\w-]+): *(\w+)', block(job if own else head, 'permissions:'), re.M))
                with self.subTest(workflow=path.name, job=name):
                    for scope in ('contents', 'packages', 'actions'):
                        self.assertEqual(granted.get(scope), 'read', scope)
                    self.assertNotIn('write', granted.values())
        self.assertIn(('windows-e2e-kvm.yml', 'bazzite-anticheat:'), callers)

    def test_phase2_bootc_verdict_is_an_annotation_and_an_output(self):
        for verdict, level in (('esp_error_seen', 'warning'), ('inconclusive', 'warning'),
                               ('not_observed', 'warning'), ('no_esp_error', 'notice')):
            for switch in ('switch_check_exit=6', 'switch_check=unsupported'):
                for run_id in ('run1', ''):
                    with self.subTest(verdict=verdict, switch=switch, run_id=run_id):
                        record = '\n'.join(('status_exit=0 esp_uuid_error=no',
                                           'upgrade_exit=5 esp_uuid_error=no',
                                           f'{switch} esp_uuid_error=no',
                                           f'phase2_bootc_verdict={verdict}', ''))
                        stdout, outputs, path = self.show_phase2_verdict(record, run_id=run_id)
                        self.assertEqual(outputs, {'verdict': verdict, 'record': path})
                        annotations = [x for x in stdout.splitlines() if x.startswith('::')]
                        self.assertEqual(len(annotations), 1)
                        self.assertTrue(annotations[0].startswith(f'::{level} '))
                        fields = annotations[0].split('::', 2)[2].split(';')
                        self.assertEqual(fields[:4], [f'phase2_bootc_verdict={verdict}',
                                                      'status_exit=0', 'upgrade_exit=5', switch])
                        self.assertNotIn('esp_uuid_error', annotations[0])

    def test_phase2_bootc_verdict_names_the_command_with_the_esp_error(self):
        status = ('status_exit=1 esp_uuid_error=no', 'status_err=first esp_uuid_error=no',
                  'status_err=ESP with uuid a not found esp_uuid_error=yes',
                  'status_err=last esp_uuid_error=no')
        upgrade = ('upgrade_exit=1 esp_uuid_error=no', 'upgrade_log=one esp_uuid_error=no',
                   'upgrade_log=two esp_uuid_error=no')
        unsupported = 'switch_check=unsupported esp_uuid_error=no'
        verdict = 'phase2_bootc_verdict=esp_error_seen'
        cases = {
            'status only': (
                (*status, *upgrade, 'upgrade_full_log_esp_uuid_error=no', unsupported),
                ['status_esp_error=yes', 'upgrade_esp_error=no', 'switch_esp_error=not_run',
                 'status_err=ESP with uuid a not found esp_uuid_error=yes',
                 'upgrade_log=two esp_uuid_error=no']),
            'upgrade only': (
                ('status_exit=0 esp_uuid_error=no', upgrade[0],
                 'upgrade_log=ESP with uuid b not found esp_uuid_error=yes', upgrade[2],
                 'upgrade_full_log_esp_uuid_error=yes', unsupported),
                ['status_esp_error=no', 'upgrade_esp_error=yes', 'switch_esp_error=not_run',
                 'upgrade_log=ESP with uuid b not found esp_uuid_error=yes']),
            'switch only': (
                ('upgrade_full_log_esp_uuid_error=no', 'switch_check_exit=1 esp_uuid_error=no',
                 'switch_check_full_log_esp_uuid_error=yes'),
                ['status_esp_error=no', 'upgrade_esp_error=no', 'switch_esp_error=yes']),
            'result lines missing': (
                ('status_exit=0 esp_uuid_error=no',),
                ['status_esp_error=no', 'upgrade_esp_error=unknown', 'switch_esp_error=unknown']),
        }
        for name, (record, expected) in cases.items():
            with self.subTest(name):
                fields = self.phase2_annotation(*record, verdict)
                self.assertEqual(fields[fields.index(expected[0]):], expected)

    def test_phase2_bootc_verdict_omits_log_text_that_was_not_sanitized(self):
        for outcome in ('failure', 'cancelled', 'skipped', ''):
            with self.subTest(outcome=outcome):
                text = ';'.join(self.phase2_annotation(
                    'status_err=secret ESP with uuid esp_uuid_error=yes',
                    'upgrade_log=secret esp_uuid_error=no', safe_logs=outcome))
                self.assertIn('status_esp_error=yes', text)
                for value in ('secret', 'status_err=', 'upgrade_log='):
                    self.assertNotIn(value, text)
        step = block((WORKFLOWS / 'windows-e2e-hosted.yml').read_text(),
                     '- name: Show Phase-2 bootc verdict')
        self.assertIn('SAFE_LOGS: ${{ steps.safe_logs.outcome }}', step)

    def test_phase2_bootc_verdict_log_text_cannot_start_a_workflow_command(self):
        attack = 'upgrade_log=x%0A::error::injected\ragain'
        fields = self.phase2_annotation(attack + ' esp_uuid_error=yes')
        self.assertEqual(fields[-1],
                         'upgrade_log=x%250A::error::injectedagain esp_uuid_error=yes')
        # The cut comes before the escape, so it cannot split an escaped "%25".
        fields = self.phase2_annotation('upgrade_log=' + '%' * 400 + ' esp_uuid_error=no')
        self.assertEqual(fields[-1], 'upgrade_log=' + '%25' * (300 - len('upgrade_log=')))

    def test_phase2_bootc_verdict_without_a_usable_record_is_not_observed(self):
        for record in (None, '', 'phase2_bootc_verdict=../other name\n'):
            with self.subTest(record=record):
                stdout, outputs, _ = self.show_phase2_verdict(record)
                self.assertEqual(outputs['verdict'], 'not_observed')
                self.assertRegex(stdout, r'(?m)^::warning.*not_observed')

    def test_phase2_bootc_verdict_is_silent_for_other_images(self):
        stdout, outputs, _ = self.show_phase2_verdict(None, image='ghcr.io/tuna-os/yellowfin:gnome')
        self.assertEqual(outputs, {})
        self.assertNotIn('::', stdout)

    def test_phase2_bootc_verdict_names_a_sanitized_artifact(self):
        source = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        step = block(source, '- name: Upload Phase-2 bootc verdict')
        self.assertIn('name: phase2-bootc-verdict-${{ steps.phase2_bootc.outputs.verdict }}-', step)
        self.assertIn('path: ${{ steps.phase2_bootc.outputs.record }}', step)
        self.assertIn("steps.safe_logs.outcome == 'success'", step)
        self.assertIn('id: phase2_bootc', block(source, '- name: Show Phase-2 bootc verdict'))

    def test_windows_ci_runs_the_release_first_run_unit_test(self):
        source = (WORKFLOWS / 'windows-ci.yml').read_text()
        job = block(source, 'release-first-run-unit:')
        self.assertIn('tests/unit/test-release-first-run.ps1', job)
        self.assertIn('shell: powershell', job)
        self.assertNotIn('if:', job)

    def test_preview_executables_are_signed_before_they_are_recorded(self):
        source = (WORKFLOWS / 'windows-winui-preview.yml').read_text()
        order = [source.index(f'- name: {n}') for n in (
            'Authenticode-sign the bundled executables',
            'Compile, install, observe and remove the preview package',
            'Write the native package manifest')]
        self.assertEqual(order, sorted(order))
        self.assertLess(source.index('- name: Authenticode-sign the production setup executable'),
                        source.index('- name: Install and remove the production setup smoke package'))
        self.assertIn("env.HAS_SIGNING == 'true'",
                      block(source, '- name: Authenticode-sign the bundled executables'))

    def test_every_windows_package_holds_the_installer_image_fetcher(self):
        # Without it every target with a pinned installer image fails (#527).
        for name in ('windows-winui-preview.yml', 'windows-msix-spike.yml', 'windows-e2e-hosted.yml'):
            with self.subTest(workflow=name):
                self.assertRegex((WORKFLOWS / name).read_text(),
                                 r'(?m)^ *go run \./cmd/build-engine .*-pkg \./cmd/tacklebox .*'
                                 r'-o "\$out/tunaos-media-write-medium\.exe"$')
        packaging = WORKFLOWS.parents[1] / 'windows/shell/packaging'
        for name in ('msi/build-msi.ps1', 'msix/build-msix.ps1'):
            with self.subTest(script=name):
                required = re.search(r'foreach \(\$required in @\((.*)\)\)', (packaging / name).read_text())
                self.assertIn("'tunaos-media-write-medium.exe'", required.group(1))
        self.assertRegex((packaging / 'setup.iss').read_text(),
                         r'#if !FileExists\(AddBackslash\(SourceDir\) \+ "tunaos-media-write-medium\.exe"\)\s+#error')

    def pick_brands(self, workspace, **env):
        """Run the shipped `pick` script where the runner would start it."""
        source = (WORKFLOWS / 'windows-winui-preview.yml').read_text()
        step = block(block(source, 'plan:'), '- id: pick')
        own = re.search(r'(?m)^working-directory: (.+)$', step)
        default = re.search(r'(?m)^working-directory: (.+)$',
                            block(block(source, 'defaults:'), 'run:'))
        cwd = Path(workspace) / (own or default).group(1)
        self.assertTrue(cwd.is_dir(), f'the step starts in a missing directory: {cwd}')
        with tempfile.NamedTemporaryFile() as output:
            subprocess.run(['bash', '-e', '-c', block(step, 'run: |')], cwd=cwd, check=True,
                           env={**os.environ, 'GITHUB_OUTPUT': output.name, 'RUN_NUMBER': '0',
                                'PER_PR': '1', 'CALL_BRAND': '', **env})
            return json.loads(Path(output.name).read_text().removeprefix('brands='))

    def test_preview_plan_checks_out_only_for_a_pull_request_slice(self):
        source = (WORKFLOWS / 'windows-winui-preview.yml').read_text()
        checkout = re.search(r'(?ms)^ *- uses: actions/checkout@.*?(?=^ *- id: pick)',
                             block(source, 'plan:')).group(0)
        self.assertRegex(checkout, r"(?m)^ *if: inputs\.brand == '' && \(github\.event_name == 'pull_request' "
                                   r"\|\| github\.event_name == 'merge_group'\)$")

    def test_preview_plan_picks_brands_without_a_checkout(self):
        everything = ['wootc', 'tunaos', 'aurora', 'bazzite', 'bluefin']
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(self.pick_brands(empty, EVENT='push', CALL_BRAND='tunaos'), ['tunaos'])
            for event in ('release', 'workflow_dispatch', 'schedule'):
                with self.subTest(event=event):
                    self.assertEqual(self.pick_brands(empty, EVENT=event), everything)

    def test_preview_plan_adds_the_brands_a_pull_request_changes(self):
        with tempfile.TemporaryDirectory() as repo:
            def git(*args):
                subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                '-c', 'commit.gpgsign=false', *args], cwd=repo, check=True)
            git('init', '-q')
            git('commit', '-q', '--allow-empty', '-m', 'base')
            # Only windows/app/branding counts, not the same path elsewhere.
            for name in ('windows/app/branding/bazzite/brand.json', 'app/branding/aurora/brand.json'):
                path = Path(repo) / name
                path.parent.mkdir(parents=True)
                path.write_text('{}')
            git('add', '.')
            git('commit', '-q', '-m', 'change')
            self.assertEqual(self.pick_brands(repo, EVENT='pull_request'), ['wootc', 'bazzite'])
            self.assertEqual(self.pick_brands(repo, EVENT='merge_group'), ['wootc', 'bazzite'])

    def test_shared_fixture_changes_run_the_tests_that_read_them(self):
        # A fixture that both the shell and the engine test holds their wire
        # contract. A change to it alone must run both sides (#605).
        filters = block((WORKFLOWS / 'pr.yml').read_text(), 'filters: |')
        fixtures = set()
        for project in (ROOT / 'shell').glob('*/*.csproj'):
            fixtures.update(re.findall(r'tests/unit/fixtures/([\w-]+)/', project.read_text()))
        self.assertIn('native-install-plan', fixtures)
        preview = block(filters, 'windows-winui-preview:')
        for name in sorted(fixtures):
            with self.subTest(filter='windows-winui-preview', fixture=name):
                self.assertIn(f"- 'windows/tests/unit/fixtures/{name}/**'", preview)

        # The process tests in recovery_processes_windows_test.go need Windows,
        # and only this lane runs the full windows/app module there.
        for name in ('logon_open', 'recovery_processes'):
            with self.subTest(filter='windows-winui-preview', source=name):
                self.assertIn(f"- 'windows/app/{name}*'", preview)

        # The Windows job runs only the Go tests that its -run pattern selects.
        workflow = (WORKFLOWS / 'windows-native-original-user.yml').read_text()
        selected = re.compile(re.search(r"go test .*-run '([^']+)'", workflow).group(1))
        original_user = block(filters, 'windows-native-original-user:')
        read = set()
        for source in (ROOT / 'app').glob('*_test.go'):
            for test in re.split(r'(?m)^(?=func )', source.read_text()):
                name = re.match(r'func (Test\w+)', test)
                if name and selected.search(name.group(1)):
                    read.update(re.findall(r'fixtures(?:/|", ")([\w-]+)', test))
        self.assertIn('native-install-plan', read)
        for name in sorted(read):
            with self.subTest(filter='windows-native-original-user', fixture=name):
                self.assertIn(f"- 'windows/tests/unit/fixtures/{name}/**'", original_user)

    def run_apt_step(self, script, sources, down):
        """Run a step against fake apt sources; update fails if one uses `down`."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            parts, tools = tmp / 'sources.list.d', tmp / 'bin'
            parts.mkdir()
            tools.mkdir()
            for name, text in sources.items():
                (parts / name).write_text(text)
            stubs = {'sudo': 'exec "$@"', 'sleep': 'exit 0', 'flatpak': 'exit 0',
                     'apt-get': 'case " $* " in *" update "*) ! grep -rqF "$DOWN" "$PARTS" ;; esac'}
            for name, body in stubs.items():
                (tools / name).write_text(f'#!/bin/bash\n{body}\n')
                (tools / name).chmod(0o755)
            self.assertIn('/etc/apt/sources.list.d', script)
            result = subprocess.run(
                ['bash', '-e', '-c', script.replace('/etc/apt/sources.list.d', str(parts))],
                capture_output=True, text=True,
                env={**os.environ, 'PATH': f'{tools}:{os.environ["PATH"]}', 'DOWN': down,
                     'PARTS': str(parts), 'BUNDLE': 'test.flatpak', 'APP': 'org.example.Test'})
            return result.returncode, {path.name for path in parts.iterdir()}

    def test_apt_updates_survive_only_a_microsoft_package_server_outage(self):
        ubuntu = {'ubuntu.sources': 'Types: deb\nURIs: http://archive.ubuntu.com/ubuntu/\n'}
        microsoft = {'microsoft-prod.list': 'deb https://packages.microsoft.com/ubuntu/24.04/prod noble main\n',
                     'azure-cli.sources': 'Types: deb\nURIs: https://packages.microsoft.com/repos/azure-cli/\n'}
        for name in ('linux.yml', 'windows-ci.yml'):
            steps = [step for step in re.split(r'(?m)^(?=      - )', (WORKFLOWS / name).read_text())
                     if re.search(r'apt-get\b.*\bupdate\b', step)]
            self.assertTrue(steps, f'{name} has no apt-get update step')
            for step in steps:
                with self.subTest(workflow=name, step=step.splitlines()[0].strip()):
                    script = block(step, 'run: |')
                    code, left = self.run_apt_step(script, ubuntu | microsoft, 'packages.microsoft.com')
                    self.assertEqual((code, left), (0, set(ubuntu)))
                    # A runner image without the Microsoft sources works too.
                    self.assertEqual(self.run_apt_step(script, ubuntu, 'packages.microsoft.com')[0], 0)
                    self.assertNotEqual(self.run_apt_step(script, ubuntu | microsoft, 'archive.ubuntu.com')[0], 0)


if __name__ == '__main__':
    unittest.main()
