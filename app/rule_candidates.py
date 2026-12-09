"""双向沉淀：人工确认的模型结论 → 规则候选。

模型输出不稳定或反复出现的问题，由质控人员确认后沉淀为规则候选；维护者据此在
data/rules/registry.json 中新增规则并实现判定逻辑。候选本身不改评分、不自动写注册表。
"""
import datetime
import hashlib
import json
import os
import re
import tempfile

from . import config, db, rulereg

_NOISE = re.compile(r'[\s，,。；;：:、（）()\[\]【】“”"\'·\-]')
_DOUBT = re.compile(r'\[?存疑\]?')


def _norm(title):
    return _DOUBT.sub('', _NOISE.sub('', title or ''))


def fingerprint(finding):
    """同一问题跨病例去重：科室段落 + 维度 + 归一化标题。"""
    key = '|'.join([str(finding.get('section') or ''), str(finding.get('dimension') or ''),
                    _norm(finding.get('title'))])
    return hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]


def eligible(finding):
    """只有判断型（模型）结论需要沉淀；硬证据规则本身已经是规则。"""
    if not finding or (finding.get('origin') or '') != 'llm':
        return False
    if (finding.get('review_status') or '') != 'confirmed':
        return False
    return bool((finding.get('title') or '').strip())


def capture(finding, user=None):
    if not eligible(finding):
        return None
    user = user or {}
    sample = {
        'run_id': finding.get('run_id') or '',
        'case_id': finding.get('case_id') or '',
        'finding_id': finding.get('id') or '',
        'page': finding.get('page'),
        'doc': finding.get('doc') or '',
        'evidence': finding.get('evidence') or '',
        'analysis': finding.get('analysis') or '',
        'suggestion': finding.get('suggestion') or '',
        'confidence': finding.get('confidence'),
        'confirmed_by': user.get('display_name') or user.get('username') or '',
        'confirmed_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    return db.upsert_rule_candidate(
        fingerprint(finding), (finding.get('title') or '').strip(),
        finding.get('section') or '', finding.get('dimension') or '',
        finding.get('source') or '', finding.get('rule_id') or '', sample)


def entry_id(candidate):
    return 'R-CAND-' + candidate['id'][-6:].upper()


def is_promoted(candidate):
    try:
        rulereg.get(entry_id(candidate))
    except KeyError:
        return False
    return True


def registry_entry(candidate):
    """导出可粘贴进 registry.json 的条目；默认停用且不扣分，粘贴后不会改变现有评分。"""
    today = datetime.date.today().isoformat()
    section = config.SECTION_MAP.get(candidate.get('section') or '', {})
    return {
        'id': entry_id(candidate),
        'name': candidate.get('title') or '',
        'origin': 'rule',
        'section_key': candidate.get('section') or '',
        'section_name': section.get('name') or '',
        'dimension': candidate.get('dimension') or '',
        'deduction': 0,
        'grade_clause': '',
        'veto': False,
        'source': (f"沉淀自内涵质控 {candidate.get('origin_rule_id') or ''}"
                   f"（{candidate.get('occurrences') or 1} 次人工确认），规范依据待补充"),
        'evidence_kind': 'hard',
        'enabled': False,
        'version': today,
        'effective_from': today,
        'rule_code': '',
    }


def promote(candidate_id, write=False, path=None):
    """把已接受的候选写入 registry.json；默认 dry-run，只有 write=True 才落盘。

    写入前按注册表自身规则校验；条目默认 enabled=False、deduction=0，落盘后
    评分口径不变，维护者补齐规范依据与判定逻辑后再启用。
    """
    path = path or rulereg.REGISTRY_PATH
    candidate = db.get_rule_candidate(candidate_id)
    if not candidate:
        raise LookupError(f'规则候选不存在：{candidate_id}')
    if candidate.get('status') != 'accepted':
        raise ValueError(f"规则候选当前为 {candidate.get('status')}，需先在决策接口 accept")

    entry = registry_entry(candidate)
    with open(path, 'rb') as f:
        raw = f.read()
    rules, old_version = rulereg.validate(raw)
    for rule in rules:
        if rule.id == entry['id']:
            if _norm(rule.name) != _norm(entry['name']):
                raise ValueError(f"注册表 id 冲突：{rule.id} 已用于「{rule.name}」")
            return {'path': path, 'entry': entry, 'already': True, 'promoted': False,
                    'version': old_version}
        if (rule.section_key == entry['section_key']
                and _norm(rule.name) == _norm(entry['name'])):
            raise ValueError(f'注册表中已有同类规则 {rule.id}（{rule.name}），请人工核对是否合并')

    payload = json.loads(raw.decode('utf-8'))
    payload['rules'].append({k: v for k, v in entry.items()
                             if not (k == 'rule_code' and not v)})
    newline = '\r\n' if b'\r\n' in raw else '\n'
    new_raw = json.dumps(payload, ensure_ascii=False, indent=2).replace('\n', newline).encode('utf-8')
    _, new_version = rulereg.validate(new_raw)

    out = {'path': path, 'entry': entry, 'already': False, 'promoted': bool(write),
           'old_version': old_version, 'new_version': new_version}
    if not write:
        return out

    directory = os.path.dirname(path) or '.'
    fd, tmp = tempfile.mkstemp(dir=directory, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(new_raw)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    rulereg.reload()
    out['version'] = rulereg.version()
    return out


def _print_list(status='', limit=20):
    candidates = db.list_rule_candidates(status, limit)
    counts = db.rule_candidate_counts()
    summary = '，'.join(f'{k} {v["candidates"]}' for k, v in sorted(counts.items()))
    print(f'候选状态：{summary or "暂无"}')
    for c in candidates:
        print(f'{c["id"]}  次数 {c["occurrences"]}  {c["status"]}  '
              f'已落地 {("是" if is_promoted(c) else "否")}  {c["title"]}')
    if not candidates:
        print('（无）')


def _main(argv=None):
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog='python -m app.rule_candidates', description='规则候选 → 规则注册表')
    sub = parser.add_subparsers(dest='cmd', required=True)
    list_cmd = sub.add_parser('list', help='查看规则候选（按出现次数降序）')
    list_cmd.add_argument('--status', default='', choices=['', 'pending', 'accepted', 'rejected'])
    list_cmd.add_argument('--limit', type=int, default=20)
    show_cmd = sub.add_parser('show', help='查看单条候选的全部证据样本')
    show_cmd.add_argument('candidate_id')
    promote_cmd = sub.add_parser('promote', help='把已接受的候选写入 registry.json（默认只预览）')
    promote_cmd.add_argument('candidate_id')
    promote_cmd.add_argument('--write', action='store_true', help='确认写入 registry.json')
    args = parser.parse_args(argv)

    db.init_db()  # 幂等建表：允许在服务尚未重启时直接操作
    try:
        if args.cmd == 'list':
            _print_list(args.status, args.limit)
            return 0
        if args.cmd == 'show':
            candidate = db.get_rule_candidate(args.candidate_id)
            if not candidate:
                raise LookupError(f'规则候选不存在：{args.candidate_id}')
            print(json.dumps(candidate, ensure_ascii=False, indent=2))
            return 0
        result = promote(args.candidate_id, write=args.write)
    except (LookupError, ValueError) as exc:
        print(f'[失败] {exc}', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.write:
        print('[预览] 未写入；确认无误后加 --write 落盘', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())
