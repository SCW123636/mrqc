"""本地知识库：登记来源、版本和状态，支持后续增量补充与全文检索。"""
import hashlib
import os

from . import config, contracts, db

RECORD_QC_BASELINE = """# 病历质控规则基线 v1.1

## 规则分层
1. 国家规范底线：病历书写基本规范、住院病案首页数据填写质量规范、医疗机构病历管理规定、电子病历应用管理规范。
2. 国家监测口径：病案管理质量控制指标、医疗质量安全核心制度落实情况监测指标。
3. 上海参考：病案首页平台与附页、国家临床版编码省级维护、外送检测知情同意等；未取得可核验的全市统一评分表。
4. 院内评分：当前2021版评分为系统配置稿，不是院方正式发布原件，须由院方确认后启用。
5. 语义安全复核：诊断依据、编码正确性、用药合理性、签名真实性等由人工复核。

## 判定原则
- 硬证据可自动判定；证据不足输出“无法判定”，不得直接判通过或扣分。
- ICD小词表未命中不能作为主要诊断错误或单项否决依据。
- OCR未识别到签名不能判定签名缺失。
- 普通会诊完成时限与记录书写时限分开检查；术后首次病程记录按及时完成要求处理。
- 危急值处理、出院记录24小时、抢救记录6小时、死亡病例讨论1周、入院72小时内病情沟通，以及术前、麻醉、安全核查、替代方案等阴性识别项，只转人工核对。
- 任何自动否决须有明确法规或院方正式条款依据，语义提示不得自动扣分。

## 当前限制
- 尚未取得示范医院正式评分表原件。
- 尚未取得全市统一评分、甲乙丙边界和否决清单的官方全文。
- ICD-10与药品知识子集仅覆盖演示数据，生产环境需替换为院内全量知识库。
"""


def _seed(domain, title, content, source, version, tags, status='active'):
    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
    current = db.current_knowledge_document(domain, title)
    if current and current['sha256'] == digest:
        return
    existing = db.find_knowledge_document(domain, title, version)
    if existing:
        if existing['sha256'] == digest:
            return
        revision = 2
        while db.find_knowledge_document(domain, title, f'{version}.{revision}'):
            revision += 1
        version = f'{version}.{revision}'
    current = db.current_knowledge_document(domain, title)
    db.add_knowledge_document(domain, title, content, source=source, version=version,
                              status=status, tags=tags, created_by='system',
                              supersedes_id=current['id'] if current else '')


def ensure_seed_documents():
    _seed('contract_review', '合同辅助审核基线规则', contracts.CONTRACT_BASELINE,
          '《中华人民共和国民法典》合同编及院内辅助审核清单', '1.0',
          '合同,必备要素,风险条款,人工复核')
    _seed('record_qc', '病历质控规则基线', RECORD_QC_BASELINE,
          '国家规范、监测指标与院内配置稿分层整理', '1.1',
          '病历质控,规则分层,判定边界')
    candidates = [
        ('shared', '知识库来源与版本登记', os.path.join(config.BASE_DIR, 'external', '知识库来源与版本.md'),
         '系统维护登记', '2026-11-27', '来源,版本,知识治理', 'active'),
        ('record_qc', '院内病历质量检查评分规则2021版配置',
         os.path.join(config.RULES_DIR, '院内病历质量检查评分规则2021版配置.md'),
         '系统配置稿，非院方正式发布版本', '2021-config', '院内评分,待院方确认', 'draft'),
        ('record_qc', '院内病历内涵质控补充要点',
         os.path.join(config.RULES_DIR, '院内病历内涵质控补充要点.md'),
         '系统内置示例规则', '2026-11-20', '内涵质控,示例', 'draft'),
    ]
    for domain, title, path, source, version, tags, status in candidates:
        if not os.path.isfile(path):
            continue
        with open(path, encoding='utf-8', errors='ignore') as handle:
            content = handle.read()
        _seed(domain, title, content, source, version, tags, status)


def search_knowledge(query='', domain='', limit=50, include_history=False):
    query = (query or '').strip()
    rows = db.list_knowledge_documents(domain=domain, query=query, limit=limit,
                                       include_history=include_history)
    out = []
    for row in rows:
        content = row.get('content') or ''
        excerpt = content
        if query:
            pos = content.lower().find(query.lower())
            if pos >= 0:
                start = max(0, pos - 90)
                excerpt = content[start:start + 260]
            else:
                excerpt = content[:260]
        item = {key: row.get(key) for key in
                ('id', 'domain', 'title', 'source', 'version', 'status', 'tags',
                 'is_current', 'created_at', 'updated_at')}
        item['excerpt'] = excerpt.strip()
        out.append(item)
    return out
