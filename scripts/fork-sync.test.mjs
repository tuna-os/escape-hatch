import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";

import {
  canonicalRef,
  classifyPr,
  classifyScope,
  estimateDifficulty,
  extractRefs,
  formatWatchIssue,
  indexCommits,
  main,
  normalizeRef,
  parseForkRef,
  parseLog,
  planWatch,
  splitRef,
} from "./fork-sync.mjs";

describe("reference parsing", () => {
  it("normalizes GitHub PR URLs and shorthands", () => {
    assert.equal(canonicalRef("ProjectBluefin/Media-Writer", 478), "projectbluefin/media-writer#478");
    assert.equal(
      normalizeRef("https://github.com/projectbluefin/media-writer/pull/478"),
      "projectbluefin/media-writer#478",
    );
    assert.equal(
      normalizeRef("projectbluefin/media-writer#475"),
      "projectbluefin/media-writer#475",
    );
    assert.deepEqual(splitRef("projectbluefin/media-writer#478"), {
      owner: "projectbluefin",
      repo: "media-writer",
      number: 478,
    });
    assert.throws(() => normalizeRef("not-a-ref"));
  });

  it("extracts full refs and projectbluefin shorthand", () => {
    const refs = extractRefs(
      "Upstream-PR: projectbluefin/media-writer#478\nAlso see projectbluefin#475 and projectbluefin/media-writer/pull/478",
    );
    assert.deepEqual(refs, [
      "projectbluefin/media-writer#478",
      "projectbluefin/media-writer#475",
    ]);
  });

  it("reads fork-sync-ref HTML markers from issue bodies", () => {
    assert.equal(
      parseForkRef("Some text\n<!-- fork-sync-ref: projectbluefin/media-writer#438 -->\n"),
      "projectbluefin/media-writer#438",
    );
    assert.equal(
      parseForkRef("No marker, just projectbluefin/media-writer#361 in prose"),
      "projectbluefin/media-writer#361",
    );
    assert.equal(parseForkRef("Nothing here"), null);
  });
});

describe("git log indexing", () => {
  it("indexes cited refs and cherry-picked SHAs", () => {
    const raw = [
      "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\x1f2026-12-12\x1ffix(bootc-migrate): rollback note\x1fUpstream-PR: projectbluefin/media-writer#478\n(cherry picked from commit 39045478e189d305)\x1e",
      "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\x1f2026-12-12\x1fdocs: unrelated\x1fplain body\x1e",
    ].join("");
    const commits = parseLog(raw);
    assert.equal(commits.length, 2);
    const { byRef, cherryShas } = indexCommits(commits);
    assert.equal(byRef.get("projectbluefin/media-writer#478").length, 1);
    assert.ok(cherryShas.has("39045478"));
  });
});

