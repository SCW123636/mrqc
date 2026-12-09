"""合同文本解析与辅助审核：输出风险提示和原文证据，不替代法务判断。"""
import hashlib
import io
import json
import os
import re
import unicodedata
from collections import Counter
from datetime import datetime

from docx import Document
from pypdf import PdfReader

from . import config, llm

SUPPORTED_EXTENSIONS = {'.txt', '.md', '.docx', '.pdf'}
MAX_FILE_SIZE = 20 * 1024 * 1024
SEVERITY_ORDER = {'high': 0, 'medium': 1, 'low': 2}

CONTRACT_BASELINE = """# 合同辅助审核基线规则 v1

## 使用边界
- 本规则用于发现合同要素缺失、文本矛盾和需要法务关注的风险条款。
- 输出均为辅助提示，不构成法律意见，不自动认定合同有效或无效。
- 涉及责任限制、格式条款、数据与个人信息、知识产权、争议解决的结论须由法务复核。

## 必备要素
1. 合同主体：至少明确两方主体及其角色。
2. 标的或服务内容：明确采购、服务、工程、租赁或合作范围。
3. 价款或报酬：明确金额、币种及含税口径。
4. 履行与验收：明确履行期限、地点、方式、交付成果和验收标准。
5. 支付与结算：明确付款节点、发票和结算方式。
6. 违约责任与争议解决：明确违约处理和争议解决方式。
7. 签署：明确签字、盖章、法定代表人或授权代表及签署日期。

## 重点复核
- 总价大小写、日期先后、条款编号是否一致。
- 是否存在单方变更、自动续期、预付款、无限责任等需要议价的条款。
- 涉及病历、患者、个人信息或数据时，是否约定保密、数据安全与个人信息保护。
- 涉及软件、系统或技术成果时，是否约定知识产权和成果归属。

依据参考：《中华人民共和国民法典》合同编关于合同内容、履行、变更、解除、违约责任及格式条款的规定。具体适用以院方法务确认口径为准。
"""


def normalize_text(text):
    text = unicodedata.normalize('NFKC', text or '').replace('\x00', '')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'[\t \u3000]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def extract_text(filename, data):
    name = (filename or '').lower()
    suffix = next((ext for ext in SUPPORTED_EXTENSIONS if name.endswith(ext)), '')
    if not suffix:
        raise ValueError('仅支持 TXT、Markdown、DOCX 和 PDF 文件')
    if len(data) > MAX_FILE_SIZE:
        raise ValueError('文件超过20MB限制')
    if suffix in ('.txt', '.md'):
        for encoding in ('utf-8-sig', 'gb18030'):
            try:
                return normalize_text(data.decode(encoding))
            except UnicodeDecodeError:
                continue
        raise ValueError('文本编码无法识别，请另存为UTF-8后上传')
    try:
        if suffix == '.docx':
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    parts.append(' | '.join(cell.text for cell in row.cells))
            return normalize_text('\n'.join(parts))
        reader = PdfReader(io.BytesIO(data))
        return normalize_text('\n'.join((page.extract_text() or '') for page in reader.pages))
    except Exception as exc:
        raise ValueError(f'文档解析失败：{exc}') from exc


def _excerpt(text, match, radius=65):
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    value = text[start:end].replace('\n', ' ').strip()
    return f'…{value}…' if start or end < len(text) else value


def _first(pattern, text, flags=0):
    return re.search(pattern, text, flags)


def _finding(rule_id, title, category, severity, required, status, explanation,
             suggestion, evidence='', confidence=0.9, needs_human_review=True):
    return {
        'rule_id': rule_id, 'title': title, 'category': category,
        'severity': severity, 'required': required, 'status': status,
        'explanation': explanation, 'suggestion': suggestion,
        'evidence': evidence, 'confidence': confidence,
        'needs_human_review': needs_human_review,
    }


