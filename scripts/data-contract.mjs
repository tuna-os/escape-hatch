// The data-preservation contract (docs/data-contract.json): check it and
// generate docs/data-contract.md. `node scripts/data-contract.mjs` writes the doc.
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
export const DATA = join(ROOT, 'docs/data-contract.json');
export const DOC = join(ROOT, 'docs/data-contract.md');
const STATUS = { carried: 'Carried', 'not-carried': 'Not carried', unproven: 'Unproven' };

function checkEvidence(data, where, evidence) {
  if (!evidence) return [`${where}: no evidence`];
  const problems = [];
  const run = data.runs[evidence.run];
  if (!run || !/^\d+$/.test(run.id)) problems.push(`${where}: no recorded run id`);
  const file = join(ROOT, evidence.file ?? '');
  if (!evidence.file || !existsSync(file)) problems.push(`${where}: no fixture file ${evidence.file}`);
  else if (!evidence.assertion || !readFileSync(file, 'utf8').includes(evidence.assertion)) {
    problems.push(`${where}: ${evidence.file} has no assertion ${evidence.assertion}`);
  }
  return problems;
}

export function check(data) {
  const problems = [];
  for (const { id: path } of data.paths) {
    for (const { id: kind } of data.classes) {
      const cell = data.cells[path]?.[kind];
      const where = `${path} / ${kind}`;
      if (!cell || !Object.hasOwn(STATUS, cell.status)) problems.push(`${where}: no valid status`);
      else if (cell.status === 'carried') problems.push(...checkEvidence(data, where, cell.evidence));
    }
    const login = data.firstLogin[path];
    const where = `${path} / first login`;
    if (!login || !['proven', 'unproven'].includes(login.status)) problems.push(`${where}: no valid status`);
    else if (login.status === 'proven') problems.push(...checkEvidence(data, where, login.evidence));
  }
  return problems;
}

export function render(data) {
  const row = (cells) => `| ${cells.join(' | ')} |`;
  const table = (head, rows) => [row(head), row(head.map(() => '---')), ...rows.map(row)].join('\n');
  const link = ({ run, file, assertion }) => {
    const { repo, id, date } = data.runs[run];
    return `[${id}](https://github.com/${repo}/actions/runs/${id}) (${date}), \`${assertion}\` in [\`${file}\`](../${file})`;
  };
  const out = [
    '<!-- Generated from data-contract.json by scripts/data-contract.mjs. Do not edit. -->',
    '# What is carried across',
    '',
    'This page is the contract for what a move keeps. Other pages and apps must not claim more than it does.',
    '',
    '- **Carried**: a recorded fixture run checked it. The run proves only the cell that the note describes.',
    '- **Not carried**: the move does not bring it. Keep your own copy.',
    '- **Unproven**: no recorded run checked it. Do not count on it.',
    '',
    'If a fixture fails, change its cell to unproven until it passes again. All runs are in VMs. No cell is proven on real hardware.',
    '',
    'To change a cell, edit [`data-contract.json`](data-contract.json) and run `node scripts/data-contract.mjs`.',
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
