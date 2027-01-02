#!/usr/bin/env python3
"""The E2E checks for "switch and keep" (lib/switch-keep.sh, #948).

The guest scripts run here for real, against a fake efibootmgr and systemctl.
A restart of the fake guest changes its boot id and starts the entry that the
fake firmware would start: BootNext when set, else the first in BootOrder.
"""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / 'tests/e2e/lib/switch-keep.sh'

LINUX = 'Boot0004* wootc\tHD(1,GPT,aa)/File(\\EFI\\fedora\\shimx64.efi)'
WINDOWS = 'Boot0000* Windows Boot Manager\tHD(1,GPT,aa)/File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)'

FAKE_EFIBOOTMGR = '''#!/usr/bin/env python3
import os, sys
root = os.environ['FAKE']
path = lambda name: os.path.join(root, name)
read = lambda name: open(path(name)).read().strip()
args = sys.argv[1:]
if args == ['-v']:
    if os.path.exists(path('efi-fail-once')):
        os.remove(path('efi-fail-once'))
        sys.exit(1)
    print('BootCurrent: ' + read('current'))
    if os.path.exists(path('next')):
        print('BootNext: ' + read('next'))
    print('BootOrder: ' + read('order'))
    print(read('entries'))
elif args == ['-N']:
    os.remove(path('next'))
elif len(args) == 2 and args[0] == '-n':
    open(path('next'), 'w').write(args[1])
elif len(args) == 2 and args[0] == '-o':
    open(path('order'), 'w').write(args[1])
else:
    sys.exit(2)
'''

FAKE_NMCLI = '''#!/bin/sh
echo "$*" >> "$FAKE/nmcli.log"
case "$*" in
    "networking off") [ -e "$FAKE/nmcli-stays-on" ] || echo disabled > "$FAKE/net" ;;
    "networking on") echo enabled > "$FAKE/net" ;;
    networking) cat "$FAKE/net" 2>/dev/null || echo enabled ;;
esac
'''

FAKE_IP = '''#!/bin/sh
echo "$*" >> "$FAKE/ip.log"
up() { [ -e "$FAKE/ip-$1-down" ] || echo "$1"; }
case "$*" in
    "-o link show up") { echo "1: lo: <LOOPBACK>"; up eth0 | sed 's/.*/2: &: <UP>/'; [ -e "$FAKE/ip-lo-only" ] || up wlan0 | sed 's/.*/3: &: <UP>/'; } ;;
    "-o link show") printf '1: lo: <LOOPBACK>\\n2: eth0: <UP>\\n3: wlan0@if9: <UP>\\n' ;;
    "link set eth0 down") [ -e "$FAKE/ip-refuses" ] || touch "$FAKE/ip-eth0-down" ;;
    "link set wlan0 down") [ -e "$FAKE/ip-refuses" ] || touch "$FAKE/ip-wlan0-down" ;;
    "link set eth0 up") rm -f "$FAKE/ip-eth0-down" ;;
    "link set wlan0 up") rm -f "$FAKE/ip-wlan0-down" ;;
esac
'''

FAKE_SYSTEMCTL = '''#!/bin/sh
case "$1" in
    show) cat "$FAKE/unit" ;;
    reboot)
        [ -e "$FAKE/next" ] && echo had-bootnext >> "$FAKE/restarts" || echo no-bootnext >> "$FAKE/restarts"
        if [ -e "$FAKE/next" ]; then n=$(cat "$FAKE/next"); rm "$FAKE/next"; else n=$(cut -d, -f1 "$FAKE/order"); fi
        echo "$n" > "$FAKE/current"
        echo second > "$FAKE/boot_id"
        if [ -e "$FAKE/lost-at-reboot" ]; then touch "$FAKE/lost"; fi ;;
esac
'''

