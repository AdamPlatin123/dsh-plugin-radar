#!/usr/bin/env python3
"""星数刷新离线回归测试，所有 Markdown 和缓存只在临时目录中创建。"""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('refresh_stars', Path(__file__).with_name('refresh-stars.py'))
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)


class RefreshStarsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.index = root / 'PLUGINS-ALL.md'
        self.index.write_text('# 索引\n', encoding='utf-8')
        self.domain = root / 'catalog/all'
        self.domain.mkdir(parents=True)
        self.cache = root / 'data/star-cache.json'
        self.cache.parent.mkdir()
        self.cache.write_text(json.dumps({'entries': {'o/6': {'star': 42}, 'o/7': {'star': 0}}}))
        self.live = {}
        self.rest = {}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.multiple(refresh, ROOT=root, TARGET=self.index,
                                                DOMAIN_DIR=self.domain, DRY=False))
        stack.enter_context(patch.multiple(refresh.ghql, resolve_token=lambda: 'offline',
                                                gql_batch=self.batch, rest_repo=self.fallback))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.errors = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def batch(self, repos, **kwargs):
        return {f'{o}/{n}'.lower(): {'stargazerCount': self.live[n]}
                for o, n in repos if n in self.live}

    def fallback(self, owner, name, **kwargs):
        return self.rest.get(name)

    def write_domain(self, name, numbers):
        path = self.domain / name
        path.write_text(''.join(f'- `[可用]` [{i}](https://github.com/o/{i}) ★42 — test\n'
                                for i in numbers), encoding='utf-8')
        return path

    def test_small_partition_under_half_keeps_last_known_stars(self):
        weak = self.write_domain('技能包.md', range(13))
        healthy = self.write_domain('编码开发.md', range(13, 18))
        self.live = {str(i): i for i in [*range(6), *range(13, 18)]}
        refresh.main()
        self.assertIn('技能包.md 解析率过低：6/13', self.errors.getvalue())
        entries = json.loads(self.cache.read_text())['entries']
        self.assertEqual(entries['o/0']['star'], 0)
        self.assertEqual(entries['o/6']['star'], 42)
        self.assertEqual(entries['o/7']['star'], 0)
        self.assertNotIn('o/8', entries)
        self.assertEqual(entries['o/17']['star'], 17)
        self.assertIn('o/6) ★42', weak.read_text())
        self.assertIn('o/17) 17', healthy.read_text())

    def test_global_threshold_ignores_duplicates_invalid_counts_and_cache(self):
        healthy = self.write_domain('a.md', [1, 2])
        self.write_domain('b.md', [1, 2, 6, 7, 8])
        self.live = {'1': 100, '2': 0, '6': None, '7': False, '8': -1}
        before = self.cache.read_bytes(), healthy.read_bytes()
        with self.assertRaisesRegex(SystemExit, '2/5'):
            refresh.main()
        self.assertEqual(before, (self.cache.read_bytes(), healthy.read_bytes()))

    def test_no_candidates_does_not_clear_cache(self):
        before = self.cache.read_bytes()
        with self.assertRaisesRegex(SystemExit, '0/0'):
            refresh.main()
        self.assertEqual(before, self.cache.read_bytes())

    def test_rest_rename_and_dry_run_at_half(self):
        domain = self.write_domain('a.md', [1, 6])
        self.rest['1'] = {'full_name': 'o/renamed', 'stargazers_count': 77}
        before = self.cache.read_bytes(), domain.read_bytes()
        with patch.object(refresh, 'DRY', True):
            refresh.main()
        self.assertEqual(before, (self.cache.read_bytes(), domain.read_bytes()))
        refresh.main()
        self.assertIn('o/renamed) 77', domain.read_text())
        self.assertEqual(json.loads(self.cache.read_text())['entries']['o/1']['star'], 77)


if __name__ == '__main__':
    unittest.main(verbosity=2)
