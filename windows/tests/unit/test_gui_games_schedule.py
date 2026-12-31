"""The weekly Your Games Case A lane, windows-e2e-gui-games.yml (#895).

It must ask the hosted E2E for what a manual nightly run with gui_games=true
asks for, so that a pass of either is the same proof.
"""
import pathlib
import re
import unittest

import test_nightly_schedule

WORKFLOWS = pathlib.Path(__file__).resolve().parents[3] / '.github/workflows'


def inputs_of(text):
    """The fields under `with:`, with booleans as booleans."""
    block = text[text.index('\n    with:\n'):]
    return {name: {'true': True, 'false': False}.get(value, value.strip("'"))
            for name, value in re.findall(r'^      (\w+): +(.*)$', block, re.M)}


def hosted_defaults():
    text = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
    declared = text[text.index('\n    inputs:\n'):text.index('\npermissions:')]
    pairs = re.findall(r"^      (\w+):(?: *\{|\n(?:        .*\n)*?        )[^\n]*?\bdefault: ('[^']*'|\w+)",
                       declared, re.M)
    return {name: {'true': True, 'false': False}.get(value, value.strip("'")) for name, value in pairs}


class GuiGamesSchedule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (WORKFLOWS / 'windows-e2e-gui-games.yml').read_text()

    def test_weekly_and_manual_without_inputs(self):
        triggers = self.text[self.text.index('\non:\n'):self.text.index('\npermissions:')]
        self.assertEqual(re.findall(r"^    - cron: '(.*)'$", triggers, re.M), ['17 10 * * 2'])
        self.assertEqual(re.findall(r'^  (\w+):', triggers, re.M), ['schedule', 'workflow_dispatch'])
        self.assertNotIn('inputs:', triggers)

    def test_asks_for_what_a_nightly_gui_games_dispatch_asks_for(self):
        test_nightly_schedule.NightlySchedule.setUpClass()
        nightly = test_nightly_schedule.NightlySchedule().ask(gui_games=True)[0]
        asked = inputs_of(self.text)
        self.assertIs(asked['gui_games'], True)
        defaults = hosted_defaults()
        self.assertLessEqual(set(nightly), set(defaults))
        self.assertEqual({**defaults, **asked}, {**defaults, **nightly})

    def test_same_reusable_workflow_and_permissions_and_no_secret(self):
        nightly = (WORKFLOWS / 'windows-e2e-nightly.yml').read_text()
        for pattern in (r'^    uses: .*$', r'^permissions:\n(?:  .*\n)+'):
            strip = lambda text: re.sub(r' +#.*', '', re.search(pattern, text, re.M)[0])
            self.assertEqual(strip(self.text), strip(nightly))
        self.assertNotIn('secrets', self.text)


if __name__ == '__main__':
    unittest.main()