HARNESS = r'''
step() { :; }
info() { :; }
vm_screendump() { : > "$ARTIFACT_DIR/$1.png"; }
capture_vm_diagnostics() {
    { head -c 3000000 /dev/zero; echo serial-end; } > "$ARTIFACT_DIR/qemu.pty"
    echo 'VM status: running' > "$ARTIFACT_DIR/qemu-status.txt"
}
product_pass() { echo "PASS $1"; }
product_fail() { echo "FAIL $*"; }
infra_fail() { echo "INFRA $*"; }
deadline_in() { echo $(( $(date +%s) + $1 )); }
past_deadline() { [ "$(date +%s)" -ge "$1" ]; }
windows_booted() { [ "$(cat "$FAKE/current")" = 0000 ]; }
qga_windows_probe() { windows_booted; }
qga_call() {
    windows_booted && return 1
    [ -e "$FAKE/lost" ] && return 1
    local script="${4//\/proc\/sys\/kernel\/random\/boot_id/$FAKE/boot_id}"
    script="${script//\"wootc_go_back\", \"\/var\/usrlocal\/bin\/wootc-go-back-windows\"/\"wootc_go_back\", \"$FAKE/explain.py\"}"
    script="${script//\/var\/usrlocal\/bin\/wootc-go-back-windows/$FAKE/go-back}"
    script="${script//\/var\/usrlocal\/share\/applications\/wootc-go-back-windows.desktop/$FAKE/go-back.desktop}"
    script="${script//\/etc\/polkit-1\/actions\/org.tunaos.wootc.policy/$FAKE/go-back.policy}"
    "$2" "$3" "$script"
}
qga_linux_probe() { [ ! -e "$FAKE/lost" ] && ! windows_booted; }
qga_wait_windows() {
    local end=$(( $(date +%s) + $1 ))
    while ! windows_booted; do
        past_deadline "$end" && return 1
        sleep 0.1
    done
}
# A plain Windows restart: the firmware starts the first entry of BootOrder.
qga_powershell() {
    windows_booted || return 1
    [ -e "$FAKE/windows-restart-stays" ] && return 0
    cut -d, -f1 "$FAKE/order" > "$FAKE/current"
    echo third > "$FAKE/boot_id"
}
reset_vm() { :; }
source "$LIB"
switch_keep_check reset_vm
echo "rc=$?"
'''

FAKE_EXPLAIN = '''def explain(state, drive="unknown"):
    return "\\n\\n".join(("reason of " + state, "drive is " + drive, "recovery step"))
'''

FAKE_GO_BACK = '''#!/bin/sh
# Like wootc-go-back-windows --go: the fixture run (EFIBOOTMGR set) refuses.
if [ -n "$EFIBOOTMGR" ]; then
    if [ -e "$FAKE/go-back-restarts-on-fixture" ]; then
        efibootmgr -n 0000
        echo '{"state": "restarting", "drive": "found", "message": "The computer restarts into Windows now."}'
        exit 0
    fi
    [ -e "$FAKE/go-back-efi-unreadable" ] && touch "$FAKE/efi-fail-once"
    [ -e "$FAKE/go-back-leaves-bootnext" ] && echo 0000 > "$FAKE/next"
    case "$("$EFIBOOTMGR" -v)" in *Microsoft*) state=entry-broken ;; *) state=entry-missing ;; esac
    message=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import explain; print(explain.explain(sys.argv[2], "found"), end="")' "$FAKE" "$state")
    [ -e "$FAKE/go-back-raw-error" ] && message="efibootmgr: could not read the list"
    [ -e "$FAKE/go-back-generic-error" ] && message="exit status 1"
    python3 -c 'import json, sys; print(json.dumps({"state": sys.argv[1], "drive": "found", "message": sys.argv[2]}))' "$state" "$message"
    exit 1
fi
efibootmgr -n 0000 || exit 1
echo '{"state": "restarting", "drive": "found", "message": "The computer restarts into Windows now."}'
[ -e "$FAKE/go-back-no-restart" ] || systemctl reboot
'''

ALL_PASSES = ['switch-keep-default', 'switch-keep-restart', 'switch-keep-go-back-refusal',
              'switch-keep-go-back', 'switch-keep-round-trip']

DONE = ('LoadState=loaded\nActiveState=inactive\nResult=success\nExecMainStatus=0\n'
        'ExecMainStartTimestampMonotonic=12345\n')


class SwitchKeepCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, body in (('efibootmgr', FAKE_EFIBOOTMGR), ('systemctl', FAKE_SYSTEMCTL),
                           ('journalctl', '#!/bin/sh\n')):
            self.put(name, body)
            (self.root / name).chmod(0o755)
        self.put('current', '0004')
        self.put('order', '0004,0000')
        self.put('entries', WINDOWS + '\n' + LINUX)
        self.put('boot_id', 'first')
        self.put('unit', DONE)
        self.put('go-back', FAKE_GO_BACK)
        (self.root / 'go-back').chmod(0o755)
        self.put('explain.py', FAKE_EXPLAIN)
        self.put('go-back.desktop', '')
        self.put('go-back.policy', '')
        for name, body in (('nmcli', FAKE_NMCLI), ('ip', FAKE_IP)):
            self.put(name, body)
            (self.root / name).chmod(0o755)

    def put(self, name, text):
        (self.root / name).write_text(text)

    def check(self):
        env = dict(os.environ, PATH=f'{self.root}:{os.environ["PATH"]}', FAKE=str(self.root),
                   LIB=str(LIB), ARTIFACT_DIR=str(self.root), WOOTC_E2E_SWITCH_KEEP_POLL_SECS='0',
                   WOOTC_E2E_SWITCH_KEEP_UNIT_SECS='1', WOOTC_E2E_SWITCH_KEEP_BOOT_SECS='5')
        return subprocess.run(['bash', '-c', HARNESS], env=env, capture_output=True, text=True,
                              timeout=60).stdout

    def passes(self, out):
        return [line.split()[1] for line in out.splitlines() if line.startswith('PASS ')]

    def next_boot(self):
        return (self.root / 'next').read_text().strip() if (self.root / 'next').exists() else None

    def records(self, out, kind):
        return [line for line in out.splitlines() if line.startswith(kind + ' ')]

    def assert_only_infra(self, out):
        self.assertEqual(self.records(out, 'FAIL'), [])
        self.assertTrue(self.records(out, 'INFRA'), out)
        self.assertIn('rc=1', out)

    def test_an_agent_that_never_answers_is_not_a_product_failure(self):
        self.put('lost', '')
        out = self.check()
        self.assertEqual(self.passes(out), [])
        self.assert_only_infra(out)

    def test_an_agent_lost_at_the_restart_is_not_a_product_failure(self):
        self.put('lost-at-reboot', '')
        out = self.check()
        self.assertEqual(self.passes(out), ['switch-keep-default'])
        self.assert_only_infra(out)

    def assert_restart_evidence(self):
        self.assertTrue((self.root / 'switch-keep-restart-failed.png').exists())
        serial = (self.root / 'switch-keep-serial-tail.txt').read_bytes()
        self.assertTrue(serial.endswith(b'serial-end\n'))
        self.assertLessEqual(len(serial), 2 * 1024 * 1024)
        self.assertIn('VM status', (self.root / 'switch-keep-qemu-status.txt').read_text())

    def test_a_restart_with_no_new_boot_keeps_the_screen_serial_and_status(self):
        self.put('lost-at-reboot', '')
        self.check()
        self.assert_restart_evidence()

    def test_a_restart_into_windows_keeps_the_screen_serial_and_status(self):
        self.put('systemctl', FAKE_SYSTEMCTL.replace('echo "$n" > "$FAKE/current"', 'echo 0000 > "$FAKE/current"'))
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assert_restart_evidence()

    def test_a_guest_that_cannot_list_the_entries_to_arm_windows_is_not_a_product_failure(self):
        self.put('efibootmgr', '#!/bin/sh\nexit 1\n')
        self.assert_only_infra(self.check())

    def test_a_refused_bootnext_is_a_product_failure(self):
        self.put('efibootmgr', FAKE_EFIBOOTMGR.replace("args[0] == '-n':\n", "args[0] == '-n':\n    sys.exit(1)\n"))
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertIn('rc=1', out)

    def test_a_unit_that_answers_but_never_finishes_is_a_product_failure(self):
        self.put('unit', DONE.replace('=inactive', '=activating'))
        out = self.check()
        self.assertEqual(self.passes(out), [])
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertEqual(self.records(out, 'INFRA'), [])

    def test_linux_first_and_windows_listed_passes_and_arms_windows(self):
        out = self.check()
        self.assertEqual(self.passes(out), ALL_PASSES)
        self.assertNotIn('FAIL', out)
        self.assertIn('rc=0', out)
        self.assertEqual(self.next_boot(), '0000')

    def test_a_run_of_go_back_passes_with_the_network_off_and_a_round_trip(self):
        out = self.check()
        self.assertEqual(self.records(out, 'FAIL') + self.records(out, 'INFRA'), [])
        self.assertEqual((self.root / 'nmcli.log').read_text().split('\n')[:3],
                         ['networking off', 'networking', 'networking on'])
        self.assertEqual((self.root / 'restarts').read_text().split(), ['no-bootnext', 'had-bootnext'])

    def assert_go_back_stops_after(self, out, passes):
        self.assertEqual(self.passes(out), passes)
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertEqual(self.records(out, 'INFRA'), [])
        self.assertIn('rc=0', out)
        self.assertEqual(self.next_boot(), '0000')

    def assert_missing_is_a_product_failure(self, name):
        (self.root / name).unlink()
        self.assert_go_back_stops_after(self.check(), ['switch-keep-default', 'switch-keep-restart'])

    def test_a_missing_program_is_a_product_failure(self):
        self.assert_missing_is_a_product_failure('go-back')

    def test_a_missing_menu_entry_is_a_product_failure(self):
        self.assert_missing_is_a_product_failure('go-back.desktop')

    def test_a_missing_polkit_action_is_a_product_failure(self):
        self.assert_missing_is_a_product_failure('go-back.policy')

    def test_a_go_back_that_restarts_on_a_broken_entry_is_a_product_failure(self):
        self.put('go-back-restarts-on-fixture', '')
        out = self.check()
        self.assertEqual(self.passes(out), ['switch-keep-default', 'switch-keep-restart'])
        self.assertTrue(self.records(out, 'FAIL'), out)

    def test_a_refusal_in_raw_tool_words_is_a_product_failure(self):
        self.put('go-back-raw-error', '')
        self.assert_go_back_stops_after(self.check(), ['switch-keep-default', 'switch-keep-restart'])

    def test_a_refusal_with_a_generic_message_is_a_product_failure(self):
        self.put('go-back-generic-error', '')
        self.assert_go_back_stops_after(self.check(), ['switch-keep-default', 'switch-keep-restart'])

    def test_a_refusal_that_leaves_bootnext_set_is_a_product_failure(self):
        self.put('go-back-leaves-bootnext', '')
        self.assert_go_back_stops_after(self.check(), ['switch-keep-default', 'switch-keep-restart'])

    def test_a_refusal_that_exits_zero_is_a_product_failure(self):
        self.put('go-back', FAKE_GO_BACK.replace('    exit 1\nfi', '    exit 0\nfi', 1))
        self.assert_go_back_stops_after(self.check(), ['switch-keep-default', 'switch-keep-restart'])

    def test_a_go_back_that_does_not_start_windows_is_a_product_failure(self):
        self.put('go-back-no-restart', '')
        self.assert_go_back_stops_after(
            self.check(), ['switch-keep-default', 'switch-keep-restart', 'switch-keep-go-back-refusal'])

    def test_a_go_back_that_does_not_start_windows_leaves_the_network_on(self):
        self.put('go-back-no-restart', '')
        self.check()
        self.assertEqual((self.root / 'nmcli.log').read_text().split('\n')[-2], 'networking on')

    def test_without_nmcli_a_go_back_that_does_not_start_windows_leaves_the_links_up(self):
        self.without_nmcli()
        self.put('go-back-no-restart', '')
        self.check()
        self.assertFalse((self.root / 'ip-eth0-down').exists())
        self.assertFalse((self.root / 'ip-wlan0-down').exists())

    def test_a_windows_restart_that_stays_in_windows_is_a_product_failure(self):
        self.put('windows-restart-stays', '')
        out = self.check()
        self.assertEqual(self.passes(out), ['switch-keep-default', 'switch-keep-restart',
                                            'switch-keep-go-back-refusal', 'switch-keep-go-back'])
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertEqual(self.records(out, 'INFRA'), [])
        self.assertIn('rc=0', out)

    def linux_boots_again(self):
        """Linux is started later in the run, by the firmware's BootOrder."""
        (self.root / 'current').write_text(self.order().split(',')[0])

    def test_a_windows_restart_that_stays_in_windows_leaves_the_network_on_for_the_next_linux_boot(self):
        self.put('windows-restart-stays', '')
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.linux_boots_again()
        self.assertEqual((self.root / 'net').read_text().strip(), 'enabled')

    def test_without_nmcli_a_windows_restart_that_stays_in_windows_leaves_the_links_up(self):
        self.without_nmcli()
        self.put('windows-restart-stays', '')
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.linux_boots_again()
        self.assertFalse((self.root / 'ip-eth0-down').exists())
        self.assertFalse((self.root / 'ip-wlan0-down').exists())

    def test_a_round_trip_that_leaves_windows_first_is_a_product_failure(self):
        self.put('go-back', FAKE_GO_BACK.replace(
            'systemctl reboot', 'echo 0000,0004 > "$FAKE/order"; systemctl reboot'))
        out = self.check()
        self.assertNotIn('switch-keep-round-trip', self.passes(out))
        self.assertTrue(self.records(out, 'FAIL'), out)

    def test_a_guest_that_never_answers_after_go_back_is_not_a_product_failure(self):
        self.put('go-back', FAKE_GO_BACK.replace('systemctl reboot', 'touch "$FAKE/lost"'))
        out = self.check()
        self.assertEqual(self.passes(out), ['switch-keep-default', 'switch-keep-restart', 'switch-keep-go-back-refusal'])
        self.assertEqual(self.records(out, 'FAIL'), [])
        self.assertTrue(self.records(out, 'INFRA'), out)

    def test_an_unreadable_firmware_in_the_refusal_check_is_a_product_failure(self):
        self.put('go-back-efi-unreadable', '')
        out = self.check()
        self.assertEqual(self.passes(out), ['switch-keep-default', 'switch-keep-restart'])
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertEqual(self.records(out, 'INFRA'), [])
        # The unreadable firmware was met: the one failure of efibootmgr was used up.
        self.assertFalse((self.root / 'efi-fail-once').exists())

    def without_nmcli(self):
        (self.root / 'nmcli').unlink()
        self.assertNotIn('nmcli', subprocess.run(
            ['bash', '-c', 'command -v nmcli'], env=dict(os.environ, PATH=f'{self.root}:/usr/bin:/bin'),
            capture_output=True, text=True).stdout)

    def test_without_nmcli_the_ip_fallback_confirms_offline_and_brings_the_links_back(self):
        self.without_nmcli()
        out = self.check()
        self.assertEqual(self.passes(out), ALL_PASSES)
        self.assertEqual(self.records(out, 'FAIL') + self.records(out, 'INFRA'), [])
        log = (self.root / 'ip.log').read_text()
        self.assertIn('link set eth0 down', log)
        self.assertIn('link set wlan0 up', log)
        self.assertFalse((self.root / 'ip-eth0-down').exists())
        self.assertFalse((self.root / 'ip-wlan0-down').exists())
        self.assertNotIn('link set lo', log)

    def assert_offline_not_confirmed(self):
        out = self.check()
        self.assertEqual(self.passes(out), ['switch-keep-default', 'switch-keep-restart', 'switch-keep-go-back-refusal'])
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertEqual(self.records(out, 'INFRA'), [])
        self.assertEqual((self.root / 'restarts').read_text().split(), ['no-bootnext'])

    def test_without_nmcli_and_with_links_that_stay_up_go_back_fails(self):
        self.without_nmcli()
        self.put('ip-refuses', '')
        self.assert_offline_not_confirmed()

    def test_a_network_that_nmcli_does_not_report_disabled_fails_go_back(self):
        self.put('nmcli-stays-on', '')
        self.assert_offline_not_confirmed()

    def later_restart(self):
        """A restart the run makes after the return used up BootNext."""
        (self.root / 'next').unlink(missing_ok=True)
        subprocess.run([str(self.root / 'systemctl'), 'reboot'], check=True,
                       env=dict(os.environ, FAKE=str(self.root)))
        return (self.root / 'current').read_text().strip()

    def order(self):
        return (self.root / 'order').read_text().strip()

    def test_a_later_restart_starts_windows_and_keeps_every_entry(self):
        self.put('order', '0004,0007,0000,0009')
        out = self.check()
        self.assertEqual(self.passes(out), ALL_PASSES)
        self.assertEqual(self.records(out, 'FAIL'), [])
        self.assertIn('rc=0', out)
        self.assertEqual(self.order(), '0000,0004,0007,0009')
        self.assertEqual(self.later_restart(), '0000')

    def test_a_later_restart_starts_windows_after_a_failed_assertion_too(self):
        self.put('unit', DONE.replace('=inactive', '=failed'))
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertIn('rc=0', out)
        self.assertEqual(self.later_restart(), '0000')

    def test_a_refused_boot_order_is_a_product_failure(self):
        self.put('efibootmgr', FAKE_EFIBOOTMGR.replace("args[0] == '-o':\n", "args[0] == '-o':\n    sys.exit(1)\n"))
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertIn('rc=1', out)

    def test_a_boot_order_that_does_not_read_back_is_a_product_failure(self):
        self.put('efibootmgr', FAKE_EFIBOOTMGR.replace("open(path('order'), 'w').write(args[1])", 'pass'))
        out = self.check()
        self.assertTrue(self.records(out, 'FAIL'), out)
        self.assertIn('rc=1', out)

    def test_the_restart_has_no_bootnext(self):
        self.put('next', '0004')
        self.assertIn('switch-keep-restart', self.passes(self.check()))
        self.assertEqual((self.root / 'restarts').read_text().split()[0], 'no-bootnext')

    def test_windows_still_first_fails_without_a_restart(self):
        self.put('order', '0000,0004')
        out = self.check()
        self.assertEqual(self.passes(out), [])
        self.assertIn('FAIL', out)
        self.assertFalse((self.root / 'restarts').exists())
        self.assertIn('rc=0', out)
        self.assertEqual(self.next_boot(), '0000')

    def test_windows_entry_missing_fails(self):
        self.put('entries', LINUX)
        self.put('order', '0004')
        out = self.check()
        self.assertEqual(self.passes(out), [])
        self.assertIn('FAIL', out)
        self.assertIn('rc=1', out)

    def test_windows_entry_dropped_from_the_boot_list_fails(self):
        self.put('order', '0004')
        self.assertEqual(self.passes(self.check()), [])

    def test_booted_entry_that_is_not_a_linux_loader_fails(self):
        self.put('entries', WINDOWS + '\nBoot0004* UEFI Disk\tPciRoot(0x0)/Pci(0x1,0x0)')
        self.assertEqual(self.passes(self.check()), [])

    def test_a_unit_that_did_not_finish_fails_even_with_linux_first(self):
        for unit in (DONE.replace('Result=success', 'Result=exit-code').replace('=inactive', '=failed'),
                     DONE.replace('=12345', '=0'), 'LoadState=not-found\nActiveState=inactive\n'):
            with self.subTest(unit=unit):
                self.put('unit', unit)
                out = self.check()
                self.assertEqual(self.passes(out), [])
                self.assertIn('FAIL', out)