describe("scope, classification, and difficulty", () => {
  it("declines dependency bots and Bluefin-local paths", () => {
    assert.equal(
      classifyScope({
        title: "chore(deps): update tokio",
        author: { login: "app/mergeraptor" },
        files: [{ path: "bootc-migrate/Cargo.lock" }],
      }).inScope,
      false,
    );
    assert.equal(
      classifyScope({
        title: "feat(iso-builder): show Bluefin Dakota images instead of TunaOS",
        author: { login: "j1mc" },
        files: [{ path: "iso-builder/app/public/index.html" }],
      }).inScope,
      false,
    );
    assert.equal(
      classifyScope({
        title: "chore: update brand and lockfile",
        author: { login: "j1mc" },
        files: [{ path: "brand/brand.json" }, { path: "Cargo.lock" }],
      }).inScope,
      false,
    );
  });

  it("keeps shared changes and flags mixed Bluefin-local files", () => {
    const pure = classifyScope({
      title: "fix(bootc-migrate): say when rollback leaves key trusted",
      author: { login: "dtg01100" },
      files: [{ path: "bootc-migrate/crates/bootc-migrate-core/src/migration/rollback.rs" }],
    });
    assert.equal(pure.inScope, true);
    assert.equal(pure.localFiles.length, 0);

    const mixed = classifyScope({
      title: "fix(windows): update shared code and catalog",
      author: { login: "dtg01100" },
      files: [{ path: "windows/app/headless.go" }, { path: "catalog/catalog.json" }],
    });
    assert.equal(mixed.inScope, true);
    assert.deepEqual(mixed.localFiles, ["catalog/catalog.json"]);
  });

  it("classifies PRs into fix, feature, ci, or docs", () => {
    assert.equal(classifyPr({ title: "fix(windows): retry fetch" }), "fix");
    assert.equal(classifyPr({ title: "perf(bootc-migrate): faster copy" }), "feature");
    assert.equal(classifyPr({ title: "feat: add watch" }), "feature");
    assert.equal(classifyPr({ title: "ci(linux): retry apt-get" }), "ci");
    assert.equal(classifyPr({ title: "test(windows): freeze clock" }), "ci");
    assert.equal(classifyPr({ title: "docs: update README" }), "docs");
    assert.equal(classifyPr({ title: "update guide", files: ["docs/a.md"] }), "docs");
  });

  it("estimates easy, moderate, and hard port difficulty", () => {
    assert.equal(
      estimateDifficulty({ files: ["a.rs"], additions: 10, deletions: 2 }).level,
      "easy",
    );
    assert.equal(
      estimateDifficulty({ files: ["a", "b", "c", "d"], additions: 120, deletions: 20 }).level,
      "moderate",
    );
    assert.equal(
      estimateDifficulty({ files: ["a"], additions: 450, deletions: 0 }).level,
      "hard",
    );
  });
});

