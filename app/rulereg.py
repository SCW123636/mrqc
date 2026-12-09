"""规则注册表：规则元数据（启用状态、扣分、依据、版本）的唯一来源。

新增或停用规则只改 data/rules/registry.json；rules/insrules/semantic 只负责判定逻辑，
scoring 的规则目录与 /api/rules 均由此生成。registry.json 内容变化会改变 version()，
用于在质控结果中记录规则集版本以便回放。
"""
import hashlib
import json
import os

from pydantic import BaseModel, Field

from . import config

REGISTRY_PATH = os.path.join(config.RULES_DIR, 'registry.json')

ORIGINS = ('rule', 'llm', 'insurance')
EVIDENCE_KINDS = ('hard', 'judgement')


class RuleMeta(BaseModel):
    id: str
    name: str
    origin: str
    section_key: str
    section_name: str
    dimension: str
    deduction: float = 0
    grade_clause: str = ''
    veto: bool = False
    source: str
    evidence_kind: str
    enabled: bool = True
    version: str
    effective_from: str
    rule_code: str = ''

    @property
    def score(self):
        """扣分值：整数分保持 int，避免接口与报告中出现 2.0 这类写法。"""
        return int(self.deduction) if float(self.deduction).is_integer() else self.deduction

    def catalog_row(self):
        return {'id': self.id, 'section': self.section_name, 'dimension': self.dimension,
                'title': self.name, 'deduction': self.score, 'grade_clause': self.grade_clause,
                'source': self.source, 'origin': self.origin, 'veto': self.veto,
                'enabled': self.enabled, 'evidence_kind': self.evidence_kind,
                'version': self.version}

    def check_view(self):
        """semantic 质控点视图：section 用 key，其余与注册表一致。"""
        return {'id': self.id, 'name': self.name, 'section': self.section_key,
                'dimension': self.dimension, 'deduction': self.score}


class _Registry(BaseModel):
    schema_: int = Field(alias='schema')
    rules: list[RuleMeta]


_CACHE = {}


def validate(raw):
    """校验注册表字节内容，返回 (rules, version)；不读写缓存。"""
    data = _Registry.model_validate(json.loads(raw.decode('utf-8')))
    by_id = {}
    for r in data.rules:
        if r.id in by_id:
            raise ValueError(f'规则注册表存在重复 id：{r.id}')
        if r.origin not in ORIGINS:
            raise ValueError(f'{r.id} origin 非法：{r.origin}')
        if r.evidence_kind not in EVIDENCE_KINDS:
            raise ValueError(f'{r.id} evidence_kind 非法：{r.evidence_kind}')
        by_id[r.id] = r
    return data.rules, hashlib.sha256(raw).hexdigest()[:12]


def _load():
    if 'rules' in _CACHE:
        return _CACHE
    with open(REGISTRY_PATH, 'rb') as f:
        raw = f.read()
    rules, ver = validate(raw)
    _CACHE['rules'] = rules
    _CACHE['by_id'] = {r.id: r for r in rules}
    _CACHE['version'] = ver
    return _CACHE


def reload():
    """清空缓存，下次读取重新解析 registry.json。"""
    _CACHE.clear()


def version():
    return _load()['version']


def all():
    return list(_load()['rules'])


def get(rule_id):
    try:
        return _load()['by_id'][rule_id]
    except KeyError:
        raise KeyError(f'规则未在注册表中登记：{rule_id}') from None


def by_origin(origin):
    return [r for r in _load()['rules'] if r.origin == origin]


def is_enabled(rule_id):
    return get(rule_id).enabled


def catalog_rows():
    return [r.catalog_row() for r in _load()['rules']]
