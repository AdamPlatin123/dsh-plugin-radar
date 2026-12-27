#!/usr/bin/env python3
"""每日全量刷新 PLUGINS-ALL.md 行内星数。

候选 = PLUGINS-ALL.md 全部 GitHub 引用（列表行含无数字兜底行 + 兼容旧表格行）；GraphQL 每 50 仓一批查 stargazerCount
（REST 逐仓会超 GITHUB_TOKEN 每小时限额）。仅改写行内星数数字，其余文本不动；
查不到的条目保留原值。分区解析率过低只告警，全部候选去重后成功解析低于
半数时中止（防 token 失效产生大面积误写）。--dry 不写 Markdown 或缓存。

P3 起 GraphQL 批量与 REST 改名回退收敛至 engine/lib/radar/ghql.py（urllib 直连，
token 不进 argv；限速感知）。

依赖：环境变量 GH_TOKEN（或 gh auth token）；python3 纯标准库。
用法：GH_TOKEN=... python3 scripts/refresh-stars.py [--dry]
"""
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine' / 'lib'))
from radar import ghql  # noqa: E402

DRY = '--dry' in sys.argv
TARGET = ROOT / 'PLUGINS-ALL.md'
DOMAIN_DIR = ROOT / 'catalog' / 'all'

def _targets():
    files = [TARGET]
    if DOMAIN_DIR.is_dir():
        files += sorted(DOMAIN_DIR.glob('*.md'))
    return files
BATCH = 50
MIN_RESOLVE_RATIO = 0.5  # 解析成功率守门

# 列表行格式（PLUGINS-ALL 现行统一口径）：- `[判定]` [name](url) 123 — desc
# 数字段可省（星数未知——登记兜底行渲染留空）：缺数字时首次刷新补入，此后与普通行同刷。
# 分组：1=前缀 2=owner 3=repo 4=可选数字 5=尾部（—）
LIST_RE = re.compile(
    r'- (?:[^\[`]* )?`\[([^\]]+)\]` \[([^\]]+)\]\(https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\)[ \t]*'
    r'(?:(★?\d+)[ \t]*)?(—)')
# 兼容旧表格行：| [name](url) | 123 |（分组：1=前缀 3=owner 4=repo 5=数字 6=尾部）
TABLE_RE = re.compile(
    r'(\|[ \t]*\[([^\]]+)\]\(https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\)[ \t]*\|[ \t]*)'
    r'(\d+)([ \t]*\|)')


def valid_star(value):
    return type(value) is int and value >= 0


