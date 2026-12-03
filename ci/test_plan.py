import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('plan', Path(__file__).with_name('plan.py'))
plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan)

RECIPE = '''package:
  name: {name}
  version: "{version}"
  arch: {arch}  # comment
  depends:
    - other

sources:
  - url: https://example.com/x.tar.gz
    sha256: "00"
'''


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.packages = Path(self.temp.name) / 'packages'

    def recipe(self, directory, version, name=None, arch='armv7-3.2'):
        path = self.packages / directory
        path.mkdir(parents=True, exist_ok=True)
        (path / 'package.yaml').write_text(RECIPE.format(name=name or directory, version=version, arch=arch))

    def test_builds_only_what_is_not_released(self):
        self.recipe('a', '1-1')
        self.recipe('b', '2-1', arch='all')
        build, problems = plan.plan(self.packages, {'a_1-1_armv7-3.2'}, set())
        self.assertEqual(problems, [])
        self.assertEqual(build, [{'name': 'b', 'dir': 'b', 'tag': 'b_2-1_all'}])

    def test_a_new_version_builds(self):
        self.recipe('a', '1-2')
        build, _ = plan.plan(self.packages, {'a_1-1_armv7-3.2'}, {'packages/a/package.yaml'})
        self.assertEqual([b['tag'] for b in build], ['a_1-2_armv7-3.2'])

    def test_a_changed_recipe_with_the_same_version_is_refused(self):
        self.recipe('a', '1-1')
        _, problems = plan.plan(self.packages, {'a_1-1_armv7-3.2'}, {'packages/a/postinst'})
        self.assertEqual(len(problems), 1)
        self.assertIn('Raise the version', problems[0])

    def test_changes_elsewhere_are_ignored(self):
        self.recipe('a', '1-1')
        _, problems = plan.plan(self.packages, {'a_1-1_armv7-3.2'}, {'README.md', 'packages/b/package.yaml'})
        self.assertEqual(problems, [])

    def test_two_recipes_with_the_same_package_version_are_refused(self):
        self.recipe('a', '1-1')
        self.recipe('copy', '1-1', name='a')
        _, problems = plan.plan(self.packages, set(), set())
        self.assertEqual(len(problems), 1)

    def test_a_recipe_without_a_version_is_refused(self):
        path = self.packages / 'a'
        path.mkdir(parents=True)
        (path / 'package.yaml').write_text('package:\n  name: a\n  arch: all\n')
        _, problems = plan.plan(self.packages, set(), set())
        self.assertIn('no version', problems[0])


if __name__ == '__main__':
    unittest.main()
