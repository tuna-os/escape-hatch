// The data-preservation contract (docs/data-contract.json): check it and
// generate docs/data-contract.md. `node scripts/data-contract.mjs` writes the doc.
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
export const DATA = join(ROOT, 'docs/data-contract.json');
export const DOC = join(ROOT, 'docs/data-contract.md');
const STATUS = { carried: 'Carried', 'not-carried': 'Not carried', unproven: 'Unproven' };

const readFixture = (file) => (existsSync(join(ROOT, file)) ? readFileSync(join(ROOT, file), 'utf8') : null);

// Each cited string is a whole fixture line (indentation aside) and must occur
// exactly once: a substring would also match a comment, the seed step or the
// dispatch list, and so survive the removal of the assertion.
function checkEvidence(data, where, evidence, read) {
  if (!evidence) return [`${where}: no evidence`];
  const problems = [];
  const run = data.runs[evidence.run];
  if (!run || !/^\d+$/.test(run.id)) problems.push(`${where}: no recorded run id`);
  const checks = Object.entries(evidence.checks ?? {});
  if (!checks.length) problems.push(`${where}: no cited assertion`);
  for (const [file, cited] of checks) {
    const text = read(file);
    if (text === null) {
      problems.push(`${where}: no fixture file ${file}`);
      continue;
    }
    if (!cited.length) problems.push(`${where}: no cited assertion in ${file}`);
    const lines = text.split('\n').map((line) => line.trim());
    for (const wanted of cited) {
      const found = lines.filter((line) => line === wanted).length;
      if (found !== 1) problems.push(`${where}: ${file} has ${found} lines, not 1, that read: ${wanted}`);
    }
  }
  return problems;
}

export function check(data, read = readFixture) {
  const problems = [];
  for (const { id: path } of data.paths) {
    for (const { id: kind } of data.classes) {
      const cell = data.cells[path]?.[kind];
      const where = `${path} / ${kind}`;
      if (!cell || !Object.hasOwn(STATUS, cell.status)) problems.push(`${where}: no valid status`);
      else if (cell.status === 'carried') problems.push(...checkEvidence(data, where, cell.evidence, read));
    }
    const login = data.firstLogin[path];
    const where = `${path} / first login`;
    if (!login || !['proven', 'unproven'].includes(login.status)) problems.push(`${where}: no valid status`);
    else if (login.status === 'proven') problems.push(...checkEvidence(data, where, login.evidence, read));
  }
  return problems;
}

export function render(data) {
  const row = (cells) => `| ${cells.join(' | ')} |`;
  const table = (head, rows) => [row(head), row(head.map(() => '---')), ...rows.map(row)].join('\n');
  const link = ({ run, checks }) => {
    const { repo, id, date } = data.runs[run];
    const files = Object.keys(checks).map((file) => `[\`${file.split('/').pop()}\`](../${file})`);
    return `[${id}](https://github.com/${repo}/actions/runs/${id}) (${date}), ${files.join(', ')}`;
  };
  const out = [
    '<!-- Generated from data-contract.json by scripts/data-contract.mjs. Do not edit. -->',
    '# What is carried across',
    '',
    'This page is the contract for what a move keeps. Other pages and apps must not claim more than it does.',
    '',
    '- **Carried**: a recorded fixture run checked it. The run proves only the cell that the note describes.',
    '- **Not carried**: the move does not bring it. Keep your own copy.',
    '- **Unproven**: no recorded run proves it. The note says what a run did check, when one did. Do not count on it.',
    '',
    'If a fixture fails, change its cell to unproven until it passes again. All runs are in VMs. No cell is proven on real hardware.',
    '',
    'To change a cell, edit [`data-contract.json`](data-contract.json) and run `node scripts/data-contract.mjs`. That file also lists the fixture lines behind each run.',
    '',
    table(['Data', ...data.paths.map((p) => p.label)],
      data.classes.map((c) => [c.label, ...data.paths.map((p) => STATUS[data.cells[p.id][c.id].status])])),
    '',
    '## Login after the first boot',
    '',
    table(['Path', 'Outcome', 'Password', 'Evidence'], data.paths.map((p) => {
      const { status, note, evidence } = data.firstLogin[p.id];
      return [p.label, status === 'proven' ? 'Proven' : 'Unproven', note, evidence ? link(evidence) : ''];
    })),
  ];
  for (const p of data.paths) {
    out.push('', `## ${p.label}`, '', p.note, '', table(['Data', 'Status', 'Note', 'Evidence'], data.classes.map((c) => {
      const { status, note = '', evidence } = data.cells[p.id][c.id];
      return [c.label, STATUS[status], note, evidence ? link(evidence) : ''];
    })));
  }
  return `${out.join('\n')}\n`;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const data = JSON.parse(readFileSync(DATA, 'utf8'));
  const problems = check(data);
  if (problems.length) {
    console.error(problems.join('\n'));
    process.exit(1);
  }
  writeFileSync(DOC, render(data));
}