# 内置检查项目录：与 review_contract 中每条检查的编号、分类、等级和必备属性一致。
CONTRACT_RULE_CATALOG = [
    {'id': 'CTR-PARTY-01', 'title': '合同主体不完整', 'category': '主体', 'severity': 'high',
     'required': True, 'source': '《民法典》合同编·合同内容；院内辅助审核清单',
     'explanation': '未识别到至少两类合同主体角色，无法确认交易双方。',
     'suggestion': '补充双方完整名称、统一社会信用代码及联系方式。'},
    {'id': 'CTR-SUBJECT-01', 'title': '缺少标的或服务范围', 'category': '标的', 'severity': 'high',
     'required': True, 'source': '《民法典》合同编·合同内容',
     'explanation': '未检索到标的、服务内容或采购范围的表述。',
     'suggestion': '明确采购、服务、工程、租赁或合作范围。'},
    {'id': 'CTR-TERM-01', 'title': '缺少履行期限', 'category': '期限', 'severity': 'medium',
     'required': True, 'source': '《民法典》合同编·履行期限',
     'explanation': '未检索到履行期限、交付时间或服务周期。',
     'suggestion': '明确起止日期、交付节点或服务周期。'},
    {'id': 'CTR-AMOUNT-01', 'title': '缺少合同金额', 'category': '价款', 'severity': 'medium',
     'required': True, 'source': '《民法典》合同编·价款或报酬',
     'explanation': '未检索到金额、价款或报酬的表述。',
     'suggestion': '明确金额、币种及含税口径。'},
    {'id': 'CTR-PAY-01', 'title': '缺少支付与结算安排', 'category': '支付', 'severity': 'high',
     'required': True, 'source': '《民法典》合同编·价款支付',
     'explanation': '未检索到付款、结算或发票安排。',
     'suggestion': '明确付款节点、发票和结算方式。'},
    {'id': 'CTR-PERFORM-01', 'title': '缺少履行与验收安排', 'category': '履行', 'severity': 'medium',
     'required': True, 'source': '《民法典》合同编·履行与验收',
     'explanation': '未检索到履行方式、交付成果或验收标准。',
     'suggestion': '明确履行期限、地点、方式、交付成果和验收标准。'},
    {'id': 'CTR-BREACH-01', 'title': '缺少违约责任', 'category': '责任', 'severity': 'medium',
     'required': True, 'source': '《民法典》合同编·违约责任',
     'explanation': '未检索到违约责任或赔偿安排。',
     'suggestion': '明确迟延履行、质量不合格和解除情形的责任。'},
    {'id': 'CTR-DISPUTE-01', 'title': '缺少争议解决方式', 'category': '争议', 'severity': 'medium',
     'required': True, 'source': '《民法典》合同编·争议解决',
     'explanation': '未检索到争议解决条款。',
     'suggestion': '明确协商、诉讼或仲裁方式及管辖机构。'},
    {'id': 'CTR-SIGN-01', 'title': '缺少签署信息', 'category': '签署', 'severity': 'high',
     'required': True, 'source': '《民法典》合同编·合同成立',
     'explanation': '未检索到签字、盖章或签署日期。',
     'suggestion': '补充签字盖章、法定代表人或授权代表及签署日期。'},
    {'id': 'CTR-CHANGE-01', 'title': '缺少变更与解除安排', 'category': '解除', 'severity': 'medium',
     'required': True, 'source': '《民法典》合同编·变更与解除',
     'explanation': '未检索到合同变更或解除的约定。',
     'suggestion': '明确变更与解除的条件、通知和后果。'},
    {'id': 'CTR-AMOUNT-02', 'title': '合同总价金额不一致', 'category': '一致性', 'severity': 'high',
     'required': True, 'source': '合同文本一致性核对',
     'explanation': '同一总价表述中识别到不同金额。',
     'suggestion': '核对大小写金额、分项报价和含税口径。'},
    {'id': 'CTR-DATE-02', 'title': '合同期限日期顺序异常', 'category': '一致性', 'severity': 'high',
     'required': True, 'source': '合同文本一致性核对',
     'explanation': '识别到结束日期早于开始日期。',
     'suggestion': '核对合同期限并修正日期。'},
    {'id': 'CTR-CLAUSE-01', 'title': '条款编号重复', 'category': '一致性', 'severity': 'medium',
     'required': False, 'source': '合同文本一致性核对',
     'explanation': '存在重复条款编号。',
     'suggestion': '核对是否缺条、重号或复制粘贴。'},
    {'id': 'CTR-PLACEHOLDER-01', 'title': '存在未填写占位内容', 'category': '完整性', 'severity': 'medium',
     'required': False, 'source': '合同文本完整性核对',
     'explanation': '正文中仍有下划线、待定或待填标记。',
     'suggestion': '在签署前补齐占位内容并复核。'},
    {'id': 'CTR-DATA-01', 'title': '涉及数据但缺少保护条款', 'category': '数据合规', 'severity': 'high',
     'required': False, 'source': '《个人信息保护法》《数据安全法》',
     'explanation': '合同涉及数据或个人信息，但未识别到保密与数据安全约定。',
     'suggestion': '由法务补充数据处理目的、范围、安全措施、泄露处置和删除返还要求。'},
    {'id': 'CTR-IP-01', 'title': '涉及成果但缺少知识产权约定', 'category': '知识产权', 'severity': 'medium',
     'required': False, 'source': '《民法典》合同编·技术成果归属',
     'explanation': '合同涉及软件、系统或技术成果，但未识别到知识产权归属。',
     'suggestion': '补充背景知识产权、交付成果归属、许可范围和源代码交接约定。'},
    {'id': 'CTR-RISK-01', 'title': '单方变更或解除条款', 'category': '议价风险', 'severity': 'medium',
     'required': False, 'source': '《民法典》合同编·格式条款',
     'explanation': '识别到一方可单方变更、调整或解除的表述。',
     'suggestion': '核对触发条件、通知程序和补偿安排。'},
    {'id': 'CTR-RISK-02', 'title': '自动续期条款', 'category': '议价风险', 'severity': 'medium',
     'required': False, 'source': '《民法典》合同编·格式条款',
     'explanation': '识别到自动续期或视为同意续签的表述。',
     'suggestion': '确认续期次数、提前通知和退出机制。'},
    {'id': 'CTR-RISK-03', 'title': '预付款安排', 'category': '资金风险', 'severity': 'medium',
     'required': False, 'source': '院内资金与履约担保要求',
     'explanation': '识别到预付款或签约后付款安排。',
     'suggestion': '核对付款比例、履约担保和退款条件。'},
    {'id': 'CTR-RISK-04', 'title': '加重责任或免责边界', 'category': '责任风险', 'severity': 'medium',
     'required': False, 'source': '《民法典》合同编·格式条款',
     'explanation': '识别到可能加重责任或扩大免责边界的表述。',
     'suggestion': '由法务核对责任上限、例外情形和条款效力。'},
]