def process(path, token):
    """收集候选、有效星数和待写内容，等全局检查通过后再写文件。"""
    text = path.read_text(encoding='utf-8')
    entries = []  # (owner, name)
    seen = set()
    for m in LIST_RE.finditer(text):
        key = (m.group(3), m.group(4))
        if key not in seen:
            seen.add(key)
            entries.append(key)
    for m in TABLE_RE.finditer(text):
        key = (m.group(3), m.group(4))
        if key not in seen:
            seen.add(key)
            entries.append(key)
    if not entries:
        # 索引页（PLUGINS-ALL.md）拆分后本无条目行，属预期；域文件零条目仅告警不中断
        if os.path.basename(path) == 'PLUGINS-ALL.md':
            return set(), {}, None
        print(f'[stars] {os.path.basename(path)} 未解析到条目（格式漂移？），跳过', file=sys.stderr)
        return set(), {}, None

    stars = {}
    renames = {}
    for i in range(0, len(entries), BATCH):
        nodes = ghql.gql_batch(entries[i:i + BATCH], token=token, on_rename=renames.__setitem__)
        stars.update({key: node['stargazerCount'] for key, node in nodes.items()
                      if valid_star(node.get('stargazerCount'))})

    # REST 301 回退（改名仓）：GraphQL repository(owner,name) 对旧名返回 null（不跟 301）；
    # REST /repos/<old> 跟随重定向取新 full_name + stargazers_count——补星数并记改名映射
    for o, n in [(o, n) for o, n in entries if f'{o}/{n}'.lower() not in stars]:
        d = ghql.rest_repo(o, n, token=token) or {}
        full, sc = d.get('full_name'), d.get('stargazers_count')
        if not full or not valid_star(sc):
            continue
        key = f'{o}/{n}'.lower()
        stars[key] = sc
        if full.lower() != key:
            renames[key] = full
    if renames:
        print(f'[stars] REST 回退改名仓 {len(renames)} 个：' +
              ', '.join(f'{k} → {v}' for k, v in list(renames.items())[:5]))

    candidates = {f'{o}/{n}'.lower() for o, n in entries}
    resolved = len(stars)
    if resolved < len(candidates) * MIN_RESOLVE_RATIO:
        print(f'::warning::[stars] {path.name} 解析率过低：{resolved}/{len(candidates)}，'
              '未解析项保留原值', file=sys.stderr)
    changed = [0]

    def sub_list(m):
        # 分组：1=判定 2=名称 3=owner 4=repo 5=可选数字 6=—
        key = f'{m.group(3)}/{m.group(4)}'.lower()
        cur = int(m.group(5).lstrip('★')) if m.group(5) is not None else None
        if key not in stars:
            return m.group(0)
        if key in renames:
            full = renames[key]
            o2, n2 = full.split('/')
            name = n2 if m.group(2).lower() == m.group(4).lower() else m.group(2)
            changed[0] += 1
            return f'- `[{m.group(1)}]` [{name}](https://github.com/{full}) {stars[key]} {m.group(6)}'
        if stars[key] != cur:
            changed[0] += 1
            return f'- `[{m.group(1)}]` [{m.group(2)}](https://github.com/{m.group(3)}/{m.group(4)}) {stars[key]} {m.group(6)}'
        return m.group(0)

    def sub_table(m):
        key = f'{m.group(3)}/{m.group(4)}'.lower()
        if key in stars and stars[key] != int(m.group(5)):
            changed[0] += 1
            return f'{m.group(1)}{stars[key]}{m.group(6)}'
        return m.group(0)

    new_text = LIST_RE.sub(sub_list, text)
    new_text = TABLE_RE.sub(sub_table, new_text)
    print(f'[stars] {path.name} 候选 {len(candidates)} | 解析 {resolved} | 星数变化 {changed[0]}')
    return candidates, stars, new_text if changed[0] else None


def main():
    token = ghql.resolve_token()
    if not token:
        sys.exit('[错误] 缺少 GH_TOKEN（且 gh auth token 不可用）')
    files = _targets()
    print(f'[stars] 目标文件 {len(files)}：' + ', '.join(os.path.basename(f) for f in files[:4]) + ('…' if len(files) > 4 else ''))
    candidates, fresh, edits = set(), {}, {}
    for f in files:
        keys, stars, new_text = process(f, token)
        candidates.update(keys)
        fresh.update(stars)
        if new_text is not None:
            edits[f] = new_text

    # 去重后按仓库计数，避免小分区或跨分区重复项左右全局判断。旧缓存不计入成功率。
    if not candidates or len(fresh) < len(candidates) * MIN_RESOLVE_RATIO:
        sys.exit(f'[中止] 全局星数解析率过低：{len(fresh)}/{len(candidates)}')
    cache = ROOT / 'data' / 'star-cache.json'
    previous = json.loads(cache.read_text(encoding='utf-8'))['entries'] if cache.exists() else {}
    entries = {k: v for k, v in previous.items()
               if k not in fresh and isinstance(v, dict) and valid_star(v.get('star'))}
    print(f'[star-cache] 本轮解析 {len(fresh)}/{len(candidates)}，保留旧值 {len(entries)} 条')
    if DRY:
        return
    entries.update({k: {'star': v} for k, v in fresh.items()})
    sc = {'updated': time.strftime('%Y-%m-%d'), 'entries': entries}
    for path, new_text in edits.items():
        path.write_text(new_text, encoding='utf-8')
    cache.write_text(json.dumps(sc, ensure_ascii=False, separators=(',', ':')) + '\n',
                     encoding='utf-8')


if __name__ == '__main__':
    main()
