"""Schedule policy of tuna-os/ci docs/schedule-policy.md (#358).

Every workflow with a cron has a concurrency group that its scheduled runs
share, never cancels a scheduled run, and starts at a time of its own outside
02:00-07:59 UTC. The schedule policy section of docs/testing.md names it.
No YAML dependency: the runner image need not ship one.
"""

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"
TESTING_DOC = WORKFLOWS.parents[1] / "docs" / "testing.md"
# The policy's "02-08 UTC" is the six hours from 02:00 up to, not including,
# 08:00. A start at 08:07 is outside it.
QUIET_HOURS = range(2, 8)
# Every 6 hours is the policy's own cadence, and one of the four runs is at 06.
QUIET_HOURS_ALLOWED = {"fork-sync.yml"}
# The group is on the one job that a scheduled run starts. A workflow-level group
# could drop a queued rerun-infra-failures job (test_e2e_rerun.py).
JOB_LEVEL_GROUP = {"windows-soak-ledger.yml": "record"}
SCHEDULE = {
    "github.event_name": "schedule",
    "github.ref": "refs/heads/main",
    "github.run_id": "RUN_ID",
    "github.run_number": "RUN_ID",
    "github.workflow": "WORKFLOW",
}


def evaluate(value):
    """Value of a `${{ }}` template in a scheduled run. Contexts that a
    scheduled run lacks (inputs, pull_request, head_ref) are empty."""

    def expression(match):
        code = re.sub(
            r"'[^']*'|[A-Za-z_][\w.-]*",
            lambda t: t[0] if t[0][0] == "'" else repr(SCHEDULE.get(t[0], "")),
            match[1],
        )
        # `&&` and `||` return an operand, as Python's `and` and `or` do.
        code = code.replace("&&", " and ").replace("||", " or ")
        result = eval(code.strip(), {"__builtins__": {}})
        return str(result).lower() if isinstance(result, bool) else str(result)

    return re.sub(r"\$\{\{(.*?)\}\}", expression, value)


def crons(source):
    return re.findall(r"(?m)^\s*- cron: *['\"]([^'\"]+)['\"]", source)


def hours(field):
    if field.startswith("*"):
        return set(range(0, 24, int(field.partition("/")[2] or 1)))
    return {int(hour) for hour in field.split(",")}


class ScheduledWorkflows(unittest.TestCase):
    def setUp(self):
        sources = {path.name: path.read_text() for path in sorted(WORKFLOWS.glob("*.yml"))}
        self.scheduled = {
            name: source for name, source in sources.items()
            if re.search(r"(?m)^  schedule:", source)
        }
        self.assertTrue(self.scheduled)

    def concurrency(self, name, key):
        source = self.scheduled[name]
        if name in JOB_LEVEL_GROUP:
            job = re.search(rf"(?m)^  {JOB_LEVEL_GROUP[name]}:\n((?:    .*\n|\n)+)", source)
            self.assertIsNotNone(job, f"no job {JOB_LEVEL_GROUP[name]}")
            source = re.sub(r"(?m)^    ", "", job[1])
        block = re.search(r"(?m)^concurrency:\n((?:[ \t]+.*\n|\n)+)", source)
        self.assertIsNotNone(block, "no concurrency group")
        value = re.search(rf"(?m)^  {key}: *(.+?)(?: +#.*)?$", block[1])
        self.assertIsNotNone(value, f"no concurrency {key}")
        return evaluate(value[1])

    def test_scheduled_runs_share_a_group_and_are_never_cancelled(self):
        groups = {}
        for name in self.scheduled:
            with self.subTest(workflow=name):
                group = self.concurrency(name, "group")
                self.assertNotIn("RUN_ID", group)
                self.assertEqual(self.concurrency(name, "cancel-in-progress"), "false")
                if "WORKFLOW" not in group:
                    self.assertNotIn(group, groups, f"also the group of {groups.get(group)}")
                    groups[group] = name

    def test_the_schedule_policy_docs_name_every_scheduled_workflow(self):
        section = re.search(r"(?ms)^## Schedule policy\n(.*?)(?=^## |\Z)", TESTING_DOC.read_text())
        self.assertIsNotNone(section, "no Schedule policy section")
        for name in self.scheduled:
            with self.subTest(workflow=name):
                self.assertIn(f"`{name}`", section[1])

    def test_crons_are_staggered_outside_the_quiet_hours(self):
        starts = {}
        for name, source in self.scheduled.items():
            with self.subTest(workflow=name):
                self.assertTrue(crons(source))
                for cron in crons(source):
                    minute, hour = cron.split()[:2]
                    for at in hours(hour):
                        if name not in QUIET_HOURS_ALLOWED:
                            self.assertNotIn(at, QUIET_HOURS, cron)
                        start = (at, int(minute))
                        self.assertNotIn(start, starts, f"same time as {starts.get(start)}")
                        starts[start] = name

    def test_t2_golden_path_pilot_runs_weekly(self):
        self.assertIn("t2-golden-path.yml", self.scheduled)
        cron = crons(self.scheduled["t2-golden-path.yml"])
        self.assertEqual(len(cron), 1)
        minute, hour, day, month, weekday = cron[0].split()
        self.assertTrue(minute.isdigit() and hour.isdigit(), cron[0])
        self.assertEqual((day, month), ("*", "*"))
        self.assertTrue(weekday.isdigit(), cron[0])


if __name__ == "__main__":
    unittest.main()