_CUSTOM_CACHE = {}


def load_custom_rules():
    """读取已生效的自定义规则；文件按修改时间缓存，规则制定写入后自动失效。"""
    path = os.path.join(config.RULES_DIR, 'contract_custom_rules.json')
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _CUSTOM_CACHE.clear()
        return []
    if _CUSTOM_CACHE.get('mtime') == mtime:
        return _CUSTOM_CACHE['rules']
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
        rules = [rule for rule in (data.get('rules') or []) if rule.get('enabled', True)]
    except (OSError, ValueError):
        rules = []
    _CUSTOM_CACHE['mtime'] = mtime
    _CUSTOM_CACHE['rules'] = rules
    return rules


def reset_custom_rules():
    _CUSTOM_CACHE.clear()


def rule_catalog():
    """规则制定页用的目录：内置检查项 + 已生效的自定义规则。"""
    builtin = [dict(rule, origin='builtin') for rule in CONTRACT_RULE_CATALOG]
    custom = [dict(rule, origin='custom', required=False) for rule in load_custom_rules()]
    return builtin + custom


def _parse_date(value):
    value = value.replace('年', '-').replace('月', '-').replace('日', '')
    value = value.replace('.', '-').replace('/', '-').strip('-')
    return datetime.strptime(value, '%Y-%m-%d').date()


def _chinese_number(value):
    digits = {'零': 0, '壹': 1, '贰': 2, '叁': 3, '肆': 4, '伍': 5,
              '陆': 6, '柒': 7, '捌': 8, '玖': 9, '两': 2}
    units = {'拾': 10, '佰': 100, '仟': 1000}
    total = section = number = 0
    for char in value:
        if char in digits:
            number = digits[char]
        elif char in units:
            section += (number or 1) * units[char]
            number = 0
        elif char == '万':
            total += (section + number) * 10000
            section = number = 0
        elif char == '亿':
            total = (total + section + number) * 100000000
            section = number = 0
    return total + section + number


def _amount_value(number, unit):
    number = float(number.replace(',', ''))
    return number * {'亿': 100000000, '万': 10000}.get(unit, 1)