class SwitchKeepOptions(unittest.TestCase):
    def valid(self, **variables):
        env = dict(PATH=os.environ['PATH'], LIB=str(LIB), SWITCH_KEEP='true', GUI_INSTALL='false',
                   **variables)
        script = 'source "$LIB"; switch_keep_options_valid'
        return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True).returncode == 0

    def test_the_default_run_is_accepted(self):
        self.assertTrue(self.valid())

    def test_other_install_paths_and_boot_orders_are_refused(self):
        for variable in ('RUN_PHASE3', 'REPLACE_WINDOWS', 'REMOVE_WINDOWS'):
            with self.subTest(variable=variable):
                env = {variable: 'true'}
                self.assertFalse(subprocess.run(
                    ['bash', '-c', 'source "$LIB"; switch_keep_options_valid'],
                    env=dict(PATH=os.environ['PATH'], LIB=str(LIB), SWITCH_KEEP='true', **env),
                    capture_output=True).returncode == 0)
        for variable, value in (('WOOTC_E2E_BITLOCKER', 'on'), ('WOOTC_E2E_UNINSTALL', '1')):
            with self.subTest(variable=variable):
                self.assertFalse(self.valid(**{variable: value}))

    def test_a_gui_install_is_accepted(self):
        env = dict(PATH=os.environ['PATH'], LIB=str(LIB), SWITCH_KEEP='true', GUI_INSTALL='true')
        self.assertEqual(subprocess.run(
            ['bash', '-c', 'source "$LIB"; switch_keep_options_valid'], env=env).returncode, 0)

    def test_gui_installs_that_cannot_restart_linux_alone_are_refused(self):
        # A passphrase prompt stops the restart; the refusal cell installs nothing.
        for variable in ('LUKS_INSTALL', 'SMALL_ESP_REFUSAL'):
            with self.subTest(variable=variable):
                env = dict(PATH=os.environ['PATH'], LIB=str(LIB), SWITCH_KEEP='true',
                           GUI_INSTALL='true', **{variable: 'true'})
                self.assertNotEqual(subprocess.run(
                    ['bash', '-c', 'source "$LIB"; switch_keep_options_valid'],
                    env=env, capture_output=True).returncode, 0)

    def test_a_run_without_the_input_refuses_nothing(self):
        env = dict(PATH=os.environ['PATH'], LIB=str(LIB), SWITCH_KEEP='false', RUN_PHASE3='true')
        self.assertEqual(subprocess.run(
            ['bash', '-c', 'source "$LIB"; switch_keep_options_valid'], env=env).returncode, 0)


