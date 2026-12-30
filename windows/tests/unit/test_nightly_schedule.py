"""What each trigger of windows-e2e-nightly.yml asks the hosted E2E for (#294).

The expressions are evaluated, not compared as text: the Monday run and a manual
run must stay as they were, only the Thursday run is the standard account, and
only the Saturday run is the engine-install lane (#212).
"""
import pathlib
import re
import unittest

WORKFLOW = pathlib.Path(__file__).resolve().parents[3] / '.github/workflows/windows-e2e-nightly.yml'
MONDAY, THURSDAY, SATURDAY = '9 10 * * 1', '3 10 * * 4', '13 10 * * 6'


def evaluate(value, github, inputs):
    """The value of a workflow field, for the operators this file uses."""
    def expression(match):
        text = match[1].replace('&&', ' and ').replace('||', ' or ')
        text = re.sub(r"'[^']*'|\b(?:github|inputs)(?:\.\w+)+",
                      lambda m: m[0] if m[0].startswith("'") else f"look('{m[0]}')", text)
        return eval(text, {'look': look, '__builtins__': {}})  # the text is this repository's own file

    def look(path):
        node = {'github': github, 'inputs': inputs}
        for part in path.split('.'):
            node = node.get(part) if isinstance(node, dict) else None
        return '' if node is None else node

    whole = re.fullmatch(r'\$\{\{(.*)\}\}', str(value))
    if whole and '${{' not in whole[1]:
        return expression(whole)
    return re.sub(r'\$\{\{(.*?)\}\}', lambda m: str(expression(m)), str(value))


class NightlySchedule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()
        # No YAML module here: the file writes each input on one line.
        cls.crons = re.findall(r"^    - cron: '(.*)'$", cls.text, re.M)
        cls.group = re.search(r'^  group: (.*)$', cls.text, re.M)[1]
        cls.asked = dict(re.findall(r'^      (\w+): +(.*)$', cls.text[cls.text.index('\n    with:\n'):], re.M))
        declared = re.findall(r"^      (\w+): +\{.*\bdefault: ('[^']*'|\w+) \}$", cls.text, re.M)
        cls.defaults = {name: {'true': True, 'false': False}.get(value, value.strip("'")) for name, value in declared}

    def ask(self, schedule=None, **chosen):
        if schedule:
            github, inputs = {'event_name': 'schedule', 'event': {'schedule': schedule}}, {}
        else:
            inputs = {**self.defaults, **chosen}
            event = {name: str(value).lower() if isinstance(value, bool) else value for name, value in inputs.items()}
            github = {'event_name': 'workflow_dispatch', 'event': {'inputs': event}}
        fields = {name: evaluate(value, github, inputs) for name, value in self.asked.items()}
        return fields, evaluate(self.group, github, inputs)

    BASE = {'image': 'ghcr.io/tuna-os/yellowfin:gnome', 'win_version': '11', 'bitlocker': 'off', 'use_base_image': True,
            'gui_documents': False, 'gui_install': False, 'gui_frontend': 'native', 'phase3': False, 'bootloader': '',
            'replace_windows': False, 'remove_windows': False, 'mok_miss_first': False, 'standard_user': False,
            'luks_passphrase': False, 'engine_install': False}

    def expected(self, **changed):
        """An input that BASE does not list keeps its declared default in every run."""
        return {**self.defaults, **self.BASE, **changed}

    def test_every_input_is_declared_and_asked_for(self):
        self.assertEqual(set(self.asked), set(self.defaults))
        self.assertLessEqual(set(self.BASE), set(self.defaults))

    def test_the_three_schedules_are_the_ones_declared(self):
        self.assertEqual(self.crons, [MONDAY, THURSDAY, SATURDAY])

    def test_monday_is_the_documents_run_as_before(self):
        fields, group = self.ask(MONDAY)
        self.assertEqual(fields, self.expected(bitlocker='on', gui_documents=True))
        self.assertEqual(group, 'e2e-nightly-scheduled')

    def test_thursday_is_the_standard_account_run(self):
        fields, group = self.ask(THURSDAY)
        self.assertEqual(fields, self.expected(image='ghcr.io/ublue-os/bluefin:stable', gui_install=True, standard_user=True))
        self.assertNotIn(group, ('e2e-nightly-scheduled', 'e2e-nightly-ghcr.io/ublue-os/bluefin:stable'))

    def test_saturday_is_the_engine_install_run(self):
        image = 'ghcr.io/hanthor/bst-template-test:latest'
        fields, group = self.ask(SATURDAY)
        self.assertEqual(fields, self.expected(image=image, gui_install=True, engine_install=True))
        others = [self.ask(MONDAY)[1], self.ask(THURSDAY)[1], self.ask(image=image)[1]]
        self.assertNotIn(group, others)

    def test_a_manual_run_is_only_what_it_asks_for(self):
        fields, group = self.ask()
        self.assertEqual(fields, self.expected())
        self.assertEqual(group, 'e2e-nightly-ghcr.io/tuna-os/yellowfin:gnome')
        chosen = {'image': 'example.org/a/b:c', 'bitlocker': 'on', 'gui_install': True, 'standard_user': True,
                  'engine_install': True}
        self.assertEqual(self.ask(**chosen)[0], self.expected(**chosen))
        self.assertEqual(self.ask(gui_documents=True)[0], self.expected(gui_documents=True, bitlocker='on'))
        self.assertEqual(self.ask(gui_games=True)[0], self.expected(gui_games=True, bitlocker='off'))

    def test_no_secret_and_no_write_permission(self):
        self.assertNotIn('secrets', self.text)
        self.assertNotIn('write', self.text[self.text.index('\npermissions:'):self.text.index('\njobs:')])


if __name__ == '__main__':
    unittest.main()
