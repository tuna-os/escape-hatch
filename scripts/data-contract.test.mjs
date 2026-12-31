import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { DATA, DOC, check, render } from './data-contract.mjs';

const load = () => JSON.parse(readFileSync(DATA, 'utf8'));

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
  'an assertion the fixture does not have': (d) => (d.cells['windows-keep'].files.evidence.assertion = 'no-such-assertion'),
  'a fixture file that is gone': (d) => (d.cells['windows-keep'].files.evidence.file = 'windows/tests/e2e/gone.py'),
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
