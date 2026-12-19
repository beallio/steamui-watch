import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from emit_mappings import build_mappings, check_equivalence, check_history, check_structure, emit, resolve

TEMP = Path(os.environ.get('TMPDIR') or '/var/tmp/omp-1000')
TEMP.mkdir(mode=0o700, parents=True, exist_ok=True)


def module(props, ids, name=None):
    return {'name': name, 'ids': ids, 'classname_mappings': props, 'ignore_webpack_keys': []}


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.data = {
            'versions': {'9': ['stable'], '20': ['beta'], '100': ['stable'], '150': ['beta']},
            'module_mappings': {'m': module({
                'Title': {'9': 'old', '20': 'beta', '100': 'stable', '150': 'new_beta'},
                'Panel': {'9': 'original', '20': 'beta_only'},
            }, {'9': '1'}, 'menu')},
            'literals': {},
        }

    def test_exact_version_wins_even_on_other_branch(self):
        aliases = resolve(self.data, '20', 'stable', False)
        self.assertEqual(aliases['_m_Title'], 'beta')
        self.assertEqual(aliases['menu_Panel'], 'beta_only')

    def test_each_lookup_uses_newest_strictly_older_version_on_its_branch(self):
        aliases = resolve(self.data, '125', 'stable', False)
        self.assertEqual(aliases['new_beta'], 'stable')
        self.assertEqual(aliases['beta_only'], 'original')
        with self.assertRaisesRegex(ValueError, 'No matching'):
            resolve(self.data, '09', 'stable', False)

    def test_missing_version_selects_latest_of_requested_branch(self):
        self.assertEqual(resolve(self.data, None, 'beta', False)['old'], 'new_beta')
        self.assertEqual(resolve(self.data, '', 'stable', False)['old'], 'stable')

    def test_last_json_value_fallback_and_last_write_wins(self):
        self.data['module_mappings']['next'] = module({
            'Other': {'0': 'old', '1': 'first'},
            'Title': {'999': 'future', '1': 'old', '0': 'last'},
        }, {}, 'menu')
        aliases = resolve(self.data, '100', 'stable', False)
        self.assertEqual(aliases['future'], 'last')
        self.assertEqual(aliases['old'], 'last')
        self.assertEqual(aliases['menu_Title'], 'last')
        self.assertEqual(aliases['_m_Title'], 'stable')

    def test_fork_protects_literals_and_only_live_modules_class_like_targets(self):
        self.data['literals'] = {'100.stable': ['plain'], '100.beta': ['other_branch']}
        self.data['module_mappings'] = {
            'm': module({'Title': {'0': 'plain', '1': 'live', '2': 'retired', '3': '500px',
                                    '4': 'two words', '5': 'other_branch', '100': 'title'}}, {'100': '1'}),
            'exists': module({'Button': {'9': 'live'}, 'Width': {'9': '500px'},
                              'Text': {'9': 'two words'}}, {'100': '2'}),
            'gone': module({'Label': {'9': 'retired'}}, {'9': '3'}),
        }
        upstream = resolve(self.data, '120', 'stable', False)
        fork = resolve(self.data, '120', 'stable', True)
        self.assertEqual(upstream['plain'], 'title')
        self.assertEqual(upstream['live'], 'title')
        self.assertNotIn('plain', fork)
        self.assertNotIn('live', fork)
        for alias in ('retired', '500px', 'two words', 'other_branch'):
            self.assertEqual(fork[alias], 'title')

    def test_fork_uses_the_root_builds_literals_when_forced_to_the_other_branch(self):
        self.data['literals'] = {'20.beta': ['plain20'], '100.stable': ['plain100']}
        self.data['module_mappings']['m']['classname_mappings']['Title'].update({'0': 'plain20', '1': 'plain100'})
        self.assertEqual(resolve(self.data, '20', 'stable', False)['plain20'], 'beta')
        forced_stable = resolve(self.data, '20', 'stable', True)
        self.assertNotIn('plain20', forced_stable)
        self.assertEqual(forced_stable['plain100'], 'beta')
        forced_beta = resolve(self.data, '100', 'beta', True)
        self.assertNotIn('plain100', forced_beta)
        self.assertEqual(forced_beta['plain20'], 'stable')


class EmitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        (self.repo / 'webpack').mkdir()
        (self.repo / 'webpack-literals').mkdir()

    def write(self, name, data):
        (self.repo / name).write_text(json.dumps(data))

    def inputs(self, modules, dumps):
        self.write('classname_mappings.json', {'module_mappings': modules})
        for label, dump in dumps.items():
            self.write(f'webpack/{label}.json', dump)

    def test_recurring_classes_shared_versions_and_preserved_seeds(self):
        ids = {v: '1' for v in ('9', '100', '150', '200', '300')}
        self.inputs({'m': module({'Title': {'0': 'Title', '1': 'alias', '5': 'earlier', '9': 'A', '150': 'B'},
                                  'Width': {'9': '500px'}, 'Count': {'9': 1}}, ids, 'menu')}, {
            label: {'1': {'Title': value, 'Width': '500px', 'Count': 1}} for label, value in (
                ('9.stable', 'A'), ('100.beta', 'A'), ('150.stable', 'B'), ('200.beta', 'A'),
                ('300.beta', 'A'), ('300.stable', 'A'))
        })
        self.write('webpack-literals/300.beta.json', ['Title'])
        self.write('webpack-literals/9.stable.json', ['old_literal'])
        for branch in ('stable', 'beta'):
            title = ['_m_Title', 'menu_Title', 'alias', 'earlier', 'B', 'A']
            if branch == 'stable':
                title.insert(2, 'Title')
            self.write(f'{branch}.json', {'m_Title': title, 'm_Width': ['_m_Width', 'menu_Width', '500px']})
        emit(self.repo)
        data = json.loads((self.repo / 'mappings.json').read_text())
        self.assertEqual(list(data['versions']), ['9', '100', '150', '200', '300'])
        self.assertEqual(data['versions']['300'], ['stable', 'beta'])
        self.assertEqual(data['literals'], {'300.beta': ['Title'], '9.stable': ['old_literal']})
        history = data['module_mappings']['m']['classname_mappings']['Title']
        self.assertEqual(list(history.items()), [('0', 'Title'), ('1', 'alias'), ('5', 'earlier'),
                                                 ('9', 'A'), ('100', 'A'), ('150', 'B'), ('300', 'A')])
        del history['300']
        with self.assertRaisesRegex(ValueError, '300.stable'):
            check_history(data, self.repo)

    def test_seeds_literal_in_every_retained_build_are_dropped_only_with_complete_lists(self):
        self.inputs({'m': module({'Title': {'0': 'Plain', '1': 'Partial', '9': 'A'}}, {'9': '1', '300': '1'})}, {
            '9.stable': {'1': {'Title': 'A'}}, '300.beta': {'1': {'Title': 'A'}},
        })
        self.write('webpack-literals/9.stable.json', ['Partial', 'Plain'])
        self.write('webpack-literals/300.beta.json', ['Plain'])
        history = build_mappings(self.repo)['module_mappings']['m']['classname_mappings']['Title']
        self.assertEqual(history, {'1': 'Partial', '9': 'A', '300': 'A'})
        (self.repo / 'webpack-literals' / '300.beta.json').unlink()
        history = build_mappings(self.repo)['module_mappings']['m']['classname_mappings']['Title']
        self.assertEqual(history, {'0': 'Plain', '1': 'Partial', '9': 'A', '300': 'A'})

    def test_branches_cannot_disagree_even_when_neither_changed(self):
        self.inputs({'m': module({'Panel': {'100': 'A', '150': 'B'}}, {'100': '1', '150': '1', '200': '1'})}, {
            '100.stable': {'1': {'Panel': 'A'}}, '150.beta': {'1': {'Panel': 'B'}},
            '200.stable': {'1': {'Panel': 'A'}}, '200.beta': {'1': {'Panel': 'B'}},
        })
        with self.assertRaisesRegex(ValueError, 'Branches disagree at 200'):
            build_mappings(self.repo)

    def test_moved_property_follows_each_branch_but_ambiguous_match_does_not(self):
        self.inputs({
            'old': module({'Title': {'100': 'title'}, 'Panel': {'100': 'panel'}}, {'100': '1'}, 'home'),
            'new': module({'Title': {'200': 'title'}, 'Panel': {'200': 'panel'}},
                          {'200': '2', '300': '2', '350': '2'}),
            'other': module({'Panel': {'200': 'panel'}}, {'200': '3', '300': '3', '350': '3'}),
        }, {
            '100.stable': {'1': {'Title': 'title', 'Panel': 'panel'}},
            '200.stable': {'2': {'Title': 'title', 'Panel': 'panel'}, '3': {'Panel': 'panel'}},
            '200.beta': {'2': {'Title': 'title', 'Panel': 'panel'}, '3': {'Panel': 'panel'}},
            '300.stable': {'2': {'Title': 'stable', 'Panel': 'one'}, '3': {'Panel': 'two'}},
            '350.beta': {'2': {'Title': 'beta', 'Panel': 'one'}, '3': {'Panel': 'two'}},
        })
        data = build_mappings(self.repo)
        history = data['module_mappings']['old']['classname_mappings']
        self.assertEqual(history['Title'], {'100': 'title', '200': 'title', '300': 'stable', '350': 'beta'})
        self.assertEqual(history['Panel'], {'100': 'panel'})
        for branch in ('stable', 'beta'):
            self.assertEqual(resolve(data, None, branch, True)['home_Title'], branch)

    def test_only_differences_between_removed_classes_are_ignored(self):
        self.inputs({'m': module({'Title': {'50': 'retired_beta'}}, {'50': '1'})},
                    {'100.stable': {'2': {'Button': 'live'}}})
        self.write('stable.json', {'m_Title': ['_m_Title', 'retired_stable']})
        data = build_mappings(self.repo)
        with contextlib.redirect_stdout(io.StringIO()) as log:
            check_equivalence(data, self.repo)
        self.assertIn('ignored: 1 differences between removed classes', log.getvalue())
        self.assertIn('_m_Title', log.getvalue())
        for target in ('retired_beta', 'retired_stable'):
            with self.subTest(current=target):
                self.write('webpack/100.stable.json', {'2': {'Button': target}})
                with self.assertRaisesRegex(ValueError, 'different target: 1'):
                    check_equivalence(data, self.repo)

    def test_a_difference_for_an_exported_alias_key_is_not_ignored(self):
        self.inputs({
            'old': module({'Button': {'50': 'K'}}, {'50': '2'}, 'old'),
            'm': module({'Title': {'0': 'K', '1': 'removed'}}, {'100': '1'}, 'm'),
        }, {'100.stable': {'1': {}, '2': {'Button': 'K'}}})
        self.write('stable.json', {
            'old': ['_old_Button', 'old_Button', 'K'],
            'm': ['_m_Title', 'm_Title', 'removed'],
        })
        data = build_mappings(self.repo)
        with self.assertRaises(ValueError) as caught:
            check_equivalence(data, self.repo)
        self.assertIn('extra in 2.2: 1', str(caught.exception))
        self.assertIn("'K': 2.1=None, 2.2='removed'", str(caught.exception))

    def test_mismatch_reports_missing_extra_and_changed_aliases_without_writing(self):
        self.inputs({'m': module({'Title': {'0': 'extra', '100': 'actual'}}, {'100': '1'})},
                    {'100.stable': {'1': {'Title': 'actual'}, '2': {'Button': 'expected'}}})
        self.write('stable.json', {'m_Title': ['_m_Title', 'missing', 'expected']})
        with self.assertRaises(ValueError) as caught:
            emit(self.repo)
        for detail in ('missing in 2.2: 1', 'extra in 2.2: 1', 'different target: 1',
                       "'_m_Title': 2.1='expected', 2.2='actual'"):
            self.assertIn(detail, str(caught.exception))
        self.assertFalse((self.repo / 'mappings.json').exists())

    def test_rejects_a_single_branch_string_and_missing_module_metadata(self):
        data = {'generated': 'now', 'versions': {'9': 'stable'}, 'literals': {}, 'module_mappings': {'m': {}}}
        with self.assertRaisesRegex(ValueError, 'Invalid branches'):
            check_structure(data)
        data['versions']['9'] = ['stable']
        with self.assertRaisesRegex(ValueError, 'ignore_webpack_keys'):
            check_structure(data)


if __name__ == '__main__':
    unittest.main()