def _total_amounts(text):
    amounts = []
    label = re.compile(r'(?:合同(?:总)?金额|合同总价|含税总价|总价款|合同价款)[^。；;\n]{0,100}')
    for match in label.finditer(text):
        segment = match.group(0)
        for item in re.finditer(r'人民币\s*([零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+)\s*元(?:整)?', segment):
            amounts.append(_chinese_number(item.group(1)))
        for item in re.finditer(r'(?:人民币|RMB|¥)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(亿|万)?元?', segment, re.I):
            amounts.append(_amount_value(item.group(1), item.group(2)))
    return amounts


def _manual_review_result(reason, contract_type=''):
    return {
        'status': 'needs_manual_review', 'contract_type': contract_type,
        'completion_score': None, 'risk_level': '需人工复核',
        'summary': reason, 'counts': {'total': 0, 'high': 0, 'medium': 0, 'low': 0},
        'findings': [], 'checklist': [], 'warnings': [reason],
    }


def review_contract(text, contract_type=''):
    text = normalize_text(text)
    if len(re.sub(r'\s+', '', text)) < 30:
        return _manual_review_result('可提取文本过短，无法可靠识别合同要素，请人工核对原件。', contract_type)
    if not re.search(r'[\u4e00-\u9fff]', text):
        return _manual_review_result('当前规则面向中文合同，未识别到中文正文，请转人工审核。', contract_type)

    checks = []

    def add(item):
        checks.append(item)

    match = _first(r'(甲方|乙方|出租方|承租方|委托方|受托方|采购人|供应商|发包方|承包方|服务方|接受服务方)', text)
    roles = set(re.findall(r'甲方|乙方|出租方|承租方|委托方|受托方|采购人|供应商|发包方|承包方|服务方|接受服务方', text))
    if len(roles) < 2:
        add(_finding('CTR-PARTY-01', '合同主体不完整', '主体', 'high', True, 'issue',
                     f'仅识别到{len(roles)}类合同主体角色，无法确认交易双方。',
                     '补充双方完整名称、统一社会信用代码及联系方式。',
                     _excerpt(text, match) if match else '', 0.98))
    else:
        add(_finding('CTR-PARTY-01', '合同主体', '主体', 'low', True, 'pass',
                     '已识别至少两类合同主体角色。', '人工核对主体名称和签约资格。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'标的|服务内容|服务范围|采购内容|工程内容|合作内容|租赁物|工作成果|交付内容', text)
    if not match:
        add(_finding('CTR-SUBJECT-01', '缺少标的或服务范围', '标的', 'high', True, 'issue',
                     '未检索到明确的合同标的、服务范围或交付内容。', '补充可验收的标的、范围、成果和边界。'))
    else:
        add(_finding('CTR-SUBJECT-01', '合同标的', '标的', 'low', True, 'pass',
                     '已识别标的或服务范围表述。', '人工核对范围是否清晰、可履行。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'合同期限|服务期限|履行期限|租赁期限|有效期|自\s*\d{4}.{0,8}至\s*\d{4}|为期', text)
    if not match:
        add(_finding('CTR-TERM-01', '缺少履行期限', '期限', 'medium', True, 'issue',
                     '未检索到合同期限或履行期限。', '明确起止日期、工期或服务期间。'))
    else:
        add(_finding('CTR-TERM-01', '履行期限', '期限', 'low', True, 'pass',
                     '已识别期限表述。', '人工核对期限与交付、付款节点是否匹配。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'(?:合同(?:总)?金额|合同总价|含税总价|总价款|合同价款|价款|费用|租金|报酬)[^。；;\n]{0,60}(?:[0-9]|人民币|壹|贰|叁|肆|伍|陆|柒|捌|玖)', text)
    if not match:
        add(_finding('CTR-AMOUNT-01', '缺少合同金额', '价款', 'medium', True, 'issue',
                     '未检索到明确的合同金额或计价表述。', '补充币种、含税金额、大写金额及计价方式。'))
    else:
        add(_finding('CTR-AMOUNT-01', '合同金额', '价款', 'low', True, 'pass',
                     '已识别金额或计价表述。', '人工核对含税口径、大小写及付款节点。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'支付|付款|结算|发票|拨款|分期', text)
    if not match:
        add(_finding('CTR-PAY-01', '缺少支付与结算安排', '支付', 'high', True, 'issue',
                     '未检索到付款、结算或发票安排。', '明确付款节点、比例、发票类型和结算条件。'))
    else:
        add(_finding('CTR-PAY-01', '支付与结算', '支付', 'low', True, 'pass',
                     '已识别支付或结算条款。', '人工核对付款条件是否与验收结果挂钩。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'交付|验收|成果|履行方式|履行地点|工期|交货', text)
    if not match:
        add(_finding('CTR-PERFORM-01', '缺少履行与验收安排', '履行', 'medium', True, 'issue',
                     '未检索到交付、验收或履行方式。', '补充履行地点、交付成果、验收标准和异议期限。'))
    else:
        add(_finding('CTR-PERFORM-01', '履行与验收', '履行', 'low', True, 'pass',
                     '已识别履行或验收表述。', '人工核对验收标准是否客观、可执行。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'违约|赔偿责任|违约金|损失赔偿', text)
    if not match:
        add(_finding('CTR-BREACH-01', '缺少违约责任', '责任', 'medium', True, 'issue',
                     '未检索到违约责任或赔偿安排。', '明确迟延履行、质量不合格和解除情形的责任。'))
    else:
        add(_finding('CTR-BREACH-01', '违约责任', '责任', 'low', True, 'pass',
                     '已识别违约责任条款。', '人工核对责任是否对等、违约金是否合理。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'争议|仲裁|诉讼|管辖|人民法院', text)
    if not match:
        add(_finding('CTR-DISPUTE-01', '缺少争议解决方式', '争议', 'medium', True, 'issue',
                     '未检索到争议解决条款。', '明确协商、诉讼或仲裁方式及管辖机构。'))
    else:
        add(_finding('CTR-DISPUTE-01', '争议解决', '争议', 'low', True, 'pass',
                     '已识别争议解决条款。', '人工核对仲裁与诉讼约定是否清晰、是否冲突。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'签字|盖章|法定代表人|授权代表|授权委托', text)
    if not match:
        add(_finding('CTR-SIGN-01', '缺少签署信息', '签署', 'high', True, 'issue',
                     '未检索到签字、盖章或授权代表信息。', '补充签署页、授权依据、签署日期和盖章位置。'))
    else:
        add(_finding('CTR-SIGN-01', '签署信息', '签署', 'low', True, 'pass',
                     '已识别签署安排。', '人工核验签字、盖章和授权文件。',
                     _excerpt(text, match), 0.8, False))

    match = _first(r'解除|终止|变更', text)
    if not match:
        add(_finding('CTR-CHANGE-01', '缺少变更与解除安排', '解除', 'medium', True, 'issue',
                     '未检索到合同变更、解除或终止安排。', '补充变更程序、解除条件和终止后结算方式。'))
    else:
        add(_finding('CTR-CHANGE-01', '变更与解除', '解除', 'low', True, 'pass',
                     '已识别变更或解除条款。', '人工核对解除条件和通知程序。',
                     _excerpt(text, match), 0.8, False))

    amounts = sorted({round(value, 2) for value in _total_amounts(text)})
    evidence = '；'.join(f'{value:,.2f}元' if value % 1 else f'{int(value):,}元' for value in amounts)
    if len(amounts) > 1:
        add(_finding('CTR-AMOUNT-02', '合同总价金额不一致', '一致性', 'high', True, 'issue',
                     '同一总价表述中识别到不同金额。', '核对大小写金额、分项报价和含税口径。',
                     evidence, 0.96))
    else:
        add(_finding('CTR-AMOUNT-02', '总价一致性', '一致性', 'low', True, 'pass',
                     '未发现同一总价表述中的金额冲突。', '仍须人工核对分项金额与付款计划。',
                     evidence, 0.75, False))

    date_pattern = r'((?:19|20)\d{2})\s*[年./-]\s*(0?[1-9]|1[0-2])\s*[月./-]\s*(0?[1-9]|[12]\d|3[01])\s*日?'
    bad_date = None
    for item in re.finditer(r'(?:自|从)\s*' + date_pattern + r'\s*(?:起)?\s*(?:至|到)\s*' + date_pattern, text):
        try:
            start = _parse_date('-'.join(item.group(1, 2, 3)))
            end = _parse_date('-'.join(item.group(4, 5, 6)))
            if end < start:
                bad_date = item
                break
        except ValueError:
            continue
    if bad_date:
        add(_finding('CTR-DATE-02', '合同期限日期顺序异常', '一致性', 'high', True, 'issue',
                     '识别到结束日期早于开始日期。', '核对合同期限并修正日期。',
                     _excerpt(text, bad_date), 0.99))
    else:
        add(_finding('CTR-DATE-02', '期限日期顺序', '一致性', 'low', True, 'pass',
                     '未发现可识别的起止日期倒置。', '人工核对签署、生效和履行日期。',
                     '', 0.75, False))

    clauses = re.findall(r'^\s*(第[零一二三四五六七八九十百\d]+条)', text, re.M)
    clause_counts = Counter(clauses)
    duplicates = sorted(item for item, count in clause_counts.items() if count > 1)
    if duplicates:
        add(_finding('CTR-CLAUSE-01', '条款编号重复', '一致性', 'medium', False, 'issue',
                     f'存在重复条款编号：{"、".join(duplicates)}。', '核对是否缺条、重号或复制粘贴。',
                     '、'.join(duplicates), 0.95))
    else:
        add(_finding('CTR-CLAUSE-01', '条款编号', '一致性', 'low', False, 'pass',
                     '未发现重复条款编号。', '', '', 0.8, False))

    placeholder = _first(r'_{3,}|待定|待补|待明确|\bTBD\b|\bXXX\b|【[^】]*(?:填写|名称|日期)[^】]*】', text, re.I)
    if placeholder:
        add(_finding('CTR-PLACEHOLDER-01', '存在未填写占位内容', '完整性', 'medium', False, 'issue',
                     '正文中仍有下划线、待定或待填标记。', '在签署前补齐占位内容并复核。',
                     _excerpt(text, placeholder), 0.98))
    else:
        add(_finding('CTR-PLACEHOLDER-01', '占位内容', '完整性', 'low', False, 'pass',
                     '未发现常见占位标记。', '', '', 0.8, False))

    match = _first(r'数据|个人信息|病历|患者|隐私', text)
    if match and not _first(r'保密|数据安全|个人信息保护|网络安全|脱敏', text):
        add(_finding('CTR-DATA-01', '涉及数据但缺少保护条款', '数据合规', 'high', False, 'issue',
                     '合同涉及数据或个人信息，但未识别到保密与数据安全约定。',
                     '由法务补充数据处理目的、范围、安全措施、泄露处置和删除返还要求。',
                     _excerpt(text, match), 0.92))
    else:
        add(_finding('CTR-DATA-01', '数据与保密', '数据合规', 'low', False, 'pass',
                     '已识别数据保护约定，或当前文本未明确涉及数据。',
                     '涉及患者信息时仍须法务复核。', _excerpt(text, match) if match else '', 0.75, False))

    match = _first(r'软件|系统|平台|技术开发|技术成果', text)
    if match and not _first(r'知识产权|著作权|专利权|成果归属|源代码', text):
        add(_finding('CTR-IP-01', '涉及成果但缺少知识产权约定', '知识产权', 'medium', False, 'issue',
                     '合同涉及软件、系统或技术成果，但未识别到知识产权归属。',
                     '补充背景知识产权、交付成果归属、许可范围和源代码交接约定。',
                     _excerpt(text, match), 0.9))
    else:
        add(_finding('CTR-IP-01', '知识产权', '知识产权', 'low', False, 'pass',
                     '已识别知识产权约定，或当前文本未明确涉及技术成果。', '',
                     _excerpt(text, match) if match else '', 0.75, False))

    advisory = [
        ('CTR-RISK-01', '单方变更或解除条款', '议价风险',
         r'(?:甲方|采购人|委托方).{0,25}(?:有权|可以).{0,25}(?:随时|单方|自行).{0,25}(?:变更|修改|调整|解除)',
         '识别到一方可单方变更、调整或解除的表述。', '核对触发条件、通知程序和补偿安排。'),
        ('CTR-RISK-02', '自动续期条款', '议价风险',
         r'自动.{0,8}(?:续期|续签|延续)|视为.{0,8}同意.{0,8}(?:续期|续签)|届满.{0,8}自动.{0,8}(?:延续|续期)',
         '识别到自动续期或视为同意续签的表述。', '确认续期次数、提前通知和退出机制。'),
        ('CTR-RISK-03', '预付款安排', '资金风险',
         r'预付款|预付.{0,20}(?:支付|款)|合同签订后.{0,20}(?:支付|付款)',
         '识别到预付款或签约后付款安排。', '核对付款比例、履约担保和退款条件。'),
        ('CTR-RISK-04', '加重责任或免责边界', '责任风险',
         r'无限责任|无条件承担|不论.{0,10}(?:任何原因|何种原因).{0,20}承担|任何.{0,10}损失.{0,10}均.{0,10}承担',
         '识别到可能加重责任或扩大免责边界的表述。', '由法务核对责任上限、例外情形和条款效力。'),
    ]
    for rule_id, title, category, pattern, explanation, suggestion in advisory:
        match = _first(pattern, text)
        if match:
            add(_finding(rule_id, title, category, 'medium', False, 'attention',
                         explanation, suggestion, _excerpt(text, match), 0.82))
        else:
            add(_finding(rule_id, title, category, 'low', False, 'pass',
                         '未识别到该类条款。', '', '', 0.75, False))

    for rule in load_custom_rules():
        try:
            match = _first(rule.get('pattern') or '', text)
        except re.error:
            continue
        if not match:
            continue
        severity = rule.get('severity') if rule.get('severity') in SEVERITY_ORDER else 'medium'
        add(_finding(rule.get('id') or '', rule.get('title') or '自定义规则',
                     rule.get('category') or '自定义规则', severity, False, 'issue',
                     rule.get('explanation') or '', rule.get('suggestion') or '',
                     _excerpt(text, match), 0.85))

    findings = [item for item in checks if item['status'] in ('issue', 'attention')]
    findings.sort(key=lambda item: (SEVERITY_ORDER[item['severity']], item['rule_id']))
    required = [item for item in checks if item['required']]
    passed = len([item for item in required if item['status'] == 'pass'])
    completion = round(passed / len(required) * 100) if required else 0
    counts = {level: len([item for item in findings if item['severity'] == level])
              for level in ('high', 'medium', 'low')}
    risk_level = '重点关注' if counts['high'] else ('一般复核' if counts['medium'] else '常规复核')
    summary = (f'识别{len(findings)}项需关注内容，其中高风险{counts["high"]}项、'
               f'中风险{counts["medium"]}项；必备要素完整度{completion}%。'
               '该结果仅为辅助审核意见，须由法务或授权人员复核。')
    return {
        'status': 'completed', 'contract_type': contract_type,
        'completion_score': completion, 'risk_level': risk_level,
        'summary': summary, 'counts': {'total': len(findings), **counts},
        'findings': findings, 'checklist': checks,
        'warnings': ['规则识别不能替代对合同原件、签署权限和交易背景的核验。'],
    }


MODEL_SYSTEM = """你是医院法务与合同审核专家，负责在确定性规则检查之外补充语义风险。
只报告能从合同原文直接读到的具体问题，不要凭空推测，不要给法律意见。
重点补充：条款之间相互矛盾、义务/交付/验收标准含糊、权利义务明显不对等、
责任限制或免责边界、数据与个人信息处理缺口、知识产权与成果归属缺口、
自动续期/单方变更/预付款等议价风险、金额与支付节点勾稽异常。
已经由规则发现的问题不要重复报告。
每条问题必须给出逐字复制的连续原文（至少8个字），不得改写、拼接或用省略号；
原文必须来自合同正文，能在原文中直接检索到。
只输出一个JSON对象，不要解释：
{"findings":[{"标题":"...","类别":"一致性|完整性|责任风险|数据合规|知识产权|议价风险|资金风险|语义风险",
"严重程度":"高|中|低","原文依据":"逐字原文","分析":"...","建议":"...","置信度":0.8}]}
没有可报告问题时输出 {"findings":[]}。"""


def _compact(value):
    return re.sub(r'\s+', '', value or '')


def _exact_quote(text, quote):
    """把模型引用的原文映射回合同文本中的精确片段，保证前端可标红定位。"""
    compact = _compact(quote)
    if len(compact) < 8:
        return ''
    target = _compact(text)
    start = target.find(compact)
    if start < 0:
        return ''
    positions = [i for i, char in enumerate(text) if not char.isspace()]
    begin = positions[start]
    end = positions[start + len(compact) - 1] + 1
    return text[begin:end]


def _model_json(raw):
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    value = re.sub(r'^```(?:json)?\s*|\s*```$', '', value, flags=re.I | re.S).strip()
    if not value.startswith('{'):
        left, right = value.find('{'), value.rfind('}')
        if left < 0 or right <= left:
            return None
        value = value[left:right + 1]
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _severity(value):
    value = str(value or '').strip()
    if value in ('高', 'high', '严重', '重大'):
        return 'high'
    if value in ('低', 'low', '轻微', '提示'):
        return 'low'
    return 'medium'


def model_review(text, rule_findings=None):
    """规则之外的模型语义复核；返回 (findings, meta)，异常不向调用方抛出。"""
    meta = {'status': 'ok', 'model': config.MODEL, 'error': '', 'candidates': 0, 'accepted': 0}
    if not config.LLM_ENABLED:
        meta.update(status='skipped', error='未配置模型 API Key')
        return [], meta
    rules = rule_findings or []
    known_titles = [_compact(item.get('title')) for item in rules if item.get('title')]
    rule_lines = '\n'.join(f"- {item.get('title')}：{item.get('explanation', '')[:80]}" for item in rules[:20])
    prompt = (f"【规则已发现的问题】\n{rule_lines or '无'}\n\n"
              f"【合同正文】\n{text[:30000]}\n\n请补充规则未覆盖的语义风险，输出JSON。")
    try:
        resp = llm.chat([{'role': 'system', 'content': MODEL_SYSTEM},
                         {'role': 'user', 'content': prompt}],
                        max_tokens=2600, temperature=0)
    except Exception as exc:
        meta.update(status='error', error=str(exc)[:200])
        return [], meta
    message = ((resp.get('choices') or [{}])[0].get('message') or {})
    data = _model_json(message.get('content'))
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        meta.update(status='error', error='模型输出不是包含 findings 的合法 JSON')
        return [], meta
    findings, seen = [], set()
    for index, item in enumerate(data['findings'], 1):
        if not isinstance(item, dict):
            continue
        meta['candidates'] += 1
        title = str(item.get('标题') or item.get('title') or '').strip()
        quote = _exact_quote(text, str(item.get('原文依据') or item.get('evidence') or ''))
        if not title or not quote:
            continue
        compact_title = _compact(title)
        if compact_title in seen:
            continue
        if any(compact_title == known or
               (len(compact_title) >= 4 and len(known) >= 4 and
                (compact_title in known or known in compact_title))
               for known in known_titles):
            continue
        seen.add(compact_title)
        title = title[:60]
        explanation = str(item.get('分析') or item.get('explanation') or '').strip()[:400]
        suggestion = str(item.get('建议') or item.get('suggestion') or '').strip()[:400]
        try:
            confidence = float(item.get('置信度', item.get('confidence', 0.75)))
        except (TypeError, ValueError):
            confidence = 0.75
        findings.append(_finding(
            f'LLM-SEM-{index:02d}', title, str(item.get('类别') or '语义风险')[:20],
            _severity(item.get('严重程度')), False, 'attention',
            explanation or '模型语义复核提示，请结合交易背景核对。',
            suggestion or '由法务复核该条款的表述与后果。',
            quote, max(0.3, min(0.95, confidence)), True))
        if len(findings) >= 10:
            break
    meta['accepted'] = len(findings)
    return findings, meta


def merge_model_findings(result, findings, meta):
    """把模型补充项并入规则结果，重算风险统计与摘要。"""
    if not findings:
        return result
    merged = list(result.get('findings') or []) + findings
    merged.sort(key=lambda item: (SEVERITY_ORDER[item['severity']], item['rule_id']))
    counts = {level: len([item for item in merged if item['severity'] == level])
              for level in ('high', 'medium', 'low')}
    result['findings'] = merged
    result['counts'] = {'total': len(merged), **counts}
    result['risk_level'] = '重点关注' if counts['high'] else ('一般复核' if counts['medium'] else '常规复核')
    rule_total = len([item for item in (result.get('checklist') or [])
                      if item.get('status') in ('issue', 'attention')])
    result['summary'] = (f'规则识别{rule_total}项，模型补充{len(findings)}项语义风险；'
                         f'合计{len(merged)}项需关注内容，'
                         f'其中高风险{counts["high"]}项、中风险{counts["medium"]}项；'
                         f'必备要素完整度{result.get("completion_score")}%。'
                         '该结果仅为辅助审核意见，须由法务或授权人员复核。')
    return result


def text_sha256(text):
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()