class SwitchKeepWiring(unittest.TestCase):
    def test_the_step_that_runs_the_e2e_gets_the_input(self):
        hosted = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
        step = hosted[hosted.index('- name: Run the E2E'):]
        step = step[:step.index('bash run-e2e.sh "$WOOTC_TARGET_IMAGE"')]
        self.assertIn('WOOTC_E2E_SWITCH_KEEP: ${{ inputs.switch_keep', step)

    def test_the_evidence_gets_a_small_artifact_of_its_own(self):
        hosted = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
        steps = re.split(r'^ {6}- ', hosted, flags=re.M)
        sanitizer = next(i for i, step in enumerate(steps) if re.search(r'^ +id: safe_logs$', step, re.M))
        own = [i for i, step in enumerate(steps)
               if re.search(r'^ +name: e2e-switch-keep-run-\$\{\{ github\.run_id \}\}$', step, re.M)]
        self.assertEqual(len(own), 1)
        self.assertGreater(own[0], sanitizer)
        upload = steps[own[0]]
        self.assertIn('uses: actions/upload-artifact@', upload)
        # always(): a failed run is the one whose evidence is needed.
        condition = re.search(r'^ +if: (.*)$', upload, re.M)[1]
        self.assertEqual({part.strip() for part in condition.split('&&')},
                         {'always()', 'inputs.switch_keep', "steps.safe_logs.outcome == 'success'"})
        paths = re.search(r'^ +path: \|\n((?: {12}.*\n)+)', upload, re.M)[1].split()
        self.assertEqual(paths, ['/tmp/evidence/*/results.jsonl',
                                 '/tmp/evidence/*/switch-keep-efibootmgr.txt',
                                 '/tmp/evidence/*/switch-keep-before-restart.txt',
                                 '/tmp/evidence/*/switch-keep-after-restart.txt',
                                 '/tmp/evidence/*/switch-keep-restarted.png',
                                 '/tmp/evidence/*/switch-keep-restarted.ppm',
                                 '/tmp/evidence/*/switch-keep-restart-failed.png',
                                 '/tmp/evidence/*/switch-keep-restart-failed.ppm',
                                 '/tmp/evidence/*/switch-keep-serial-tail.txt',
                                 '/tmp/evidence/*/switch-keep-qemu-status.txt'])


if __name__ == '__main__':
    unittest.main()
