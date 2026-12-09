"""医疗 Agent 平台元数据：单一医疗智能体与左侧功能模块。"""

PLATFORM = {
    'id': 'mrqc-medical-agent',
    'name': '医案智控',
    'title': '医疗智能体工作台',
    'version': '1.4.0',
    'organization': '示范医院',
    'description': '本地部署的医疗智能体，本期开放病历质控与合同审核。',
}

AGENT = {
    'id': 'medical-agent',
    'name': '医疗智能体',
    'role': '临床、病案与合同法务协作助手',
    'role_short': '临床 · 病案 · 合同审核',
    'version': '1.4.0',
    'status': 'online',
    'description': '以原文证据为核心，协助完成病历质控、合同风险识别与专业复核。',
    'capabilities': ['病历检索与证据定位', '病历规则与时限核对', '诊断与用药一致性分析',
                     '病历评分与报告生成', '合同要素与风险条款识别', '人工复核协同'],
    'safety': '智能体输出用于证据定位、风险提示和工作辅助；医疗诊断、编码、治疗、合同效力及法律结论须由专业人员确认。',
}

MODULES = [
    {
        'id': 'overview',
        'name': '智能体首页',
        'group': '智能体',
        'icon': 'home',
        'status': 'active',
        'route': {'view': 'overview'},
        'description': '查看医疗智能体状态和最近质控任务。',
    },
    {
        'id': 'record-qc',
        'name': '病历质控',
        'group': '业务功能',
        'icon': 'shield-check',
        'status': 'active',
        'route': {'view': 'todo'},
        'description': '从形式与内涵质控到评分、报告和人工复核的一体化工作区。',
    },
    {
        'id': 'contract-review',
        'name': '合同审核',
        'group': '业务功能',
        'icon': 'clipboard-list',
        'status': 'active',
        'route': {'view': 'modules', 'module': 'contract-review'},
        'path': '/contracts',
        'description': '识别合同要素缺失、文本矛盾和重点风险条款，保留原文证据并支持人工复核。',
    },
    {
        'id': 'qc-rules',
        'name': '病历规则制定',
        'group': '规则与配置',
        'icon': 'book-open',
        'status': 'active',
        'route': {'view': 'rules'},
        'description': '制定与修订病历质控规则：草稿、确认生效、备份与回滚。',
    },
    {
        'id': 'contract-rules',
        'name': '合同规则制定',
        'group': '规则与配置',
        'icon': 'book-open',
        'status': 'active',
        'route': {'view': 'modules', 'module': 'contract-rules'},
        'path': '/contracts?view=rules',
        'description': '制定与修订合同审核规则：检查项目录、草稿、确认生效与回滚。',
    },
    {
        'id': 'settings',
        'name': '系统设置',
        'group': '系统',
        'icon': 'settings',
        'status': 'active',
        'hidden': True,
        'route': {'view': 'settings'},
        'description': '配置模型接入地址与 API Key，验证连接并查看本地部署信息。',
    },
]


def registry():
    return {
        'platform': dict(PLATFORM),
        'agent': dict(AGENT),
        'modules': [dict(m) for m in MODULES],
    }
