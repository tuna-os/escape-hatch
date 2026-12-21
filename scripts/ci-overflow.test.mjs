// Guards the overflow routing (docs/overflow-routing.md in tuna-os/ci): a job
// may name the self-hosted scale set only through the one expression below,
// and that expression must never send a fork pull request there.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { describe, it } from "node:test";

const DIR = new URL("../.github/workflows/", import.meta.url);
const LABEL = "tuna-ci-bihar";
const CONDITION =
  "github.event_name == 'pull_request'" +
  " && github.event.pull_request.head.repo.full_name == github.repository" +
  " && vars.CI_OVERFLOW" +
  " && startsWith(github.event.pull_request.updated_at, vars.CI_OVERFLOW)" +
  ` && '${LABEL}'`;
const HOSTED = /^ubuntu-(latest|2[46]\.04)$/;

// Every non-comment line that names the scale set, with its workflow.
const uses = readdirSync(DIR)
  .filter((f) => /\.ya?ml$/.test(f))
  .flatMap((file) =>
    readFileSync(new URL(file, DIR), "utf8")
      .split("\n")
      .filter((line) => line.includes(LABEL) && !line.trimStart().startsWith("#"))
      .map((line) => ({ file, line: line.trim() })),
  );

// The operators used here mean the same in JavaScript, except that GitHub
// reads a property of null as null: ?. gives that.
function evaluate(expression, github, vars) {
  const js = expression.replace(/([a-z_])\.(?=[a-zA-Z_])/g, "$1?.");
  const startsWith = (s, prefix) =>
    String(s ?? "").toLowerCase().startsWith(String(prefix ?? "").toLowerCase());
  return new Function("github", "vars", "startsWith", `return ${js}`)(github, vars, startsWith);
}

const REPO = "tuna-os/escape-hatch";
const LEASE = "2026-12-21T21";
const pr = (head, updated_at = "2026-12-21T21:38:11Z") => ({
  event_name: "pull_request",
  repository: REPO,
  event: { pull_request: { updated_at, head: { repo: head && { full_name: head } } } },
});
const route = (github, vars) => evaluate(`${CONDITION} || 'hosted'`, github, vars);

describe("overflow routing", () => {
  it("is used, and only through the guarded expression", () => {
    assert.ok(uses.length > 0, `no workflow names ${LABEL}`);
    for (const { file, line } of uses) {
      const m = line.match(/^runs-on: \$\{\{ (.*) \|\| '([^']+)' \}\}$/);
      assert.ok(m, `${file}: ${line}`);
      assert.equal(m[1], CONDITION, file);
      assert.match(m[2], HOSTED, file);
    }
  });

  it("sends a same-repository pull request to the cluster while the lease holds", () => {
    assert.equal(route(pr(REPO), { CI_OVERFLOW: LEASE }), LABEL);
  });

  it("keeps a fork pull request hosted whatever the variable says", () => {
    for (const CI_OVERFLOW of [LEASE, "2", "2026", "hosted", "off", "", undefined, LABEL]) {
      assert.equal(route(pr("someone/escape-hatch"), { CI_OVERFLOW }), "hosted");
      assert.equal(route(pr(null), { CI_OVERFLOW }), "hosted", "deleted fork");
    }
  });

  it("stays hosted without a current lease", () => {
    for (const CI_OVERFLOW of ["hosted", "off", "", undefined, "2026-12-21T20", "2026-12-21T22"])
      assert.equal(route(pr(REPO), { CI_OVERFLOW }), "hosted");
  });

  it("keeps every other event hosted", () => {
    for (const event_name of ["push", "merge_group", "schedule", "workflow_dispatch", "release", "pull_request_target"]) {
      assert.equal(route({ ...pr(REPO), event_name }, { CI_OVERFLOW: LEASE }), "hosted");
      assert.equal(route({ event_name, repository: REPO, event: {} }, { CI_OVERFLOW: LEASE }), "hosted");
    }
  });
});
