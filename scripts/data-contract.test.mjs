import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { DATA, DOC, check, render } from './data-contract.mjs';

const load = () => JSON.parse(readFileSync(DATA, 'utf8'));
const source = (file) => readFileSync(new URL(`../${file}`, import.meta.url), 'utf8');
const PY = 'windows/tests/e2e/migration-check.py';
const LIVED_IN = 'bootc-migrate/tests/lived-in.sh';
const E2E = 'bootc-migrate/tests/run-e2e.sh';

test('every carried cell and proven login has evidence that still exists', () => {
  assert.deepEqual(check(load()), []);
});

test('the published doc is the one generated from the data', () => {
  assert.equal(readFileSync(DOC, 'utf8'), render(load()));
});

for (const [name, breakIt] of Object.entries({
  'a carried cell without evidence': (d) => delete d.cells['windows-keep'].files.evidence,
  'a run that is not recorded': (d) => (d.cells['windows-keep'].files.evidence.run = 'nope'),
  'a run id that is not a number': (d) => (d.runs['windows-gate'].id = 'latest'),
  'a line the fixture does not have': (d) => d.cells['windows-keep'].files.evidence.checks[PY].push('no-such-assertion'),
  'a line that is only part of a fixture line': (d) => d.cells['windows-keep'].files.evidence.checks[PY].push('unbound'),
  'a line that occurs twice': (d) => d.cells['windows-keep'].files.evidence.checks[PY].push('problems = []'),
  'evidence that cites no line': (d) => (d.cells['windows-keep'].files.evidence.checks = {}),
  'a fixture file that is gone': (d) => (d.cells['windows-keep'].files.evidence.checks = { 'windows/tests/e2e/gone.py': ['x'] }),
  'a missing cell': (d) => delete d.cells['macos-usb'].wifi,
  'an unknown status': (d) => (d.cells['macos-usb'].wifi.status = 'planned'),
  'a proven login without evidence': (d) => delete d.firstLogin['windows-keep'].evidence,
  'a path without a login outcome': (d) => delete d.firstLogin['linux-replace'],
})) {
  test(`the check refuses ${name}`, () => {
    const data = load();
    breakIt(data);
    assert.notDeepEqual(check(data), []);
  });
}

// Each fixture function behind a carried cell or proven login, emptied in turn.
const python = (name) => [new RegExp(`^def ${name}\\(.*\\n(?:(?:[ \\t].*)?\\n)+`, 'm'), `def ${name}():\n    return\n\n`];
const shell = (name, indent = '') => [new RegExp(`^${indent}${name}\\(\\) \\{\\n[\\s\\S]*?^${indent}\\}$`, 'm'), `${name}() { :; }`];
for (const [file, name, [body, empty]] of [
  ...['check_account', 'check_fullname', 'check_folders', 'check_wifi', 'check_flatpaks', 'check_developer', 'judge_git']
    .map((name) => [PY, name, python(name)]),
  ['windows/tests/e2e/remove-windows-check.py', 'check', python('check')],
  [LIVED_IN, 'assert_lived_in', shell('assert_lived_in')],
  [LIVED_IN, 'assert_password_login', shell('assert_password_login')],
  [E2E, 'assert_package_install', shell('assert_package_install')],
  [E2E, 'check_committed', shell('check_committed', '        ')],
]) {
  test(`the check refuses a fixture whose ${name} does nothing`, () => {
    const emptied = source(file).replace(body, empty);
    assert.notEqual(emptied, source(file));
    assert.notDeepEqual(check(load(), (f) => (f === file ? emptied : source(f))), []);
  });
}

test('a change to any cited fixture runs this check in CI', () => {
  const data = load();
  const cited = [...Object.values(data.cells).flatMap(Object.values), ...Object.values(data.firstLogin)]
    .flatMap((entry) => Object.keys(entry.evidence?.checks ?? {}));
  for (const workflow of ['.github/workflows/pr.yml', '.github/workflows/scripts.yml']) {
    const text = source(workflow);
    for (const file of cited) assert.ok(text.includes(`- '${file}'`), `${workflow} does not watch ${file}`);
  }
});