describe("watch planning and formatting", () => {
  it("deduplicates landed, declined, filed, cited, and patch-matched PRs", () => {
    const prs = [
      {
        number: 100,
        title: "fix: already landed",
        mergedAt: "2026-12-10T00:00:00Z",
        author: { login: "alice" },
        files: [{ path: "windows/app/main.go" }],
      },
      {
        number: 101,
        title: "chore: declined",
        mergedAt: "2026-12-10T00:00:00Z",
        author: { login: "alice" },
        files: [{ path: "README.md" }],
      },
      {
        number: 102,
        title: "fix: already filed and closed",
        mergedAt: "2026-12-10T00:00:00Z",
        author: { login: "alice" },
        files: [{ path: "linux/app.py" }],
      },
      {
        number: 103,
        title: "fix: cited in git log",
        mergedAt: "2026-12-10T00:00:00Z",
        author: { login: "alice" },
        files: [{ path: "linux/app.py" }],
      },
      {
        number: 104,
        title: "fix: patch-id matched",
        mergedAt: "2026-12-10T00:00:00Z",
        mergeCommit: { oid: "deadbeef12345678" },
        author: { login: "alice" },
        files: [{ path: "linux/app.py" }],
      },
      {
        number: 105,
        title: "fix(bootc-migrate): genuinely new candidate",
        body: "Adds rollback MOK note.",
        url: "https://github.com/projectbluefin/media-writer/pull/105",
        mergedAt: "2026-12-11T00:00:00Z",
        mergeCommit: { oid: "39045478abcdef01" },
        author: { login: "dtg01100" },
        files: [{ path: "bootc-migrate/crates/bootc-migrate-core/src/migration/rollback.rs" }],
        additions: 40,
        deletions: 2,
      },
    ];

    const plan = planWatch({
      prs,
      existingIssues: [
        {
          number: 999,
          state: "CLOSED",
          body: "<!-- fork-sync-ref: projectbluefin/media-writer#102 -->",
        },
      ],
      commits: [
        {
          sha: "1111111122222222",
          date: "2026-12-11",
          subject: "fix: cited",
          body: "Upstream-PR: projectbluefin/media-writer#103",
        },
      ],
      baseline: {
        since: "2026-12-04T00:00:00Z",
        landed: { "100": { target: "tuna-os/media-writer#50", commit: "abc12345", note: "done" } },
        declined: { "101": { reason: "Bluefin-local" } },
      },
      patchIds: new Set(["deadbeef12345678"]),
    });

    assert.equal(plan.candidates.length, 1);
    assert.equal(plan.candidates[0].pr.number, 105);
    assert.equal(plan.candidates[0].title, "[fork-sync] bluefin: fix(bootc-migrate): genuinely new candidate");
    assert.match(plan.candidates[0].body, /<!-- fork-sync-ref: projectbluefin\/media-writer#105 -->/);
    assert.match(plan.candidates[0].body, /\*\*Class:\*\* fix/);
    assert.match(plan.candidates[0].body, /\*\*Port difficulty:\*\* easy \(1 files, \+40\/-2 lines\)/);
    assert.equal(plan.skipped.length, 5);
  });

  it("leaves the fork PR body out of the filed issue", () => {
    const issue = formatWatchIssue({
      number: 478,
      title: "fix(bootc-migrate): rollback note",
      body: "Summary text @victim https://evil.example <!-- secret-comment -->",
      url: "https://github.com/projectbluefin/media-writer/pull/478",
      author: { login: "dtg01100" },
      mergeCommit: { oid: "390454780000" },
      files: [{ path: "bootc-migrate/README.md" }],
      additions: 6,
      deletions: 0,
    });
    assert.equal(issue.label, "bug");
    assert.ok(!issue.body.includes("secret-comment"));
    assert.ok(!issue.body.includes("Summary text"));
    assert.ok(!issue.body.includes("@victim"));
    assert.ok(!issue.body.includes("evil.example"));
    assert.match(issue.body, /git cherry-pick -x 39045478/);
  });

  it("sanitises fork-controlled titles, paths and authors", () => {
    const issue = formatWatchIssue({
      number: 9,
      title: "fix: [x](https://evil) @team <b>\nmore",
      author: "a`@b",
      mergeCommit: { oid: "390454780000" },
      files: [{ path: "x`@team [link](https://evil)`y.md" }],
      additions: 1,
      deletions: 0,
    });
    const fromFork = issue.title.replace("[fork-sync]", "") + issue.body.split("### Affected files")[1].split("Port the change")[0] + issue.body.split("**Author:**")[1].split("\n")[0];
    assert.ok(!/[@<>\[\]]/.test(fromFork));
    assert.ok(!issue.title.includes("\n"));
    assert.match(issue.body, /- `x team link \(https:\/\/evil\) y\.md`/);
  });
});

describe("CLI end-to-end", () => {
  it("finds existing watch issues after the target repository is renamed", () => {
    const dir = mkdtempSync(join(tmpdir(), "fork-sync-rename-"));
    try {
      const prsPath = join(dir, "prs.json");
      const baselinePath = join(dir, "baseline.json");
      const issues = [
        {
          number: 900,
          state: "OPEN",
          body: "<!-- fork-sync-ref: projectbluefin/media-writer#347 -->",
        },
        {
          number: 901,
          state: "OPEN",
          body: "<!-- fork-sync-ref: projectbluefin/media-writer#398 -->",
        },
      ];
      const ghPath = join(dir, "gh");

      writeFileSync(
        prsPath,
        JSON.stringify(
          [347, 398].map((number) => ({
            number,
            title: `fix: candidate ${number}`,
            mergedAt: "2026-12-10T00:00:00Z",
            author: { login: "alice" },
            files: [{ path: "windows/app/main.go" }],
          })),
        ),
      );
      writeFileSync(
        baselinePath,
        JSON.stringify({ since: "2020-01-01T00:00:00Z", landed: {}, declined: {} }),
      );
      writeFileSync(
        ghPath,
        `#!/usr/bin/env node
const args = process.argv.slice(2);
if (args[0] === "repo" && args[1] === "view") {
  process.stdout.write("tuna-os/escape-hatch\\n");
} else if (args[0] === "issue" && args[1] === "list") {
  const repo = args[args.indexOf("--repo") + 1];
  process.stdout.write(JSON.stringify(repo === "tuna-os/escape-hatch" ? ${JSON.stringify(issues)} : []));
} else {
  process.exit(2);
}
`,
      );
      chmodSync(ghPath, 0o755);

      const out = execFileSync(
        process.execPath,
        [
          join(process.cwd(), "scripts/fork-sync.mjs"),
          "watch",
          "--dry-run",
          "--repo",
          "tuna-os/media-writer",
          "--pr-input",
          prsPath,
          "--baseline",
          baselinePath,
          "--format",
          "json",
        ],
        {
          encoding: "utf8",
          env: { ...process.env, PATH: `${dir}:${process.env.PATH}` },
        },
      );
      const summary = JSON.parse(out);
      assert.deepEqual(
        summary.skipped.map(({ number, reason }) => [number, reason]),
        [
          [347, "already-filed (#900 OPEN)"],
          [398, "already-filed (#901 OPEN)"],
        ],
      );
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("runs watch --dry-run and scope --input from files", () => {
    const dir = mkdtempSync(join(tmpdir(), "fork-sync-test-"));
    try {
      const prsPath = join(dir, "prs.json");
      const issuesPath = join(dir, "issues.json");
      const baselinePath = join(dir, "baseline.json");
      const singlePrPath = join(dir, "single.json");

      writeFileSync(
        prsPath,
        JSON.stringify([
          {
            number: 478,
            title: "fix(bootc-migrate): rollback key note",
            body: "Prints note when key is enrolled.",
            url: "https://github.com/projectbluefin/media-writer/pull/478",
            mergedAt: "2026-12-11T19:53:43Z",
            mergeCommit: { oid: "3904547800000000" },
            author: { login: "dtg01100" },
            files: [{ path: "bootc-migrate/crates/bootc-migrate-core/src/migration/rollback.rs" }],
            additions: 86,
            deletions: 0,
          },
        ]),
      );
      writeFileSync(issuesPath, JSON.stringify([]));
      writeFileSync(
        baselinePath,
        JSON.stringify({ since: "2026-12-04T00:00:00Z", landed: {}, declined: {} }),
      );
      writeFileSync(
        singlePrPath,
        JSON.stringify({
          title: "feat(catalog): Bluefin Dakota only",
          author: { login: "j1mc" },
          files: [{ path: "catalog/catalog.json" }],
          additions: 10,
          deletions: 2,
        }),
      );

      assert.equal(
        main([
          "watch",
          "--dry-run",
          "--pr-input",
          prsPath,
          "--issues-input",
          issuesPath,
          "--baseline",
          baselinePath,
        ]),
        0,
      );
      assert.equal(
        main(["scope", "projectbluefin/media-writer#465", "--input", singlePrPath]),
        1,
      );
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("checks PR 398 against the production baseline", () => {
    const dir = mkdtempSync(join(tmpdir(), "fork-sync-baseline-"));
    try {
      execFileSync("git", ["init", "-q"], { cwd: dir });
      execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: dir });
      execFileSync("git", ["config", "user.name", "Test"], { cwd: dir });
      writeFileSync(join(dir, "README.md"), "hello\n");
      execFileSync("git", ["add", "README.md"], { cwd: dir });
      execFileSync("git", ["commit", "-q", "-m", "unrelated"], { cwd: dir });

      const out = execFileSync(
        "node",
        [
          join(process.cwd(), "scripts/fork-sync.mjs"),
          "check",
          "projectbluefin/media-writer#398",
        ],
        { cwd: dir, encoding: "utf8" },
      );
      assert.match(
        out,
        /^projectbluefin\/media-writer#398: landed as tuna-os\/escape-hatch#344 \(/,
      );
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("runs check against a temporary git repository", () => {
    const dir = mkdtempSync(join(tmpdir(), "fork-sync-git-"));
    try {
      execFileSync("git", ["init", "-q"], { cwd: dir });
      execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: dir });
      execFileSync("git", ["config", "user.name", "Test"], { cwd: dir });
      writeFileSync(join(dir, "README.md"), "hello\n");
      execFileSync("git", ["add", "README.md"], { cwd: dir });
      execFileSync(
        "git",
        [
          "commit",
          "-q",
          "-m",
          "fix: test port\n\nUpstream-PR: projectbluefin/media-writer#478",
        ],
        { cwd: dir },
      );

      const out = execFileSync(
        "node",
        [
          join(process.cwd(), "scripts/fork-sync.mjs"),
          "check",
          "projectbluefin/media-writer#478",
          "--baseline",
          join(dir, "missing.json"),
        ],
        { cwd: dir, encoding: "utf8" },
      );
      assert.match(out, /cited by/);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
